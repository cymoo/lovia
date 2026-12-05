"""The default context policy: a cheap-first pipeline of sticky stages.

How a call flows:

1. Load the sticky :class:`~lovia.context.state.CompactionState` from the
   per-run scratch and re-render the view. Below the *compact_at* watermark
   that's all that happens — earlier decisions are replayed verbatim, the
   prompt prefix stays byte-stable, and provider prompt caches stay warm.
2. Over the watermark (or after a provider overflow), stages run in order —
   offload, clear, summarize, and after an overflow truncate — each recording
   new sticky decisions until the view is under the *compact_to* watermark.
   A view already over a known window is not sent to be refused: an
   ordinary pass runs first, then the overflow moves if it still does not fit.
   The gap between the two is hysteresis: compaction happens in rare bursts,
   not every turn.
3. Token thresholds estimate the *whole* request: cheap per-entry estimates
   plus the tool-schema payload the request carries
   (:meth:`~lovia.context.tokens.TokenCounter.count_tools`), *calibrated*
   against the provider's real input-token counts from previous calls (a
   clamped EMA *multiplier*). Counting the schemas separately keeps that
   fixed additive payload out of the multiplier: the ratio's only job is
   tokenizer error — genuinely multiplicative — so it stays valid as the
   transcript grows and when the tool set changes. Per-turn
   injected view entries stay unmodeled (small by contract; the ratio
   absorbs them), as does provider request framing.
"""

from __future__ import annotations

import logging
import secrets
from typing import TYPE_CHECKING, Sequence

from .policy import CompactionRequest, ContextResult
from .render import pair_safe_cuts, protected_tail_start, render_entries, render_view
from .state import (
    RATIO_MAX,
    RATIO_MIN,
    CompactionState,
    SummaryState,
    fingerprint,
    unique_result_ids,
    window_key,
)
from .stages import (
    ClearToolResults,
    OffloadToolResults,
    Stage,
    StageContext,
    SummarizeHistory,
    TruncateHistory,
)
from .summarizer import Summarizer
from .tokens import TokenBudget, TokenCounter, _validate_watermark, usable_tokens
from ..providers._windows import plausible_window
from ..providers.base import context_window as _provider_context_window
from ..providers.base import supports_vision
from ..transcript import IMAGE_NOT_SHOWN, TranscriptEntry, split_system

if TYPE_CHECKING:
    from ..tools import Tool
    from .store import ResultStore

logger = logging.getLogger(__name__)

# What an image costs a model that is sent a line of text in its place.
_IMAGE_NOT_SHOWN_TOKENS = len(IMAGE_NOT_SHOWN) // 4 + 1
# How many providers' token counters one policy keeps (least recent dropped).
_COUNTER_SLOTS = 4
# Calibration EMA: weight of the newest observation. Clamp bounds live next
# to the state (:data:`~lovia.context.state.RATIO_MIN`/``RATIO_MAX``), which
# applies them again when loading persisted scratch.
_CALIBRATION_ALPHA = 0.2

# Aggressive (post-overflow) overrides.
_REACTIVE_TARGET = 0.25

# A view is treated as certain to be refused before sending only when its
# estimate exceeds the window by this factor: bytes/4 over-counts English
# prose by up to ~1.39x before the ratio has calibrated
# (docs/ratio-calibration.md: converged 0.72). Missing a doomed call costs
# one refused round-trip, recovered as before; a false alarm would offload a
# result that fit — so the margin errs toward sending.
_CERTAINLY_OVER = 1.4


