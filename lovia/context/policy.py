"""The context-policy contract between the runner and compaction strategies.

A :class:`ContextPolicy` turns the full transcript into the (smaller) list of
entries sent to the provider for *one* model call. It never mutates the
transcript and never writes to the :class:`~lovia.Session` — the real
conversation remains the single source of truth, so a bad compaction can only
affect model calls, never stored history.

The default implementation is :class:`~lovia.context.Compaction`; see
:mod:`lovia.context` for the full picture.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Protocol, Sequence

from ..messages import Usage
from ..providers.base import Provider
from ..reliability import CancelToken
from ..transcript import TranscriptEntry

if TYPE_CHECKING:
    from ..tools import Tool


def _noop() -> None:
    return None


@dataclass
class CompactionRequest:
    """Everything a context policy needs to produce a per-call view."""

    entries: list[TranscriptEntry]
    """The full, real transcript. **Read-only** — a policy returns a new
    list for the model call and never mutates ``entries``."""

    provider: Provider | None = None
    """Provider selected for the next model call, if known."""

    model: str | None = None
    """Model name passed to the provider."""

    tools: Sequence["Tool"] = ()
    """Tools whose schemas ride alongside ``entries`` in the provider request.
    A fixed per-call payload, not part of the transcript — the default
    pipeline counts it into its token estimate, because an MCP-heavy tool set
    can dwarf a small transcript."""

    last_input_tokens: int | None = None
    """The previous call's real provider input-token count — of the view
    :attr:`last_view_id` names. On a run's first call, the previous run's
    final call, carried in the session when its view had an id. ``None`` when
    that call reported none or nothing pairs (a resumed run's first call, an
    overflow retry). Lags the current transcript by one call; the default
    pipeline uses it to *calibrate* its estimates rather than trusting it
    directly."""

    overflow: bool = False
    """``True`` when the provider already raised
    :class:`~lovia.ContextOverflowError`; compact more aggressively."""

    reported_window: int | None = None
    """The context window the endpoint named while rejecting the last prompt
    (:attr:`~lovia.ContextOverflowError.reported_window`). Set only on the
    reactive path. The endpoint refusing outranks every other source, so the
    default pipeline remembers it and caps the window with it from then on."""

    scratch: dict[str, Any] = field(default_factory=dict)
    """Mutable state owned by the runner, seeded fresh at run start. A policy
    keeps its derived state here (the default pipeline stores its sticky
    decisions and calibration); the runner round-trips it through the
    checkpoint for resume and persists it to the finished run's
    session-segment ``meta``, so the next run on the same session inherits it
    — no extra hook needed."""

    usage: Usage = field(default_factory=Usage)
    """Spend of the policy's **own** model calls on this request (the default
    pipeline's summaries). Add to it from a summarizer or a custom policy;
    the runner folds it into the run's usage and budget when ``compact``
    returns — or raises — without touching the calibration it keeps for the
    main call."""

    last_view_id: str | None = None
    """:attr:`ContextResult.view_id` of the view :attr:`last_input_tokens`
    measured, or ``None`` when that view had none. A policy that keeps an
    estimate per view pairs the count with it only when this matches the id
    it stored: a session can switch policies between runs, so the count may
    measure a view some other policy built. Pass it on when rebuilding a
    request — without it the default pipeline skips the sample."""

    announce_compacting: Callable[[], None] = _noop
    """Call right before slow work (a summary model call): while the policy
    is still working, the runner brackets it with
    :class:`~lovia.events.ContextCompacting`. Idempotent, and a no-op outside
    a run; leave quick work unannounced."""

    cancel_token: CancelToken = field(default_factory=CancelToken)
    """The run's cancel token. A stop also cancels the task ``compact`` runs
    in, so whatever it awaits ends in ``CancelledError``: save what is decided
    on the way out and let it through. The runner then raises
    :class:`~lovia.RunCancelled`."""


@dataclass
class ContextResult:
    """The per-call view a context policy produced."""

    entries: list[TranscriptEntry]
    """Transcript entries to send to the provider for this call."""

    changed: bool = False
    """Whether ``entries`` differs from the input transcript. With a sticky
    policy this is ``True`` on every call after the first compaction (the
    view replays earlier decisions)."""

    compacted: bool = False
    """Whether **new** compaction decisions were made on *this* call. The
    runner emits :class:`~lovia.events.ContextCompacted` only when this is
    set, so sticky replays don't spam events."""

    reason: str | None = None
    """Stable machine-readable reason for the rewrite (e.g. ``"clear"``,
    ``"offload+summary"``, ``"reactive_summary"``, ``"sticky_replay"``)."""

    summary: str | None = None
    """Summary text newly produced during this call, if any."""

    tokens_before: int | None = None
    """Estimated prompt tokens this call would have sent without the
    decisions it made — for a sticky policy, the view with earlier decisions
    replayed. ``tokens_before → tokens_after`` is this call's own effect."""

    tokens_after: int | None = None
    """Estimated prompt tokens of the returned view."""

    window: int | None = None
    """The context window this call was budgeted against, when the policy
    knows one — configured, reported by the endpoint, or learned from an
    overflow. The runner forwards it as
    :attr:`~lovia.events.ModelCallCompleted.context_window`."""

    detail: list[str] = field(default_factory=list)
    """Human-readable bullets describing what the policy did this call
    (e.g. ``["2 tool results offloaded"]``), surfaced verbatim in the
    compaction notice and the web UI. Empty for a no-op or a replay."""

    view_id: str | None = None
    """An opaque id for this view, unique per call, when the policy keeps
    state about it (the default pipeline: its estimate, to calibrate
    against). The runner hands it back with the real input-token count of the
    call that sends the view — :attr:`CompactionRequest.last_view_id` — and
    carries both into the next run on the session. A wrapper that returns a
    delegate's result with ``entries`` changed must clear it: the count would
    then measure a view the id doesn't describe."""


