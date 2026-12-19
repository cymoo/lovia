"""Tool-call execution and approval handling for the runner.

One requested call flows through two stages, split so the loop can overlap
the slow part across calls:

* :meth:`ToolCallProcessor.preflight` — the serial gates (cancel/budget,
  tool lookup, argument parsing, the approval flow). Runs on
  the loop's generator body, one call at a time, in request order.
* :meth:`ToolCallProcessor.execute` — the invocation itself (span, retries,
  rendering, truncation, the transcript append). May run concurrently with
  other calls of the same turn; see :meth:`RunLoop._tool_phase` for the
  orchestration and barrier semantics.

Between the two, every call that reaches a terminal outcome (missing tool,
malformed arguments, denial, error, success) appends
exactly one :class:`ToolResultEntry` — such calls never dangle. Calls
interrupted by an abort are the deliberate exception: a cancelled token (at
once), ``RunCancelled``, a checkpoint store failure, or the consumer
abandoning the stream cancels the turn's in-flight tasks, and a canceled
call leaves no entry — it stays
pending (see ``pending_tool_calls``). A call that had started stays counted
in ``RunState.in_doubt``, and a resume reruns it only if its tool is
idempotent. A batch ``Mailbox.interrupt()`` cut short is no abort: the loop
writes the result of each call left (``CUT_FOR_MESSAGE``,
``NOT_RUN_FOR_MESSAGE``). Results append in completion order — safe, because everything
downstream pairs calls to results by ``call_id``, never by position (and a
batch that reuses an id runs serially, so its results pair as requested).
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, AsyncGenerator, AsyncIterator, Literal

from .. import events
from ..approvals import (
    Approval,
    ApprovalChannel,
    Verdict,
    _Suspension,
    merge_verdicts,
)
from ..guardrails import tool_verdict
from ..messages import ToolCall
from ..exceptions import RunCancelled, RunSuspended
from ..reliability import CancelToken, RunBudget
from .run_state import RunState
from .utils import truncate_repr
from ..parts import ContentPart, coerce_parts, project_parts
from ..tools.base import (
    Tool,
    _output_limit,
    render_tool_result,
    run_tool,
    truncate_tool_output,
)
from ..tracing import Tracer, tool_call_span
from ..transcript import ToolCallEntry, ToolResultEntry

if TYPE_CHECKING:
    from ..agent import ApprovalHandler

logger = logging.getLogger(__name__)


def wire_safe_arguments(arguments: str | None) -> str | None:
    """The normalized replacement for non-wire-safe ``arguments``, else ``None``.

    Wire-safe means a JSON *object*, not merely valid JSON: the Anthropic
    adapter unpacks ``arguments`` into ``tool_use.input``, which must be an
    object, so a bare array/scalar the model should never emit for tool args
    (``"[1,2]"``, ``"5"``, ``"null"``) still 400s it and must be wrapped too.
    The wrapping — the offending text under ``_raw`` (a JSON object, original
    preserved) — is the one convention every re-serializer can trust.
    """
    try:
        wire_safe = isinstance(json.loads(arguments or "{}"), dict)
    except json.JSONDecodeError:
        wire_safe = False
    return None if wire_safe else json.dumps({"_raw": arguments})


def _normalize_call_args(state: RunState, call_id: str) -> None:
    """Rewrite a rejected call's transcript entry to wire-safe arguments.

    A model can emit malformed ``arguments`` — most often a stream truncated
    mid-call. Left raw in the transcript and echoed back next turn, they make
    the request invalid JSON and 400 the provider on every retry (it is the
    same bytes). Detection is the one place we already know the payload is
    bad, so we normalize the stored entry here — and every serializer can
    then trust the transcript instead of re-validating it on each re-send.
    (The checkpoint may have persisted the original bytes before this ran;
    the load boundary re-applies the same normalization — see
    :func:`~lovia.runtime.resume.normalize_replayed_entries`.)

    Replaces the entry rather than mutating it: the copy already handed to
    observers on ``ModelCallCompleted`` must keep the exact payload the model
    emitted.
    """
    for i in range(len(state.transcript) - 1, -1, -1):
        entry = state.transcript[i]
        if isinstance(entry, ToolCallEntry) and entry.call_id == call_id:
            normalized = wire_safe_arguments(entry.arguments)
            if normalized is not None:
                state.transcript[i] = replace(entry, arguments=normalized)
            return


# Rendered-output size above which the tool's raw return value is not
# retained on the transcript entry, even when nothing is truncated. ``raw``
# mirrors the output (for a structured result it is the object tree behind
# the JSON dump), so keeping it roughly doubles what run memory and every
# checkpoint/session serialization pay for a huge entry — for a field whose
# only job is post-hoc inspection. Hooks observe the original result on the
# transient ``ToolCallCompleted`` event regardless.
_KEEP_RAW_MAX_CHARS = 16_000

# The result a resume gives a call that may already have run, in place of
# running a tool that is not idempotent again. True whether or not it had
# started: either way nothing recorded what it did.
INTERRUPTED = (
    "Interrupted: the run stopped before this tool returned; its outcome is "
    "unknown. Check its effect before calling it again."
)

# The results Mailbox.interrupt() leaves the calls of the batch it cut short:
# one that may have acted (in doubt), and one that never started.
CUT_FOR_MESSAGE = (
    "Interrupted: a new message arrived before this tool returned; its outcome "
    "is unknown. Check its effect before calling it again."
)
NOT_RUN_FOR_MESSAGE = "Not run: a new message arrived before this call started."


def _landed(state: RunState, call_id: str) -> None:
    """Take one call of ``call_id`` off ``state.in_doubt``: its tool body
    ended with a result, it asked to be called again, or a resume settled
    or released it. Never below zero, which would hide a later call that
    reuses the id."""
    if state.in_doubt[call_id] > 0:
        state.in_doubt[call_id] -= 1
        if not state.in_doubt[call_id]:
            del state.in_doubt[call_id]


@dataclass
class PreflightResult:
    """Outcome accumulator for :meth:`ToolCallProcessor.preflight`.

    An async generator cannot return a value (same pattern as
    :class:`~lovia.runtime.run_state.ModelTurnResult`): preflight yields its
    events and records the decision here. ``ready`` is ``None`` when the call
    was rejected during preflight — its error :class:`ToolResultEntry` and
    ``ToolCallCompleted(is_error=True)`` were already produced — otherwise
    the resolved ``(tool, parsed_args)`` to execute.
    """

    ready: tuple[Tool, dict[str, Any]] | None = None
    # The call holds a resume's in-doubt mark and may run again (its tool is
    # idempotent): ``execute`` takes the mark over rather than counting anew.
    held: bool = False


@dataclass
class ToolCallProcessor:
    approvals: ApprovalChannel
    cancel_token: CancelToken = field(default_factory=CancelToken)
    budget: RunBudget | None = None

    async def preflight(
        self,
        call: ToolCall,
        outcome: PreflightResult,
        *,
        state: RunState,
    ) -> AsyncIterator[events.Event]:
        """Gate one requested call before execution (see :meth:`_gates`).

        A call holding a resume's in-doubt mark keeps it through every gate:
        a stop or suspension there leaves it in doubt still. Only a rejection
        — the call now has its result — releases it.
        """
        async for ev in self._gates(call, outcome, state=state):
            if outcome.held and isinstance(ev, events.ToolCallCompleted):
                # Its result is in the transcript: release the mark before
                # anyone sees the event (a stop in a hook must not keep it).
                _landed(state, call.id)
                outcome.held = False
            yield ev

    async def _gates(
        self,
        call: ToolCall,
        outcome: PreflightResult,
        *,
        state: RunState,
    ) -> AsyncIterator[events.Event]:
        """Gate one requested call before execution.

        Serial, in request order: cancel/budget checks, a call a resume
        found in doubt (not rerun unless its tool is idempotent), tool
        lookup, argument parsing, and the approval flow. Every rejection
        appends its error :class:`ToolResultEntry` (via :meth:`_rejected`)
        and yields the matching ``ToolCallCompleted(is_error=True)``; only a
        call that passes every gate fills ``outcome`` for execution. May raise :class:`RunCancelled` (cancel
        check), :class:`BudgetExceeded` (per-call cap) or
        :class:`RunSuspended` (a suspended approval) — the only exceptions
        that escape rather than becoming rejections.
        """

        self.cancel_token.check()
        if self.budget is not None:
            # Every requested call counts toward max_tool_calls, including ones
            # rejected just below (unknown tool, malformed args, denied) — so a
            # model stuck spamming a bad tool name still hits the cap.
            self.budget.record_tool_call()
            # The only place the per-call cap is enforced mid-turn (turn-start
            # and post-model checks cover token caps, not the tool-call count).
            self.budget.check(state.run_ctx.usage)

        # Unknown tool and the malformed-arguments case below are *model-input*
        # errors, not runtime failures: they are fed back to the model as an
        # error tool-result and surfaced to observers via
        # ``ToolCallCompleted(is_error=True)`` — not as ``ToolCallFailed``, which
        # carries a ``BaseException`` (there is none here). No ``ToolCallStarted``
        # precedes them because the tool never starts; see the event docstrings.
        tool = state.active.tools_by_name.get(call.name)
        if state.in_doubt[call.id] > 0:
            # Only after a resume: the call may already have run when the run
            # stopped, and nothing recorded what it did. (A tool gone since
            # says nothing either way: what matters is it may have acted.)
            if tool is None or not tool.idempotent:
                logger.warning(
                    "tool.interrupted: %s call_id=%s (outcome unknown, not rerun)",
                    call.name,
                    call.id,
                )
                _landed(state, call.id)
                yield self._rejected(state, call, INTERRUPTED)
                return
            # Safe to repeat. The mark stays until this call's result lands.
            outcome.held = True

        if tool is None:
            err = f"Tool {call.name!r} is not available."
            logger.warning("tool.unknown: %s call_id=%s", call.name, call.id)
            yield self._rejected(state, call, err)
            return

        try:
            args: dict[str, Any] = json.loads(call.arguments or "{}")
        except json.JSONDecodeError as exc:
            if state.last_finish_reason == "length":
                err = (
                    f"Tool {call.name} arguments are incomplete: the response was "
                    "cut off at the output token limit (finish_reason=length) mid-call."
                )
            else:
                err = f"Invalid JSON in tool arguments: {exc}"
            logger.warning(
                "tool.bad_arguments: %s call_id=%s args=%s",
                call.name,
                call.id,
                truncate_repr(call.arguments),
            )
            yield self._rejected(state, call, err)
            return
        if not isinstance(args, dict):
            # Valid JSON but not an object ("[1,2]", "5"): it cannot bind to
            # tool parameters, and — worse — a stored entry replayed verbatim
            # 400s providers whose wire unpacks arguments into an object
            # (Anthropic's ``tool_use.input``), poisoning every later turn.
            # Rejecting here routes through ``_rejected``'s normalization,
            # which wraps the stored entry wire-safe like the unparseable case.
            err = (
                f"Invalid tool arguments: expected a JSON object, "
                f"got {type(args).__name__}."
            )
            logger.warning(
                "tool.bad_arguments: %s call_id=%s non-object args=%s",
                call.name,
                call.id,
                truncate_repr(call.arguments),
            )
            yield self._rejected(state, call, err)
            return

        guardrails = state.agent.tool_guardrails + state.active.plugins.tool_guardrails

        async def judge() -> Verdict:
            """The tool's own verdict and the tool guardrails', the stricter
            of them standing. What is judged at preflight is judged again,
            the same way, when a waiting request is rechecked."""
            verdict = tool.decide(args, state.run_ctx)
            if inspect.isawaitable(verdict):
                verdict = await verdict
            if verdict.action == "deny" or not guardrails:
                return verdict
            self.cancel_token.check()  # a stop does not wait on a guardrail
            # A tool that only forwards is judged as the call it will make.
            seen, seen_args = call, args
            target = tool._forwards(args) if tool._forwards is not None else None
            if target is not None:
                name, seen_args = target
                seen = ToolCall(id=call.id, name=name, arguments=json.dumps(seen_args))
            return merge_verdicts(
                verdict, await tool_verdict(guardrails, seen, seen_args, state.run_ctx)
            )

        try:
            verdict = await judge()
        except RunCancelled:
            raise
        except Exception as exc:
            # Fail closed, and — like every other outcome — leave a
            # ToolResultEntry: a raising (or bool-returning) predicate must
            # neither let the tool run unvetted nor crash the run with a
            # dangling call that a resume would then re-execute.
            logger.warning(
                "tool.permission_error: %s call_id=%s (%s: %s)",
                tool.name,
                call.id,
                type(exc).__name__,
                exc,
            )
            yield events.ToolCallFailed(error=exc, call=call)
            err = f"Tool {call.name} was denied by policy: permission check failed."
            yield self._rejected(state, call, err)
            return
        # A stop issued while a predicate or a guardrail was deciding is the
        # last word, as it is after the approval wait below. Outside the try:
        # RunCancelled is a run-control signal, not a failed check.
        self.cancel_token.check()
        if verdict.action == "deny":
            err = _with_reason(f"Tool {call.name} was denied by policy", verdict.reason)
            yield self._rejected(state, call, err)
            return
        if verdict.action == "ask":
            # Fail-closed approval. Resolution order: the streaming consumer
            # (while suspended at the ApprovalRequired yield, or out-of-band
            # via the channel), then ``agent.approval_handler`` (unless the
            # consumer already asked it, by ``review()``), then deny.
            fut = self.approvals.register(call.id)
            handler = state.agent.approval_handler
            reviewing: asyncio.Task[Literal["allow", "ask"]] | None = None

            async def review() -> Literal["allow", "ask"]:
                # Asked once per request: every review() (a hook's, the
                # consumer's, at once or later) awaits the first one's answer,
                # and the fallback below does not ask the handler again.
                # Shielded: one caller giving up does not cancel the others'.
                nonlocal reviewing
                if reviewing is None:
                    reviewing = asyncio.ensure_future(
                        self._review(handler, call, verdict, state)
                    )
                return await asyncio.shield(reviewing)

            request = events.ApprovalRequired(
                call=call,
                reason=verdict.reason,
                scopes=verdict.scopes,
                _channel=self.approvals,
                # The same check, for a consumer that changes the permissions
                # while the request waits (ApprovalRequired.recheck).
                _judge=judge,
                _review=review if handler is not None else None,
            )
            try:
                yield request
            finally:
                if reviewing is not None:
                    # The consumer moved on: a review still going is moot.
                    reviewing.cancel()
            if handler is not None and reviewing is None and not fut.done():
                try:
                    decision = await _consult(handler, request, state)
                except Exception as exc:
                    # ``Runner.run`` callers never see events, so the log is the
                    # only durable signal that the handler failed (and the call
                    # was therefore denied below).
                    logger.warning(
                        "approval_handler.error: call_id=%s (%s: %s)",
                        call.id,
                        type(exc).__name__,
                        exc,
                    )
                    yield events.ToolCallFailed(error=exc, call=call)
                    decision = Approval(False, "the approval handler failed")
                answer = _as_decision(decision)
                if answer is not None:
                    self.approvals.resolve(call.id, answer)
            if not fut.done():
                # Nobody decided — deny so the run cannot hang.
                self.approvals.reject(call.id, reason="no approver available")
            approval = fut.result()
            self.approvals.discard(call.id)
            if isinstance(approval, _Suspension):
                # Answered later: the call stays dangling for a resume to ask
                # again (``_tool_phase`` lets running calls finish first). A
                # stop that landed meanwhile still has the last word.
                self.cancel_token.check()
                raise RunSuspended(
                    _with_reason(
                        f"Tool {call.name} is waiting for approval", approval.reason
                    ),
                    call=call,
                    reason=approval.reason,
                )
            if not approval.approved:
                denial = _with_reason(
                    f"Tool {call.name} was not approved", approval.reason
                )
                yield self._rejected(state, call, denial)
                return
            # A stop issued while the call waited on the human is the last
            # word: an approval that lands alongside it must not run the call.
            # Same contract as the check at the top — the call stays dangling
            # for a resume to re-ask.
            self.cancel_token.check()

        outcome.ready = (tool, args)

    async def execute(
        self,
        call: ToolCall,
        tool: Tool,
        args: dict[str, Any],
        *,
        state: RunState,
        tracer: Tracer,
        held: bool = False,
    ) -> AsyncGenerator[events.Event, None]:
        """Run one preflighted call to its terminal outcome.

        ``ToolCallStarted``, the invocation inside a ``tool_call_span``,
        rendering, truncation, the transcript append,
        and ``ToolCallCompleted``. Every terminal outcome (success, tool
        error, render failure) appends exactly one :class:`ToolResultEntry`;
        only a call whose task is canceled mid-flight (sibling cancellation
        when the batch aborts) appends nothing — it stays a pending call that
        a resume re-executes. Re-raises :class:`RunCancelled` (a run-global
        signal) and the tool's own :class:`RunSuspended` (it put its answer
        off: the call stays pending too); converts every other failure into
        an error result.

        May run concurrently with other ``execute`` calls of the same turn:
        it only appends to ``state.transcript`` (order-insensitive — results
        are ``call_id``-keyed).
        """

        yield events.ToolCallStarted(call=call)
        logger.info(
            "tool.start: %s call_id=%s args=%s",
            tool.name,
            call.id,
            truncate_repr(args),
        )

        # From here the tool may act, so a stop leaves the call in doubt until
        # its result lands. Counted after ToolCallStarted (a barrier's start
        # event awaits hooks, and a stop there runs nothing) and with no await
        # before the tool body. A call rerun by a resume (``held``) already
        # carries its mark from the last stop.
        if not held:
            state.in_doubt[call.id] += 1
        limit = tool.max_output_chars
        if limit is None:
            limit = state.agent.max_tool_output_chars
        try:
            # Set and reset with no yield between: this generator may be
            # resumed from another context after a yield, and reset() needs
            # the one set() ran in. A parallel call runs in its own task.
            limit_token = _output_limit.set(limit)
            try:
                with tool_call_span(tracer, name=tool.name, call_id=call.id):
                    result = await run_tool(
                        tool,
                        args,
                        state.run_ctx,
                        default_retries=state.agent.default_tool_retries,
                        default_timeout=state.agent.default_tool_timeout,
                    )
            finally:
                _output_limit.reset(limit_token)
            is_error = False
        except RunCancelled:
            # A run-control signal, not a tool failure — let it propagate so the
            # run terminates instead of being swallowed into a tool-error result.
            # Consistent with the pre-tool ``cancel_token.check()`` in preflight,
            # and the path an agent-as-tool sub-run takes when it inherits and
            # trips the parent's token.
            #
            # BudgetExceeded is deliberately NOT re-raised here: budgets are
            # scoped, not run-global. One escaping a tool is a *sub-run's own*
            # budget (agent-as-tool) — a recoverable delegation failure, fed
            # back to the model exactly like the sub-run's MaxTurnsExceeded.
            # This run's own budget needs no help from this path: the loop
            # re-checks it before the next tool call (in preflight) and at
            # every turn boundary, so an actually-exhausted run still stops at
            # the next safe point before any further model call or tool
            # execution.
            raise
        except Exception as exc:
            if isinstance(exc, RunSuspended) and exc.call in (None, call):
                # The tool put its answer off (ask_human, say): the run stops
                # at this call, which keeps no result for a resume to run it
                # again. (A sub-run's own suspension — an agent-as-tool's
                # approval — names its own call: that run's affair, reported
                # below like its other failures.)
                exc.call = call
                # Asking to be called again is the tool's own word that a
                # rerun is safe: not in doubt.
                _landed(state, call.id)
                raise
            # Libraries do raise message-less exceptions (a bare ConnectError
            # from a dropped connection); the class name beats "Tool error: ".
            result = f"Tool error: {str(exc) or type(exc).__name__}"
            is_error = True
            logger.warning(
                "tool.error: %s call_id=%s (%s: %s)",
                tool.name,
                call.id,
                type(exc).__name__,
                exc,
            )
            yield events.ToolCallFailed(error=exc, call=call)

        parts: list[ContentPart] | None = None
        if is_error:
            # The "Tool error: ..." string built above is runner-produced and
            # final. Renderers format a tool's *return value*; routing error
            # strings through them forced every renderer to special-case
            # strings, and a success-shape renderer would crash here and mask
            # the real failure behind "result rendering failed".
            result_text = result
        elif (parts := coerce_parts(result)) is not None:
            # A parts return is its own rendering: the entry keeps the parts
            # and ``output`` is their textual projection, so renderers (which
            # format plain return values) are bypassed.
            result_text = project_parts(parts)
        else:
            try:
                # A renderer is part of the call too (it may build the UI
                # result). Reset before the handlers below, which yield.
                limit_token = _output_limit.set(limit)
                try:
                    result_text = await render_tool_result(
                        tool,
                        result,
                        state.run_ctx,
                        default=state.agent.tool_result_renderer,
                    )
                finally:
                    _output_limit.reset(limit_token)
            except RunCancelled:
                raise
            except Exception as exc:
                # The tool itself already ran; only rendering failed. Convert
                # to an error result instead of crashing the run — a crash
                # here would leave a dangling call, and a resume would then
                # re-execute the (possibly non-idempotent) tool. BudgetExceeded
                # included, as in the invoke path above: budgets are scoped,
                # and this run's own budget is re-checked at the next safe
                # point regardless.
                logger.warning(
                    "tool.render_error: %s call_id=%s (%s: %s)",
                    tool.name,
                    call.id,
                    type(exc).__name__,
                    exc,
                )
                yield events.ToolCallFailed(error=exc, call=call)
                result = f"Tool error: result rendering failed: {exc}"
                result_text = result
                is_error = True

        # Cap what enters the transcript: everything downstream (run memory,
        # checkpoints, session storage) pays for the full string, so huge
        # outputs are cut at the source and their retained raw value dropped.
        # The transient ToolCallCompleted event still carries the original
        # result for observability. A parts result keeps no ``raw`` — the
        # parts themselves are the structured value.
        raw_value: object = result if parts is None else None
        if limit is not None and len(result_text) > limit:
            logger.info(
                "tool.truncate: %s call_id=%s output %d chars > limit %d",
                tool.name,
                call.id,
                len(result_text),
                limit,
            )
            result_text = truncate_tool_output(result_text, limit)
            raw_value = None
            # A parts result that trips the cap (a huge text part) degrades to
            # the truncated text: keeping the parts would put the untruncated
            # content on the wire for providers that send them as blocks.
            parts = None
        elif len(result_text) > _KEEP_RAW_MAX_CHARS:
            raw_value = None

        state.transcript.append(
            ToolResultEntry(
                call_id=call.id,
                output=result_text,
                raw=raw_value,
                is_error=is_error,
                parts=parts,
            )
        )
        _landed(state, call.id)
        if not is_error:
            logger.info(
                "tool.done: %s call_id=%s result=%s",
                tool.name,
                call.id,
                truncate_repr(result_text),
            )
        yield events.ToolCallCompleted(
            call=call, result=result, is_error=is_error, output=result_text
        )

    def _rejected(
        self, state: RunState, call: ToolCall, err: str
    ) -> events.ToolCallCompleted:
        """Record a pre-execution rejection and return the event to yield.

        The one place every rejected call (unknown tool, malformed arguments, failed approval check, denial) writes its error
        :class:`ToolResultEntry` and builds the matching ``ToolCallCompleted``
        — so the transcript and event shape can't drift between outcomes. Also
        the one place a malformed call is normalized for re-serialization: any
        rejection reason can pair with unparseable arguments, so we sanitize
        here rather than in only the JSON-decode branch.
        """
        state.transcript.append(
            ToolResultEntry(call_id=call.id, output=err, is_error=True)
        )
        _normalize_call_args(state, call.id)
        return events.ToolCallCompleted(
            call=call, result=err, is_error=True, output=err
        )

    async def _review(
        self,
        handler: "ApprovalHandler | None",
        call: ToolCall,
        verdict: Verdict,
        state: RunState,
    ) -> Literal["allow", "ask"]:
        """The handler's advice on ``call`` (``ApprovalRequired.review``). It
        sees a copy of the request with no channel, so it can settle nothing:
        whoever asked decides. Only an explicit approval is ``"allow"``."""
        if handler is None:
            return "ask"
        view = events.ApprovalRequired(
            call=replace(call), reason=verdict.reason, scopes=verdict.scopes
        )
        try:
            decision = await _consult(handler, view, state)
        except Exception as exc:
            logger.warning(
                "approval_handler.error: call_id=%s, on review (%s: %s)",
                call.id,
                type(exc).__name__,
                exc,
            )
            return "ask"
        answer = _as_decision(decision)
        if answer is _INVALID_DECISION:
            logger.warning(
                "approval_handler.invalid: call_id=%s, on review (%s)",
                call.id,
                truncate_repr(decision),
            )
        return "allow" if answer is not None and answer.approved is True else "ask"


async def _consult(
    handler: "ApprovalHandler", request: events.ApprovalRequired, state: RunState
) -> object:
    decision = handler(request, state.run_ctx)
    if inspect.isawaitable(decision):
        decision = await decision
    return decision


def _as_decision(decision: object) -> Approval | None:
    """A handler's answer as an approval, None for ``"ask"`` (no decision).
    The declared ``ApprovalDecision`` contract: ``bool``, ``"allow"`` /
    ``"deny"`` / ``"ask"``, or an ``Approval``; anything else is a denial
    with a reason, matching the run's fail-closed posture."""
    if isinstance(decision, Approval):
        # Not by truthiness: Approval("deny") must not approve.
        return decision if isinstance(decision.approved, bool) else _INVALID_DECISION
    if isinstance(decision, bool):
        return Approval(decision)
    if isinstance(decision, str):
        token = decision.strip().lower()
        if token == "ask":
            return None
        if token in ("allow", "deny"):
            return Approval(token == "allow")
    return _INVALID_DECISION


_INVALID_DECISION = Approval(False, "the approval handler returned an invalid decision")


def _with_reason(text: str, reason: str) -> str:
    return f"{text}: {reason}" if reason else f"{text}."