def _plural(n: int, noun: str) -> str:
    """``1 tool result`` / ``2 tool results`` — naive count + noun for notices."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


class Compaction:
    """Automatic context compaction — the default context policy.

    Every parameter has a sensible default: ``Compaction()`` asks the
    provider for the model's context window and starts compacting at 85% of
    the usable space, shrinking down to 60%. The only knob most users ever
    touch is ``context_window``::

        policy = Compaction(context_window=200_000)

    The two watermarks accept either a fraction of the usable window
    (``compact_at=0.85``) or an absolute token count
    (``compact_at=150_000``). The defaults are sized to the byte-weighted
    estimator: its residual error is small enough that 15% headroom
    routinely holds, and the reactive overflow path (plus the endpoint
    windows it learns) bounds the cost of the rare miss to one failed call.
    On *small* windows the same fractions leave only a few thousand tokens
    of headroom — prefer absolute watermarks there.
    """

    name = "compaction"

    def __init__(
        self,
        *,
        context_window: int | None = None,
        compact_at: int | float = 0.85,
        compact_to: int | float = 0.60,
        keep_recent_tokens: int | None = None,
        reserve_output_tokens: int = 16_384,
        stages: Sequence[Stage] | None = None,
        summarizer: Summarizer | None = None,
        image_tokens: int = 1_600,
        store: "ResultStore | None" = None,
    ) -> None:
        """Configure automatic compaction.

        Args:
            context_window: The model's context window in tokens — a limit
                enforced before sending: a view still certainly over it
                (estimated past 1.4x) after an ordinary pass is compacted as
                after an overflow, so a value
                set below the real window caps the prompt, not just the
                budget. When omitted, the
                policy asks the provider; if the provider does not know
                either, proactive compaction is skipped and only the reactive
                overflow path runs.
            compact_at: When to start compacting — a fraction of the usable
                window (``0.85`` = 85% full) or an absolute token count
                (``150_000``).
            compact_to: How far a compaction burst shrinks the prompt, in
                the same units. Must resolve below ``compact_at``; the gap
                is the anti-thrash hysteresis.
            keep_recent_tokens: Token budget for the verbatim recent tail
                that compaction never touches. Defaults to 20% of the
                usable window.
            reserve_output_tokens: Headroom reserved for the model's reply.
            stages: Stage chain. Defaults to ``[OffloadToolResults(),
                ClearToolResults(), SummarizeHistory(), TruncateHistory()]``.
            summarizer: Summary backend for the default summarize stage.
                Ignored when ``stages`` is given explicitly.
            image_tokens: Flat token cost per image for the estimator.
            store: Optional durable sink where :class:`OffloadToolResults`
                archives large results, and where the provided
                ``recall_tool_result`` reads them back. ``None`` (default)
                keeps offload active — it still emits preview markers and recall
                falls back to the transcript. Pass
                :class:`~lovia.context.FileResultStore` when that fallback isn't
                enough: the transcript holds every output today, but a clearing
                policy (or a restart) can drop it, and the store survives that.
        """
        if context_window is not None and context_window < 1:
            raise ValueError("context_window must be >= 1")
        if reserve_output_tokens < 0:
            raise ValueError("reserve_output_tokens must be >= 0")
        _validate_watermark(compact_at, "compact_at")
        _validate_watermark(compact_to, "compact_to")
        if type(compact_at) is type(compact_to) and compact_to >= compact_at:
            raise ValueError("compact_to must be below compact_at")
        if keep_recent_tokens is not None and keep_recent_tokens < 1:
            raise ValueError("keep_recent_tokens must be >= 1")

        self.context_window = context_window
        self.reserve_output_tokens = reserve_output_tokens
        self.compact_at = compact_at
        self.compact_to = compact_to
        self.keep_recent_tokens = keep_recent_tokens
        self.image_tokens = image_tokens
        self.stages: list[Stage] = (
            list(stages)
            if stages is not None
            else [
                OffloadToolResults(),
                ClearToolResults(),
                SummarizeHistory(summarizer=summarizer),
                TruncateHistory(),
            ]
        )
        self.store = store
        # Recent providers' counters, most recent last. Each slot holds its
        # provider by a strong ref and is matched by identity — NOT by id()
        # alone: a pinned provider can't be GC'd and have its id() reused by a
        # different one (which would hand back the wrong tokenizer). More than
        # one slot so agents on different providers handing off to each other
        # keep their per-entry memos warm.
        self._counters: list[tuple[object | None, TokenCounter]] = []
        self._warned_lost_id = False

    async def compact(self, req: CompactionRequest) -> ContextResult:
        """Replay sticky decisions; make new ones only under token pressure."""
        state = CompactionState.load(req.scratch)
        _, body = split_system(req.entries)

        # The running summary is carried across runs (in the segment ``meta``),
        # so the body prefix it claims to cover can differ from the live one —
        # e.g. a follow-up run whose session history was trimmed or rewritten.
        # Detect that and drop the summary (clear/offload records are keyed by
        # call_id and survive such rewrites).
        summary = state.summary
        if summary is not None and (
            not 0 < summary.covered <= len(body)
            or fingerprint(body[: summary.covered]) != summary.fingerprint
        ):
            logger.info(
                "context: covered transcript prefix changed; resetting running summary"
            )
            state.summary = None
            summary = None

        # A coverage frontier inside a tool call/result pair (persisted by an
        # interrupted fold, or scratch written by an older lovia) would render
        # a view whose first post-summary entry is an orphaned tool result —
        # providers hard-reject that, and the sticky state would replay it on
        # every retry. Rewind to the nearest pair-safe cut: the re-exposed
        # entries are already in the summary text, so duplication is the only
        # cost.
        if summary is not None:
            safe = pair_safe_cuts(body)
            if not safe[summary.covered]:
                covered = summary.covered
                while covered > 0 and not safe[covered]:
                    covered -= 1
                logger.info(
                    "context: summary coverage split a tool call/result pair; "
                    "rewinding %d -> %d",
                    summary.covered,
                    covered,
                )
                state.summary = (
                    SummaryState(
                        text=summary.text,
                        covered=covered,
                        fingerprint=fingerprint(body[:covered]),
                    )
                    if covered > 0
                    else None
                )

        # GC clear/offload records that no longer point at exactly one live
        # tool result — ids trimmed out of the session history, or ids a
        # provider reused (which would make the marker replace the wrong,
        # possibly newest, result). Keeps the persisted scratch from growing
        # with records nothing can render.
        state.prune(unique_result_ids(body))

        state.use_ratio_for(window_key(req.provider, req.model))
        self._calibrate(state, req)

        counter = self._counter_for(req.provider)
        # The tool schemas are a fixed additive payload on every request.
        # Counting them here keeps them out of the multiplicative ratio, whose
        # job narrows to tokenizer error — without this, a large tool set on a
        # small transcript pegs the ratio at the clamp and still under-counts,
        # and the pegged ratio then over-counts once the transcript grows.
        overhead = counter.count_tools(req.tools)
        view = render_view(req.entries, state)
        raw = counter.count(view)
        tokens = int((raw + overhead) * state.ratio)
        # What this call would send with only the sticky decisions replayed:
        # the notice's "before", and the pressure that triggers a burst.
        tokens_before = tokens
        logger.debug(
            "context.estimate: view %d + tools %d raw, ratio %.3f -> %d tokens",
            raw,
            overhead,
            state.ratio,
            tokens,
        )

        aggressive = req.overflow
        window = self.context_window
        if window is None:
            window = _provider_context_window(req.provider)
        # The endpoint's own rejection outranks every other source: a
        # configured or tabled window is a *claim*, the number in a 400 is the
        # limit being enforced. It only ever caps — a user who deliberately
        # budgets below the real window keeps their smaller number.
        learned = self._learn_window(req, state)
        if learned is not None:
            window = learned if window is None else min(window, learned)
        # The real window (when known) survives the aggressive override below:
        # stages that make actual model calls (summarize) size against it.
        model_window = window
        # Certainly over a known window before anything is sent: sending would
        # buy a rejection and spend the runner's one retry. Measured against
        # the raw window, not the usable space — between the two the outcome
        # depends on the request's ``max_tokens`` (Anthropic's default equals
        # the reserve and is refused; OpenAI's dialect sends none and passes)
        # — and only past the estimator's margin (``_CERTAINLY_OVER``). The
        # estimate explains this "overflow", so the budget below is the
        # trusted one; the stages get a second, overflow-moves pass if the
        # ordinary one leaves the view still certainly over (the stage loop).
        # The margin was sized for the raw bytes/4 over-count, so the ratio may
        # only lower the estimate here: a ratio raised by dense content (logs,
        # hashes) would otherwise over-count the prose that follows past it.
        # Content that truly under-counts just falls back to send-and-recover.
        certain_limit = (
            int(model_window * _CERTAINLY_OVER) if model_window is not None else None
        )
        certain_ratio = min(state.ratio, 1.0)

        def certainly_over(raw_total: int) -> bool:
            return (
                certain_limit is not None
                and int(raw_total * certain_ratio) > certain_limit
            )

        over_capacity = not aggressive and certainly_over(raw + overhead)
        if window is None and not aggressive:
            # No budget information: never compact proactively; the
            # reactive overflow path remains as the safety net.
            return self._result(
                req, state, view, raw + overhead, tokens, tokens_before, [], None, None
            )
        # After an overflow, does the estimate explain it? If the prompt was
        # over a window we now know (usually the one the error just named),
        # the count was right and only the window was missing: compact exactly
        # as the proactive path would have against that window. Otherwise the
        # count itself is refuted — budget against the failed prompt and
        # overshoot, so stages are sure to shrink below what was rejected.
        # Usable input, not raw windows: a window under ``reserve_output``
        # keeps half of itself as usable.
        distrust = False
        if aggressive:
            if (
                model_window is not None
                and usable_tokens(model_window, self.reserve_output_tokens) < tokens
            ):
                window = model_window
            else:
                window = max(tokens, 1) + self.reserve_output_tokens
                distrust = True
        assert window is not None

        budget = self._build_budget(window, distrust)
        if not aggressive and tokens < budget.trigger_tokens:
            return self._result(
                req,
                state,
                view,
                raw + overhead,
                tokens,
                tokens_before,
                [],
                budget,
                model_window,
            )

        tail_tokens = self.keep_recent_tokens or max(1, budget.usable // 5)
        if distrust:
            tail_tokens = min(tail_tokens, max(1, budget.usable // 10))
        # Measure the tail on *rendered* entries (1:1 index-aligned with the
        # body): already-cleared/offloaded results cost marker-size in the
        # actual prompt, so counting them raw would fill the tail budget with
        # phantom tokens and leave the model less verbatim recency than
        # ``keep_recent_tokens`` promises.
        protected_from = protected_tail_start(
            render_entries(body, state), counter, state.ratio, tail_tokens
        )
        if protected_from == 0 and body:
            # Nothing precedes the protected tail: every stage is fenced off
            # (aggressive-path oversized results excepted) and this burst will
            # make no progress. Usually ``keep_recent_tokens`` at or above the
            # usable window — a config problem worth a loud signal, because
            # the silent version is stages running uselessly every turn until
            # the provider overflows.
            logger.warning(
                "context: protected tail covers the entire view "
                "(keep_recent_tokens=%s, usable=%d); stages have nothing to "
                "compact — lower keep_recent_tokens or use absolute watermarks",
                self.keep_recent_tokens,
                budget.usable,
            )

        # Which passes the stages run: one with the overflow moves after a
        # real overflow; one ordinary pass otherwise. A view over capacity
        # before sending gets the ordinary pass first — the overflow moves
        # cost the newest tool result or unsummarized history, so they must
        # not pre-empt an ordinary move that would make the view fit — and the
        # overflow pass only if it is still certainly over. When even an ideal
        # ordinary pass could not get it under — the system message, the tool
        # schemas and the protected tail alone are certainly over (this turn's
        # own huge result, usually); everything before the tail, a carried-in
        # summary included, counts as sheddable — skip straight to the
        # overflow pass rather than pay for a summary that cannot help. The
        # overflow pass is exactly the one the refusal would have triggered —
        # the same budget, down to the same target — so this path ends where
        # sending first would have, minus the refused call.
        passes = [aggressive]
        if over_capacity:
            systems, _ = split_system(req.entries)
            floor = (
                counter.count([*systems, *render_entries(body[protected_from:], state)])
                + overhead
            )
            hopeless = certainly_over(floor)
            passes = [True] if hopeless else [False, True]
            logger.info(
                "context.compact: view (%d est. tokens) is certainly over the "
                "%d-token window before sending; %s",
                tokens,
                model_window,
                "overflow moves at once"
                if hopeless
                else "overflow moves if an ordinary pass leaves it so",
            )

        reasons: list[str] = []
        try:
            for n, overflow_moves in enumerate(passes):
                if n and not certainly_over(raw + overhead):
                    break  # the ordinary pass got it out of certain refusal
                for stage in self.stages:
                    # A stop decides nothing more: a summary cut short must
                    # not hand its unfolded span to the truncate stage.
                    if req.cancel_token.is_cancelled:
                        break
                    ctx = StageContext(
                        request=req,
                        state=state,
                        counter=counter,
                        budget=budget,
                        current_tokens=tokens,
                        protected_from=protected_from,
                        aggressive=overflow_moves,
                        store=self.store,
                        model_window=model_window,
                    )
                    if await stage.plan(body, ctx):
                        if stage.name not in reasons:
                            reasons.append(stage.name)
                        view = render_view(req.entries, state)
                        raw = counter.count(view)
                        tokens = int((raw + overhead) * state.ratio)
                        # An offloaded or cleared result shrinks the tail,
                        # which can now take in the live user message it
                        # crowded out — later stages must not summarize that
                        # away. Only ever widened.
                        protected_from = min(
                            protected_from,
                            protected_tail_start(
                                render_entries(body, state),
                                counter,
                                state.ratio,
                                tail_tokens,
                            ),
                        )
                    if tokens <= budget.target_tokens:
                        break
        except BaseException:
            # Stages are expected to log-and-return-False on failure, but an
            # unexpected raise must still keep what was already decided (and
            # the failure counters).
            state.last_view_estimate = raw + overhead
            # No view goes out under this estimate: an id never handed out,
            # so no count can pair with it.
            state.last_view_id = secrets.token_hex(8)
            self._save(req, state)
            raise

        if reasons:
            logger.info(
                "context.compact: %s — %d → %d est. tokens (pressure %.2f)",
                "+".join(reasons),
                tokens_before,
                tokens,
                budget.pressure(tokens),
            )
        return self._result(
            req,
            state,
            view,
            raw + overhead,
            tokens,
            tokens_before,
            reasons,
            budget,
            model_window,
        )

    def tools(self) -> list["Tool"]:
        """Provide ``recall_tool_result``, bound to this policy's store.

        The runner injects it whenever this policy is active, so the markers
        this policy renders always have a tool to back them.
        """
        from ..tools.recall import recall_tool_result

        return [recall_tool_result(self.store)]

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _calibrate(self, state: CompactionState, req: CompactionRequest) -> None:
        """Fold the previous call's real input-token count into the ratio.

        ``last_input_tokens`` describes the view whose estimate was stored in
        ``last_view_estimate`` (both schema-inclusive), so the observed ratio
        is a like-for-like sample of pure estimator error. Clamped EMA; no-op
        until both sides of a pair exist.
        """
        if not req.last_input_tokens or not state.last_view_estimate:
            return
        if req.last_view_id is None or req.last_view_id != state.last_view_id:
            # The count measured a view this estimate doesn't describe —
            # another policy's, after a switch between runs on the session —
            # or its id was lost on the way. A wrong sample can peg the ratio,
            # so it is skipped. (The runner always sends the id with a count
            # for a view this policy returned, so an id-less count never is.)
            if req.last_view_id is None and not self._warned_lost_id:
                # Usually a one-off (a wrapper's own view for one turn); but a
                # wrapper rebuilding every request without ``last_view_id``
                # loses every sample, so say it once.
                self._warned_lost_id = True
                logger.info(
                    "context.calibrate: a count arrived without last_view_id "
                    "(skipped); if every request lacks it, a wrapper building "
                    "CompactionRequest is dropping it and calibration is off"
                )
            else:
                logger.debug("context.calibrate: count is for another view; skipped")
            return
        observed = req.last_input_tokens / max(1, state.last_view_estimate)
        prev_ratio = state.ratio
        state.ratio = min(
            RATIO_MAX,
            max(
                RATIO_MIN,
                (1 - _CALIBRATION_ALPHA) * state.ratio + _CALIBRATION_ALPHA * observed,
            ),
        )
        logger.debug(
            "context.calibrate: observed %.3f (real %d / est %d), ratio %.3f -> %.3f",
            observed,
            req.last_input_tokens,
            state.last_view_estimate,
            prev_ratio,
            state.ratio,
        )

    def _build_budget(self, window: int, overshoot: bool) -> TokenBudget:
        """Watermark budget for this call.

        The overshoot form (after an overflow the estimate does not explain)
        tightens the target on *resolved* token counts so fraction and
        absolute watermarks compare in the same units.
        """
        budget = TokenBudget(
            window=window,
            reserve_output=self.reserve_output_tokens,
            trigger=self.compact_at,
            target=self.compact_to,
        )
        if overshoot:
            budget = TokenBudget(
                window=window,
                reserve_output=self.reserve_output_tokens,
                trigger=self.compact_at,
                target=min(
                    budget.target_tokens,
                    max(1, int(_REACTIVE_TARGET * budget.usable)),
                ),
            )
        return budget

    def _result(
        self,
        req: CompactionRequest,
        state: CompactionState,
        view: list[TranscriptEntry],
        estimate: int,
        tokens: int,
        tokens_before: int,
        reasons: list[str],
        budget: TokenBudget | None,
        window: int | None,
    ) -> ContextResult:
        # ``estimate`` includes the tool-schema overhead, so the next call's
        # calibration pairs the provider's real count against the same total.
        state.last_view_estimate = estimate
        state.last_view_id = secrets.token_hex(8)
        self._save(req, state)

        changed = _differs(view, req.entries)
        if reasons:
            reason = ("reactive_" if req.overflow else "") + "+".join(reasons)
        elif changed:
            reason = "sticky_replay"
        else:
            reason = None

        # Policy-authored notice bullets, rendered verbatim by the UI. Only the
        # decisions worth surfacing — the calibration ratio stays internal.
        # The token numbers describe this call; the decision counts are
        # cumulative session state, and say so.
        # The fill is against the model's window, as the UI's ring shows it —
        # not the budget's usable share, which a small window halves. Past
        # the window, or refused as over it, a percentage says nothing.
        detail: list[str] = []
        if budget is not None:
            if req.overflow or window is None or tokens_before > window:
                detail.append("context was over the limit")
            else:
                # Half up, as the ring's Math.round: round() goes half-even.
                pct = int(100 * tokens_before / window + 0.5)
                detail.append(f"context was {pct}% full")
        if state.offloaded:
            detail.append(
                f"{_plural(len(state.offloaded), 'tool result')} offloaded in total"
            )
        if state.cleared:
            detail.append(
                f"{_plural(len(state.cleared), 'tool result')} cleared in total"
            )
        if state.summary is not None:
            detail.append(f"summary covers {_plural(state.summary.covered, 'message')}")
        if TruncateHistory.name in reasons:
            detail.append("older messages dropped without a summary")
        return ContextResult(
            entries=view,
            changed=changed,
            compacted=bool(reasons),
            reason=reason,
            summary=(
                state.summary.text
                if state.summary is not None and SummarizeHistory.name in reasons
                else None
            ),
            tokens_before=tokens_before,
            tokens_after=tokens,
            detail=detail,
            window=window,
            view_id=state.last_view_id,
        )

    def _learn_window(
        self, req: CompactionRequest, state: CompactionState
    ) -> int | None:
        """Record and return the window this endpoint reported for the model.

        A fresh ``reported_window`` replaces any earlier one: both are direct
        statements from the endpoint, and the newest describes the deployment
        as it is now. Implausible numbers are dropped here as well as on load —
        the value is persisted, and a wrongly *small* one would never overflow
        again to correct itself.
        """
        key = window_key(req.provider, req.model)
        reported = req.reported_window
        if not plausible_window(reported):
            reported = None
        if reported is not None and state.learned_windows.get(key) != reported:
            logger.info(
                "context.window: learned %d tokens for %r from the provider's "
                "overflow response",
                reported,
                req.model,
            )
            state.learned_windows[key] = reported
        return state.learned_windows.get(key)

    def _save(self, req: CompactionRequest, state: CompactionState) -> None:
        """Persist ``state`` into the per-run scratch."""
        state.save(req.scratch)

    def _counter_for(self, provider: object | None) -> TokenCounter:
        counters = self._counters
        for i, slot in enumerate(counters):
            if slot[0] is provider:
                counters.append(counters.pop(i))
                return slot[1]
        # A model that takes no images is sent a line of text for each
        # (transcript.without_images): budget for that, not for the image.
        image_tokens = (
            self.image_tokens if supports_vision(provider) else _IMAGE_NOT_SHOWN_TOKENS
        )
        counter = TokenCounter(provider, image_tokens=image_tokens)
        counters.append((provider, counter))
        del counters[:-_COUNTER_SLOTS]
        return counter


def _differs(view: list[TranscriptEntry], entries: list[TranscriptEntry]) -> bool:
    """Identity walk: did rendering substitute anything?"""
    return len(view) != len(entries) or any(a is not b for a, b in zip(view, entries))


__all__ = ["Compaction"]
