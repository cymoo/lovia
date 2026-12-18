"""Stream events emitted by :meth:`Runner.stream`.

Streaming and observability share the same event types. Events are pure
data — control plumbing (approvals, cancellation) lives elsewhere. See
:mod:`lovia.approvals` for the back-channel used by
:class:`ApprovalRequired`.

Each event has one category base, chosen by what it is about — the run, a
turn, a streamed delta, a message, a tool call, the context window. Failure is
not a category: :class:`ToolCallFailed` is a :class:`ToolEvent`,
:class:`ModelRetrying` a :class:`TurnEvent`, :class:`RunFailed` a
:class:`RunEvent`.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from .transcript import TranscriptEntry
from .messages import ToolCall, Usage
from .types import JsonObject

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .agent import Agent
    from .approvals import ApprovalChannel, Verdict
    from .parts import ContentPart
    from .providers.base import ModelSettings, Provider
    from .runtime.result import RunResult

__all__ = [
    "ApprovalRequired",
    "CompactionNotice",
    "ContextCompacted",
    "ContextCompacting",
    "ContextEvent",
    "DeltaEvent",
    "Event",
    "InputRejected",
    "MessageCompleted",
    "MessageEvent",
    "ModelCallStarted",
    "ModelRetrying",
    "OutputDiscarded",
    "ReasoningDelta",
    "RunCompleted",
    "RunEvent",
    "RunFailed",
    "RunStarted",
    "TextDelta",
    "ToolCallCompleted",
    "ToolCallFailed",
    "ToolCallProgress",
    "ToolCallStarted",
    "ToolEvent",
    "TurnEnded",
    "TurnEvent",
    "TurnStarted",
    "UserMessageInjected",
]


@dataclass
class Event:
    """Base class for all events. Useful for ``isinstance`` filtering."""


@dataclass
class RunEvent(Event):
    """Base class for run-level lifecycle events."""


@dataclass
class TurnEvent(Event):
    """Base class for per-turn events: its lifecycle, its model call's request
    and retries."""


@dataclass
class DeltaEvent(Event):
    """Base class for streamed model deltas."""


@dataclass
class MessageEvent(Event):
    """Base class for completed assistant-message events."""


@dataclass
class ToolEvent(Event):
    """Base class for tool-call events: start, progress, approval, failure, result."""


@dataclass
class ContextEvent(Event):
    """Base class for context-management events."""


@dataclass
class RunStarted(RunEvent):
    agent: "Agent[Any]"


@dataclass
class TurnStarted(TurnEvent):
    agent: "Agent[Any]"
    turn: int


@dataclass
class TurnEnded(TurnEvent):
    agent: "Agent[Any]"
    turn: int


@dataclass
class TextDelta(DeltaEvent):
    """A partial assistant text fragment emitted during streaming."""

    delta: str


@dataclass
class ReasoningDelta(DeltaEvent):
    """A partial chain-of-thought fragment from providers that expose it.

    Surface in your UI as collapsed/secondary text — these fragments are not
    part of the user-visible response and must not be relied on for behavior.
    """

    delta: str


@dataclass
class OutputDiscarded(DeltaEvent):
    """The partial output streamed so far for the current turn was discarded.

    Emitted when the runner recovers from a transient mid-stream error by
    retrying or falling back to another provider (see
    :attr:`~lovia.RetryPolicy.restart_on_partial`). Streamed deltas are
    provisional until :class:`MessageCompleted`; this event invalidates every
    :class:`TextDelta` / :class:`ReasoningDelta` emitted since the turn began.
    A consumer that renders deltas live must clear what it has shown for the
    current turn — a fresh stream that replaces it follows. The persistent
    transcript is unaffected (it is assembled only once the turn completes).
    """


@dataclass
class MessageCompleted(MessageEvent):
    """One assistant turn fully assembled.

    ``entries`` is the slice of new :class:`TranscriptEntry` values produced by that
    turn — typically a :class:`ReasoningEntry`, an :class:`AssistantTextEntry`,
    and any :class:`ToolCallEntry`\\ s the model requested. Subscribers can
    pattern-match on the concrete entry types.

    ``usage`` is that model call's own token usage (the run's total arrives
    with :class:`RunCompleted`); its ``input_tokens`` is the prompt the call
    sent — how full the context is right now. ``context_window`` is the window
    the context policy budgeted that prompt against
    (:attr:`~lovia.context.policy.ContextResult.window`), or ``None`` when none is
    known. ``finish_reason`` is why the provider ended the call, as it reported
    it (``"stop"``, ``"length"`` for a ``max_tokens`` cut, ``"tool_calls"``,
    …), or ``None`` when it reported none.
    """

    entries: list[TranscriptEntry]
    usage: Usage = field(default_factory=Usage)
    context_window: int | None = None
    finish_reason: str | None = None


@dataclass
class UserMessageInjected(MessageEvent):
    """A mid-run injected message, consumed at the start of a turn.

    Emitted when the runner takes a :class:`~lovia.steering.Mailbox` entry and
    appends it to the transcript as a ``user`` message, so a live consumer can
    render the injected turn at the right point in the stream. ``turn`` is the
    turn number at whose start the message was consumed. ``origin`` is who
    produced it (``InputEntry.origin``): not everything injected was typed.
    ``token`` is the one its ``push`` returned, so a sender can tell which of
    its messages this is.
    """

    content: "str | list[ContentPart]"
    turn: int
    origin: str = "user"
    token: str | None = None


@dataclass
class InputRejected(MessageEvent):
    """A mailbox message an input guardrail refused, at the start of a turn.

    The message is dropped — it never enters the transcript, and the model is
    not told — and the run goes on. The event carries no content: ``token``
    (its ``push``'s) says which message it was, ``origin`` who produced it,
    and ``reason`` what the guardrail gave.
    """

    token: str
    origin: str
    reason: str
    turn: int


@dataclass
class ToolCallStarted(ToolEvent):
    """Emitted just before a tool actually runs.

    Only fires for calls that reach execution. Calls rejected beforehand —
    unknown tool, malformed arguments, or denied approval — skip straight to
    :class:`ToolCallCompleted` with ``is_error=True`` and never emit this event.

    Tool calls of one turn execute concurrently (unless a tool opts out via
    ``Tool.parallel=False``), so events of *different* calls may interleave;
    correlate by ``ev.call.id``. For any single call, ``ToolCallStarted``
    still precedes its own ``ToolCallCompleted``.
    """

    call: ToolCall


@dataclass
class ToolCallProgress(ToolEvent):
    """How far a running tool call has got, as the tool reported it
    (:func:`~lovia.tools.progress_reporter`; MCP tools report what their
    server sends).

    Latest wins: each one replaces the call's previous status — a UI shows
    the newest, a reconnecting one needs only the newest. ``message`` is free
    text and may span lines (at most 16,384 characters, keeping the tail);
    ``progress`` and ``total`` are optional, finite counts.

    Only between the call's :class:`ToolCallStarted` and its
    :class:`ToolCallCompleted`, at most one per quarter second per call, and
    best effort: a tool that reports and returns at once may send none.
    Never written to the transcript, the checkpoint or the session.
    """

    call: ToolCall
    message: str = ""
    progress: float | None = None
    total: float | None = None


@dataclass
class ToolCallCompleted(ToolEvent):
    """Emitted once a tool call reaches a terminal outcome.

    May arrive **without** a preceding :class:`ToolCallStarted` when the call was
    rejected before execution (see above), so consumers must not assume the two
    pair up. ``is_error`` plus ``result`` distinguish the outcomes (e.g. the
    "is not available" / "Invalid JSON" / "was not approved" messages).
    Completions arrive in completion order, not request order — with parallel
    execution a later-requested call can finish first (see
    :class:`ToolCallStarted` on interleaving).
    """

    call: ToolCall
    result: Any
    """The raw, un-rendered return value — for observability and type-aware
    consumers (e.g. the todo card)."""

    is_error: bool = False
    output: str = ""
    """The rendered result string the model received — the live twin of
    ``ToolResultEntry.output``."""

    interrupted: bool = False
    """The run wrote this error result itself when
    :meth:`~lovia.steering.Mailbox.interrupt` cut the batch short: the call
    was cut while running, its outcome unknown (it may still act, e.g. on a
    remote host), or never started. ``output`` says which."""


@dataclass
class ApprovalRequired(ToolEvent):
    """Emitted before a tool whose permission verdict is ``ask`` runs.

    ``reason`` says why the call needs a human ("Pushes to a remote.",
    "Reads outside the workspace root (~/.ssh)."), empty when nothing beyond
    "not pre-approved"; ``scopes`` names what an "always allow" grant would
    cover (``("shell:git push",)``; a compound command may need several, all
    granted together), empty when no such grant should be offered. Both come
    from the tool's :class:`~lovia.approvals.Verdict`.

    A streaming consumer resolves the request by calling :meth:`approve` or
    :meth:`reject` on the event (any time before its loop yields control
    back to the runner), or puts it off with :meth:`suspend`. Out-of-band
    callers can resolve by ``ToolCall.id`` via the
    :class:`~lovia.approvals.ApprovalChannel` accessible from
    :attr:`RunHandle.approvals`. Setting ``Agent.approval_handler`` provides
    a programmatic policy as a third option. A consumer with an approval
    flow of its own can first ask that handler for advice with
    :meth:`review`.

    If none of those paths resolve the request, the runner defaults to
    **deny** so the run cannot hang. Resolve or suspend the request before
    pulling the stream again.

    While the stream is suspended at this event, other tool calls of the same
    turn may still be executing; their events are delivered after the
    consumer resumes the stream.
    """

    call: ToolCall
    reason: str = ""
    scopes: tuple[str, ...] = ()
    # Back-channel reference. Kept private so events stay declarative —
    # callers should prefer ``approve()`` / ``reject()`` on the event or
    # the channel API on ``RunHandle.approvals``.
    _channel: "ApprovalChannel | None" = field(default=None, repr=False)
    # The tool's permission check for this call, bound by the runner.
    _judge: "Callable[[], Verdict | Awaitable[Verdict]] | None" = field(
        default=None, repr=False
    )
    # The agent's approval_handler on a detached copy of this request, bound
    # by the runner when the agent has one.
    _review: "Callable[[], Awaitable[Literal['allow', 'ask']]] | None" = field(
        default=None, repr=False
    )

    async def review(self) -> "Literal['allow', 'ask']":
        """Ask the agent's ``approval_handler`` about this request, for advice
        only: ``"allow"`` means approve this one call, ``"ask"`` leave it to
        a person. Settles nothing — the caller then calls :meth:`approve`, or
        asks in its own way.

        The handler gets the run's context and a copy of the request with no
        channel: calling ``approve()``, ``reject()`` or ``suspend()`` on it
        raises. Only an explicit yes (``True``, ``"allow"``, an ``Approval``
        that approves) is ``"allow"``; a denial, ``"ask"``, an invalid
        answer, an error, or no handler at all is ``"ask"``. The handler is
        asked once per request: a later or concurrent ``review()`` (a hook's
        and the consumer's, say) gets the same answer, and the runner does
        not ask it again — left unresolved, the request is denied."""
        if self._review is None:
            return "ask"
        try:
            return await self._review()
        except Exception:  # noqa: BLE001 — advice only: a person decides
            return "ask"

    async def recheck(self) -> "Verdict":
        """Judge the call again by its tool's permission, as things stand
        now — for a consumer that changed the permissions while the request
        waits (a serving layer switching the conversation's mode). The
        verdict is the consumer's to act on: ``allow`` or ``deny`` it may
        settle with :meth:`approve` / :meth:`reject`; ``ask`` still needs a
        person. A request built outside the runner, or a check that fails,
        comes back as ``ask``: nothing is settled on a guess."""
        from .approvals import Verdict, as_verdict

        still_asks = Verdict("ask", self.reason, self.scopes)
        if self._judge is None:
            return still_asks
        try:
            verdict = self._judge()
            if inspect.isawaitable(verdict):
                verdict = await verdict
            return as_verdict(verdict)
        except Exception:  # noqa: BLE001 — fail closed: a person decides
            return still_asks

    def approve(self) -> None:
        """Allow the tool call to proceed."""
        self._require_channel().approve(self.call.id)

    def reject(self, reason: str = "") -> None:
        """Block the tool call. ``reason`` (the user's words, say) is passed to
        the model in the denial, so it can change course instead of retrying."""
        self._require_channel().reject(self.call.id, reason=reason)

    def suspend(self, reason: str = "") -> None:
        """Answer later: nobody can decide now. The run lets calls already
        running finish, then stops with :class:`~lovia.exceptions.RunSuspended`,
        leaving this call without a result. Resuming the run judges the call
        again and, if it still asks, asks again. Also usable from an
        ``approval_handler``."""
        self._require_channel().suspend(self.call.id, reason=reason)

    def _require_channel(self) -> "ApprovalChannel":
        if self._channel is None:
            raise RuntimeError(
                "ApprovalRequired event has no channel attached. It was built "
                "outside the runner, or is the copy review() hands an "
                "approval_handler, which only advises."
            )
        return self._channel


@dataclass
class ToolCallFailed(ToolEvent):
    """A non-terminal error scoped to one tool call.

    Emitted for tool failures, render failures, and approval predicate/handler
    errors; the run continues (the model sees an error result). This event
    carries the actual exception; the paired
    :class:`ToolCallCompleted` (``is_error=True``) carries the string the
    model sees. Terminal run-level failures are :class:`RunFailed` instead.
    """

    error: BaseException
    """The exception raised while processing the call."""

    call: ToolCall | None = None
    """The tool call being processed when the error occurred. Needed to
    attribute an error once one turn's tool events interleave across
    concurrently-executing calls."""


@dataclass
class ModelCallStarted(TurnEvent):
    """A model call is about to go out: the request, as lovia sends it.

    Emitted once per request the loop builds, before its first attempt; a
    transient retry resends the same request and emits :class:`ModelRetrying`
    instead, while the second request a context overflow builds emits a
    second ``ModelCallStarted``. :class:`MessageCompleted` follows when the
    call succeeds; a call that fails or is stopped has none.

    The request is lovia's own view, not the provider's wire payload: what an
    adapter adds from its own configuration (an output cap or reasoning
    effort given to its constructor, cache breakpoints) is not in it. Read the
    entries and tools; don't mutate them — the entries are the objects being
    sent. A stop requested while this event is handled ends the run before
    the request goes out.
    """

    agent: "Agent[Any]"
    """The agent whose model is called."""

    turn: int
    """The turn the call belongs to, as in :class:`TurnStarted`."""

    provider: "Provider"
    """The provider the call goes to (``provider.model`` names the model)."""

    entries: list[TranscriptEntry]
    """The entries sent, in order: the transcript as the context policy shaped
    it (a system prompt, when there is one, first), with images replaced for a
    model that takes none, then any entries view injectors added for this
    call only."""

    tools: list[JsonObject]
    """The tool schemas offered; empty when none."""

    settings: "ModelSettings"
    """The agent's model settings the call was made with."""

    response_format: JsonObject | None = None
    """The native structured-output format requested, or ``None``."""

    injected: int = 0
    """How many trailing ``entries`` view injectors added for this call only
    (reminders and the like), as opposed to entries of the transcript or a
    compaction's stand-ins for them."""


@dataclass
class ModelRetrying(TurnEvent):
    """A model call failed transiently and will be tried again.

    Emitted per :class:`~lovia.RetryPolicy`, just before the backoff sleep, so
    a UI can say "retrying" instead of looking stalled. Non-terminal: the next
    attempt follows ``delay`` seconds later. A give-up emits no
    ``ModelRetrying``: the error surfaces as :class:`RunFailed`.
    """

    agent: "Agent[Any]"
    """The agent whose model call is retried."""

    turn: int
    """The turn the call belongs to, as in :class:`TurnStarted`."""

    error: BaseException
    """The exception the failed attempt raised."""

    attempt: int
    """The failed attempt's number, 1-based."""

    max_attempts: int
    """``RetryPolicy.max_attempts``, so ``attempt + 1`` of it comes next."""

    delay: float
    """Seconds until the next attempt."""


@dataclass
class RunCompleted(RunEvent):
    result: "RunResult"


@dataclass
class RunFailed(RunEvent):
    """Terminal event: the run ended without a result.

    Exactly one of :class:`RunCompleted` / :class:`RunFailed` closes every
    stream — iteration then ends; it never raises. ``error`` is the exception
    the run ended with (:class:`~lovia.exceptions.RunCancelled` for a
    cooperative cancel, :class:`~lovia.exceptions.BudgetExceeded`,
    :class:`~lovia.exceptions.ProviderError`, ...), and
    :meth:`~lovia.RunHandle.result` raises that same exception.
    """

    error: BaseException


@dataclass
class CompactionNotice:
    """A JSON-safe record of one context compaction — what it did, for display.

    Built once by the loop from a :class:`~lovia.context.policy.ContextResult` and the
    reactive flag, then reused three ways: embedded in :class:`ContextCompacted`
    for the live stream, held on ``RunState.context_notices``, and stowed with
    the run's others in its finished segment's ``meta`` for the web UI to
    replay on reload. The generic fields are typed; ``detail`` is the
    policy-authored, human-readable tail (e.g. ``["context was 85% full", "2
    tool results offloaded"]``) that the UI renders verbatim — a custom policy
    fills it however it likes. ``position`` says where in the run it happened:
    how many of the run's own entries (its input included) came before it —
    what the model call it shaped produced comes after. ``None`` when unknown.
    ``usage`` is what the policy's own model calls (a summary) spent on it —
    already in the run's usage — or ``None`` when it made none.
    """

    reason: str
    reactive: bool
    summary: str | None = None
    tokens_before: int | None = None
    tokens_after: int | None = None
    detail: list[str] = field(default_factory=list)
    position: int | None = None
    usage: Usage | None = None


@dataclass
class ContextCompacting(ContextEvent):
    """The context policy is doing slow compaction work before the model call.

    Emitted when a policy calls
    :attr:`~lovia.context.policy.CompactionRequest.announce_compacting` (the default
    pipeline: before its first summary call) and is still working, so a UI can
    say "compacting" instead of looking stalled. Always paired: ``active=True``
    is followed by ``active=False`` once the policy returns or raises, before
    any :class:`ContextCompacted` or terminal event. Quick compactions emit
    neither.
    """

    active: bool


@dataclass
class ContextCompacted(ContextEvent):
    """Emitted when the context policy produced a compacted view.

    ``entries_after`` is the view the runner sent to the provider for this turn
    only — it is not written back to the Session; the full transcript, still
    the source of truth, is the handler's ``ctx.entries``. ``notice`` is the JSON-safe
    :class:`CompactionNotice` describing what happened (reason, token delta,
    policy-authored detail, and any summary text); the loop stows the same object
    in the finished segment's ``meta`` so the web UI can replay it on reload.
    """

    session_id: str | None
    entries_after: list[TranscriptEntry]
    notice: CompactionNotice