class ContextPolicy(Protocol):
    """Strategy that produces the per-call view of the transcript.

    The only required method is :meth:`compact`. A policy may also define
    **optional hooks** the runner reads when present (kept off the protocol so
    a minimal policy needs nothing but ``compact``):

    * ``tools(self) -> list[Tool]`` — extra tools the runner injects whenever
      this policy is active (e.g. the default :class:`Compaction` provides a
      ``recall_tool_result`` bound to its store). A user tool of the same name
      wins; the policy tool is skipped.
    * ``context_window: int | None`` — declaring this attribute tells the
      runner the policy budgets against a window: when its value is ``None``,
      the runner asks the endpoint to report one (a one-shot ``/models``
      probe, memoized per process) before the first model call, so
      ``context_window(req.provider)`` has an answer by the time ``compact``
      runs. A policy *without* the attribute (like :class:`NoopContextPolicy`)
      never needs a window, and the probe is skipped entirely.

    The runner persists ``req.scratch`` verbatim — to the checkpoint for resume,
    and to the finished segment's ``meta`` for the next run on the same session —
    so a policy carries cross-run state simply by writing it there; no extra
    hook, and the same blob restores in both cases.
    """

    async def compact(self, req: CompactionRequest) -> ContextResult:
        """Return the view to send to the provider for the next model call.

        Must not mutate ``req.entries`` — the result is used only for one
        provider call. Durable decisions belong in ``req.scratch``.
        """
        ...


class NoopContextPolicy:
    """A context policy that never modifies the transcript."""

    name = "noop"

    async def compact(self, req: CompactionRequest) -> ContextResult:
        """Return ``req.entries`` unchanged."""
        return ContextResult(entries=req.entries)


__all__ = [
    "CompactionRequest",
    "ContextPolicy",
    "ContextResult",
    "NoopContextPolicy",
]
