"""Translate lovia stream events to SSE envelopes.

Each emitted line follows the standard ``event: <type>\\ndata: <json>\\n\\n``
shape. Sent to the wire via ``sse-starlette``'s ``EventSourceResponse`` for
correct keep-alive and disconnect semantics.

The wire protocol is the TypedDicts below: :data:`CHAT_EVENTS` for the chat
streams, :data:`LIFECYCLE_EVENTS` for ``GET /api/events``. A run event's frame
has the event's name in snake_case (``ToolCallStarted``: ``tool_call_started``);
the other names are the web layer's own. The HTTP API docs
tables are checked against both registries (``tests/web/test_protocol.py``),
and the OpenAPI document carries them as schemas (``app.py``), so a payload
field is typed ``Any`` / ``dict[str, Any]`` where it holds any JSON: pydantic
cannot build lovia's recursive ``JsonValue`` alias.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, AsyncIterator, Callable, Literal, cast

# Not typing's: pydantic builds a schema (the OpenAPI document) only from this
# one before Python 3.12. It comes with pydantic, so it is no new dependency.
from typing_extensions import TypedDict

from ..types import JsonObject, JsonValue
from .. import events
from ..exceptions import LoviaError, ProviderError
from ..messages import Usage
from ..parts import ContentPart, ImagePart, TextPart, coerce_parts
from ..plugins import TodoItem
from ..plugins.subagents import leg_started
from ..transcript import (
    AssistantTextEntry,
    ReasoningEntry,
    ToolCallEntry,
    TranscriptEntry,
)
from .errors import RunErrorCode, run_error_code
from .schemas import RunErrorOut
from .stop_check import without_stop_check

# ---- chat stream payloads (POST /api/chat/stream, /api/chat/reconnect) ----


class SessionData(TypedDict):
    session_id: str
    # The run this stream follows — the id its run_started / run_finished
    # carry, stable across auto-chained legs and a resume.
    run_id: str


#: A live run's status: waiting on an approval card, or not.
LiveStatus = Literal["running", "blocked_on_approval"]


class SnapshotData(TypedDict):
    session_id: str
    status: LiveStatus
    entries: list[dict[str, Any]]


class DeltaData(TypedDict):
    delta: str


class EmptyData(TypedDict):
    pass


class ModelCallCompletedData(TypedDict):
    message: dict[str, Any]
    # This model call's usage (``usage_dict``; ``last_input_tokens`` is its
    # prompt, ``context_window`` the window it was budgeted against), so the
    # context ring moves during a run, not only at ``run_completed``.
    usage: dict[str, int]


class InputInjectedData(TypedDict):
    content: str
    turn: int
    origin: str  # who produced it (InputEntry.origin)
    token: str | None  # the id its sender gave or was given: which message it is


class InputRejectedData(TypedDict):
    """A queued message an input guardrail refused: dropped, the run goes on.
    No content — ``token`` tells its sender which message it was."""

    token: str
    origin: str
    reason: str
    turn: int


class _ToolCallRequired(TypedDict):
    id: str
    name: str
    arguments: str


class ToolCallStartedData(_ToolCallRequired, total=False):
    # Seconds the call had run, on a re-attach's replay; a live one just began.
    elapsed: float


class ToolCallProgressData(TypedDict):
    """A running call's latest progress: replaces the one before it."""

    id: str
    message: str  # free text, may span lines (≤ 16,384 characters)
    progress: float | None
    total: float | None


class ApprovalRequiredData(TypedDict):
    id: str
    name: str
    arguments: str
    # Why the call needs a decision, from the tool's permission verdict;
    # empty when nothing beyond "not pre-approved".
    reason: str
    # What "always allow" would cover (``["shell:git push"]``) — all of them,
    # remembered together; empty = don't offer.
    scopes: list[str]
    # True when remembered approvals already answered it: no card, just a note.
    granted: bool
    # When an unanswered request stops waiting live (epoch seconds): the run
    # suspends; null = never.
    expires_at: float | None


class _ApprovalResolvedRequired(TypedDict):
    id: str
    approved: bool
    # Who decided: the user (from any tab), a stop or send now, the chat's
    # permission mode, switched while the request waited, or the agent's
    # approval_handler as a reviewer, approving this one call before anyone
    # was asked (no ``approval_required`` came first). (Nobody in time: the
    # run suspends instead, see ``suspended``.)
    cause: Literal["user", "cancel", "policy", "reviewer"]


class ApprovalResolvedData(_ApprovalResolvedRequired, total=False):
    # Present (true) when send now settled it: the call did not run because
    # a new message came first — not a stop. (``input_injected`` says when
    # the run reads that message.)
    superseded: Literal[True]


class SuspendedData(TypedDict):
    # The call the run stopped at to wait for an answer — an approval card or
    # an ask_human question nobody answered in time, or a tool that put its
    # answer off. Answering it resumes the run.
    id: str


class _ToolCallCompletedRequired(TypedDict):
    id: str
    name: str
    output: str
    is_error: bool


class ToolCallCompletedData(_ToolCallCompletedRequired, total=False):
    images: list[dict[str, Any]]
    # With an error only: a call rejected before it started had no
    # ``tool_call_started`` frame, so this one carries all a client needs to
    # show it.
    arguments: str
    # The spawn id of the subagent task whose leg the call started.
    task: str


class _ToolCallFailedRequired(TypedDict):
    id: str
    name: str
    type: str
    message: str


class ToolCallFailedData(_ToolCallFailedRequired, total=False):
    """A call failed and the run goes on; its ``tool_call_completed`` follows,
    with what the model is told."""

    hint: str


class TodoData(TypedDict):
    call_id: str
    name: str
    todos: list[dict[str, Any]]


class TurnStartedData(TypedDict):
    turn: int
    agent: str


class ContextCompactingData(TypedDict):
    active: bool


class ContextCompactedData(TypedDict):
    """The :class:`~lovia.events.CompactionNotice` fields."""

    reason: str
    reactive: bool
    summary: str | None
    tokens_before: int | None
    tokens_after: int | None
    detail: list[str]
    position: int | None
    usage: dict[str, int] | None


class _RunFailedRequired(TypedDict):
    type: str
    message: str
    code: RunErrorCode


class RunFailedData(_RunFailedRequired, total=False):
    """``status_code``/``retryable`` come from a provider error; ``hint`` from
    any :class:`~lovia.exceptions.LoviaError` that carries one."""

    status_code: int
    retryable: bool
    hint: str


class ModelCallRetryingData(TypedDict):
    attempt: int
    max_attempts: int
    delay: float
    message: str


class _RunCompletedRequired(TypedDict):
    output: Any
    usage: dict[str, int]


class RunCompletedData(_RunCompletedRequired, total=False):
    """``direct`` (only ever ``True``): ``output`` is the run's last tool
    result — a ``return_direct`` tool ended it — so the page draws it as the
    answer. ``cut`` (likewise): the answer was cut at the output limit, so
    ``output`` is partial, or empty."""

    direct: bool
    cut: bool


class EntryAtData(TypedDict):
    run: str
    index: int


class TurnEntriesData(TypedDict):
    """Where a named user turn is and its reply's first answer (None when
    none came), as ``openChat(id, { entry })`` takes them."""

    question: EntryAtData
    answer: EntryAtData | None


class RefsData(TypedDict):
    refs: list[str]
    entries: list[TurnEntriesData]


@dataclass(frozen=True)
class UserTurnRefs:
    """The refs of the user turns a just-finished leg of a run holds, in order
    (api/serialization.py ``user_turn_refs``), and their ``entries`` one for
    one: published by the supervisor just before the leg's ``RunCompleted``
    so a live view can name those turns while ``run_completed`` stays the
    stream's last frame."""

    refs: list[str]
    entries: list[TurnEntriesData]


class TimingData(TypedDict):
    finished_at: float
    duration: float


@dataclass(frozen=True)
class LegTiming:
    """A just-finished leg's timing, as its segment recorded it
    (``Segment.meta["timing"]``): published by the supervisor just before the
    leg's ``RunCompleted``, so a live answer reads exactly as on replay."""

    finished_at: float
    duration: float


@dataclass(frozen=True)
class ApprovalAsked:
    """An ``ApprovalRequired`` as the client sees it, published in the event's
    place: either already answered by remembered approvals (``granted`` — a
    note, not a card) or waiting on the user until ``expires_at``."""

    request: events.ApprovalRequired
    granted: bool = False
    expires_at: float | None = None


@dataclass(frozen=True)
class ApprovalResolved:
    """How a card's request was settled — by whichever tab answered, the
    timeout, or a stop — so every attached client (and a replay of the
    current turn) stops offering a decision that is already made. Also how
    a reviewer approved a request no card was drawn for."""

    call_id: str
    approved: bool
    cause: Literal["user", "cancel", "policy", "reviewer"]
    # The decision's reason: kept with the outcome (a person's, for a
    # denial's badge), not sent.
    reason: str = ""
    # Send now denied it (cause ``cancel``): a new message came first.
    superseded: bool = False


@dataclass(frozen=True)
class Suspended:
    """The run stopped at a call to wait for its answer (a card nobody
    answered in time, or a tool that put its answer off), holding no slot.
    The card stays open; answering it resumes the run."""

    call_id: str


class UnavailableServer(TypedDict):
    name: str
    error: str


class MCPUnavailableData(TypedDict):
    servers: list[UnavailableServer]


@dataclass(frozen=True)
class MCPUnavailable:
    """Settings → MCP servers a run started without, and why: published as
    the run sets up its tools (:mod:`lovia.web.mcp`), so the chat can say
    which server did not connect while the run goes on without it."""

    servers: list[tuple[str, str]]


class ElicitationData(TypedDict):
    id: str
    # The MCP server's name in the configuration; null when it has none.
    server: str | None
    message: str
    # The form's flat JSON Schema; null when ``url`` is what is asked.
    schema: dict[str, Any] | None
    url: str | None
    # Seconds an unanswered one waits, and when that ends (epoch seconds);
    # both null when it waits as long as its call does.
    timeout: float | None
    expires_at: float | None


class ElicitationResolvedData(TypedDict):
    id: str
    action: Literal["accept", "decline", "cancel"]
    cause: Literal["user", "timeout", "cancel"]


@dataclass(frozen=True)
class ElicitationAsked:
    """An MCP server asks the user for input in the middle of a tool call
    (:mod:`lovia.web.elicitations`): a form to fill, or a link to open."""

    id: str
    server: str | None
    message: str
    schema: JsonObject | None
    url: str | None
    timeout: float | None
    expires_at: float | None


@dataclass(frozen=True)
class ElicitationResolved:
    """How an :class:`ElicitationAsked` ended. No values: what the user
    filled in goes to the server only, never into a replay."""

    id: str
    action: Literal["accept", "decline", "cancel"]
    cause: Literal["user", "timeout", "cancel"]


#: What the supervisor publishes besides the run's own events.
LegFrame = (
    UserTurnRefs
    | LegTiming
    | ApprovalAsked
    | ApprovalResolved
    | Suspended
    | MCPUnavailable
    | ElicitationAsked
    | ElicitationResolved
)


CHAT_EVENTS: dict[str, type] = {
    "session": SessionData,
    "snapshot": SnapshotData,
    "text_delta": DeltaData,
    "reasoning_delta": DeltaData,
    "output_discarded": EmptyData,
    "model_call_completed": ModelCallCompletedData,
    "input_injected": InputInjectedData,
    "input_rejected": InputRejectedData,
    "tool_call_started": ToolCallStartedData,
    "tool_call_progress": ToolCallProgressData,
    "tool_call_completed": ToolCallCompletedData,
    "tool_call_failed": ToolCallFailedData,
    "todo": TodoData,
    "approval_required": ApprovalRequiredData,
    "approval_resolved": ApprovalResolvedData,
    "suspended": SuspendedData,
    "turn_started": TurnStartedData,
    "model_call_retrying": ModelCallRetryingData,
    "context_compacting": ContextCompactingData,
    "context_compacted": ContextCompactedData,
    "refs": RefsData,
    "timing": TimingData,
    "mcp_unavailable": MCPUnavailableData,
    "elicitation": ElicitationData,
    "elicitation_resolved": ElicitationResolvedData,
    "run_completed": RunCompletedData,
    "run_failed": RunFailedData,
}

# ---- lifecycle payloads (GET /api/events) ----------------------------------


class RunStartedData(TypedDict):
    session_id: str
    run_id: str
    agent: str
    source: str


class RunErrorData(TypedDict):
    # ``schemas.RunErrorOut``, as a frame carries it.
    message: str
    code: str


def run_error_data(
    message: str | None, code: str | None, status: str
) -> RunErrorData | None:
    """A finished run's error for its ``run_finished`` frame: what its record
    will read as (:meth:`RunErrorOut.recorded`)."""
    error = RunErrorOut.recorded(message, code, status)
    if error is None:
        return None
    return RunErrorData(message=error.message, code=error.code)


#: How a run's record reads once the run is over (or suspended: ``waiting``).
FinishedStatus = Literal["completed", "failed", "cancelled", "interrupted", "waiting"]


class RunFinishedData(TypedDict):
    session_id: str
    run_id: str
    status: FinishedStatus
    error: RunErrorData | None
    source: str


class RunStatusData(TypedDict):
    # A live run started or stopped waiting on an approval or an ask_human
    # question: ``GET /api/runs`` says which (``pending_approval``,
    # ``waits_on``).
    session_id: str
    run_id: str
    status: LiveStatus


class _SessionCreatedRequired(TypedDict):
    session_id: str
    agent: str | None
    title: str | None


class SessionCreatedData(_SessionCreatedRequired, total=False):
    # Set when the chat was started in a directory that may be new to the
    # folder list (``start_session(workspace=)``): the page reloads the list.
    workspace_root: str


class SessionRetitledData(TypedDict):
    session_id: str
    title: str | None


class SessionUpdatedData(TypedDict):
    """A chat was pinned, unpinned, archived or brought back."""

    session_id: str
    pinned: bool
    archived: bool


class SessionDeletedData(TypedDict):
    """Chats were deleted: one with its tasks (``session_ids``), or every
    chat (``all``, with no ids)."""

    session_ids: list[str]
    all: bool


class SessionAppendedData(TypedDict):
    """Entries landed in a chat without a run (a parked subagent report)."""

    session_id: str


class SessionRewoundData(TypedDict):
    """A chat was rewound: messages were cut from its end."""

    session_id: str


class ProcessesChangedData(TypedDict):
    """A background command of the chat started or ended; refetch its list."""

    session_id: str
    running: int


class SessionWorkspaceChangedData(TypedDict):
    session_id: str
    workspace_mode: str | None
    workspace_mode_rev: int
    workspace_root: str | None


class ConfigChangedData(TypedDict):
    configured: bool
    model: str
    profile_id: str
    name: str


LIFECYCLE_EVENTS: dict[str, type] = {
    "run_started": RunStartedData,
    "run_finished": RunFinishedData,
    "run_status": RunStatusData,
    "session_created": SessionCreatedData,
    "session_retitled": SessionRetitledData,
    "session_updated": SessionUpdatedData,
    "session_deleted": SessionDeletedData,
    "session_appended": SessionAppendedData,
    "session_rewound": SessionRewoundData,
    "session_workspace_changed": SessionWorkspaceChangedData,
    "processes_changed": ProcessesChangedData,
    "config_changed": ConfigChangedData,
}


def approval_data(ev: ApprovalAsked) -> ApprovalRequiredData:
    """``ev`` as the ``approval_required`` frame (and ``RunInfo``) carry it."""
    req = ev.request
    return ApprovalRequiredData(
        id=req.call.id,
        name=req.call.name,
        arguments=req.call.arguments,
        reason=req.reason,
        scopes=list(req.scopes),
        granted=ev.granted,
        expires_at=ev.expires_at,
    )


def frame(
    event: str,
    data: Mapping[str, object],
    default: Callable[[object], object] | None = None,
) -> dict[str, str]:
    """One ``{"event", "data"}`` envelope, as ``EventSourceResponse`` sends it."""
    return {"event": event, "data": _dumps(data, default)}


def _dumps(payload: object, default: Callable[[object], object] | None = None) -> str:
    """``json.dumps`` that keeps non-ASCII text as itself.

    The default ``ensure_ascii=True`` renders CJK and emoji as ``\\uXXXX``
    escapes, which makes the raw event stream unreadable when inspected in
    devtools. SSE is UTF-8 and only splits lines on CR/LF, so unescaped text is
    safe on the wire.
    """
    return json.dumps(payload, ensure_ascii=False, default=default)


def usage_dict(
    usage: Usage,
    *,
    last_input_tokens: int | None = None,
    context_window: int | None = None,
) -> dict[str, int]:
    """The token-usage shape shared by REST + SSE responses (and run records).

    Cache counts ride along for cost visibility (the context ring's detail
    view); ``input_tokens`` already includes them — see :class:`Usage`. Note
    ``input_tokens`` is *cumulative* across the run's model calls;
    ``last_input_tokens`` (when known) is the final call's prompt size — the
    number that describes actual context fill — and ``context_window`` (when
    known) the window that call was budgeted against.
    """
    payload = {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
        "total_tokens": usage.total_tokens,
    }
    if last_input_tokens is not None:
        payload["last_input_tokens"] = last_input_tokens
    if context_window is not None:
        payload["context_window"] = context_window
    return payload


def _todo_payload(todos: list[TodoItem]) -> list[JsonObject]:
    return [
        {"content": t.content, "status": t.status, "active_form": t.active_form}
        for t in todos
    ]


def _text_parts(content: str | list[ContentPart]) -> str:
    """A steer's text, without ``text_of``'s ``[image]`` markers: the client
    splits the attachment note back into previews, as for history."""
    if isinstance(content, str):
        return without_stop_check(content)  # a schedule's fire into a live run
    return "".join(p.text for p in content if isinstance(p, TextPart))


def _entries_to_dict(entries: list[TranscriptEntry]) -> JsonObject:
    """Flatten the entries emitted in one assistant turn into a wire shape.

    The web UI only needs the user-facing pieces: assistant text, the
    reasoning trace, and any tool calls the model requested.
    """
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[JsonObject] = []
    for it in entries:
        if isinstance(it, AssistantTextEntry):
            if isinstance(it.content, str):
                text_parts.append(it.content)
        elif isinstance(it, ReasoningEntry):
            reasoning_parts.append(it.content)
        elif isinstance(it, ToolCallEntry):
            tool_calls.append(
                {"id": it.call_id, "name": it.name, "arguments": it.arguments}
            )
    return {
        "role": "assistant",
        "content": "".join(text_parts) or None,
        "reasoning": "".join(reasoning_parts) or None,
        "tool_calls": tool_calls or None,
    }


def _coerce(value: object) -> JsonValue:
    """Make non-JSON-serialisable outputs (e.g. pydantic models) safe for SSE."""
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        # mode="json" stringifies datetime/UUID/Decimal fields — a plain dump
        # keeps them as Python objects and json.dumps would then fail, killing
        # the SSE stream right before its `run_completed` event.
        try:
            return cast(JsonValue, dump(mode="json"))
        except TypeError:  # a model_dump that doesn't take mode
            return cast(JsonValue, dump())
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def tool_call_frame(
    ev: events.ToolCallStarted, elapsed: float | None = None
) -> dict[str, str]:
    """A call's ``tool_call_started`` frame; ``elapsed``, the seconds it has
    run, when a re-attach replays it."""
    data = ToolCallStartedData(
        id=ev.call.id, name=ev.call.name, arguments=ev.call.arguments
    )
    if elapsed is not None:
        data["elapsed"] = round(max(0.0, elapsed), 3)
    return frame("tool_call_started", data)


def event_to_sse(ev: events.Event | LegFrame) -> dict[str, str] | None:
    """Return a ``{"event": ..., "data": json}`` dict, or ``None`` to skip."""
    if isinstance(ev, UserTurnRefs):
        return frame("refs", RefsData(refs=ev.refs, entries=ev.entries))
    if isinstance(ev, ApprovalAsked):
        return frame("approval_required", approval_data(ev))
    if isinstance(ev, ApprovalResolved):
        data = ApprovalResolvedData(id=ev.call_id, approved=ev.approved, cause=ev.cause)
        if ev.superseded:
            data["superseded"] = True
        return frame("approval_resolved", data)
    if isinstance(ev, Suspended):
        return frame("suspended", SuspendedData(id=ev.call_id))
    if isinstance(ev, LegTiming):
        return frame(
            "timing", TimingData(finished_at=ev.finished_at, duration=ev.duration)
        )
    if isinstance(ev, MCPUnavailable):
        return frame(
            "mcp_unavailable",
            MCPUnavailableData(
                servers=[{"name": n, "error": e} for n, e in ev.servers]
            ),
        )
    if isinstance(ev, ElicitationAsked):
        return frame("elicitation", cast(ElicitationData, asdict(ev)))
    if isinstance(ev, ElicitationResolved):
        return frame("elicitation_resolved", cast(ElicitationResolvedData, asdict(ev)))
    if isinstance(ev, events.TextDelta):
        return frame("text_delta", DeltaData(delta=ev.delta))
    if isinstance(ev, events.ReasoningDelta):
        return frame("reasoning_delta", DeltaData(delta=ev.delta))
    if isinstance(ev, events.OutputDiscarded):
        return frame("output_discarded", EmptyData())
    if isinstance(ev, events.ModelCallCompleted):
        return frame(
            "model_call_completed",
            ModelCallCompletedData(
                message=_entries_to_dict(ev.entries),
                usage=usage_dict(
                    ev.usage,
                    last_input_tokens=ev.usage.input_tokens or None,
                    context_window=ev.context_window,
                ),
            ),
        )
    if isinstance(ev, events.InputInjected):
        return frame(
            "input_injected",
            InputInjectedData(
                content=_text_parts(ev.content),
                turn=ev.turn,
                origin=ev.origin,
                token=ev.token,
            ),
        )
    if isinstance(ev, events.InputRejected):
        return frame(
            "input_rejected",
            InputRejectedData(
                token=ev.token, origin=ev.origin, reason=ev.reason, turn=ev.turn
            ),
        )
    if isinstance(ev, events.ToolCallStarted):
        return tool_call_frame(ev)
    if isinstance(ev, events.ToolCallProgress):
        return frame(
            "tool_call_progress",
            ToolCallProgressData(
                id=ev.call.id,
                message=ev.message,
                progress=ev.progress,
                total=ev.total,
            ),
        )
    if isinstance(ev, events.ToolCallCompleted):
        # A todo-plugin result is a structured list[Todo]; surface it as a
        # dedicated `todo` event the UI renders as a checklist, rather than a
        # raw tool result. Detected by type, so it works under any tool name.
        result = ev.result
        if (
            not ev.is_error
            and isinstance(result, list)
            and result
            and all(isinstance(t, TodoItem) for t in result)
        ):
            return frame(
                "todo",
                TodoData(
                    call_id=ev.call.id, name=ev.call.name, todos=_todo_payload(result)
                ),
            )
        payload = ToolCallCompletedData(
            id=ev.call.id, name=ev.call.name, output=ev.output, is_error=ev.is_error
        )
        if ev.is_error:
            payload["arguments"] = ev.call.arguments
        elif leg := leg_started(result):
            payload["task"] = leg["spawn"]
        # Image parts ride as byte-free stubs; the client fetches the pixels
        # from the tool-images route (0-based over the result's image parts).
        parts = None if ev.is_error else coerce_parts(result)
        if parts:
            images: list[JsonObject] = [
                {"index": i, "mime_type": p.mime_type}
                for i, p in enumerate(p for p in parts if isinstance(p, ImagePart))
            ]
            if images:
                payload["images"] = images
        return frame("tool_call_completed", payload)
    if isinstance(ev, events.ToolCallFailed):
        message, hint = _error_text(ev.error)
        failed = ToolCallFailedData(
            id=ev.call.id,
            name=ev.call.name,
            type=type(ev.error).__name__,
            message=message,
        )
        if hint:
            failed["hint"] = hint
        return frame("tool_call_failed", failed)
    if isinstance(ev, events.TurnStarted):
        return frame("turn_started", TurnStartedData(turn=ev.turn, agent=ev.agent.name))
    if isinstance(ev, events.ModelCallRetrying):
        return frame(
            "model_call_retrying",
            ModelCallRetryingData(
                attempt=ev.attempt,
                max_attempts=ev.max_attempts,
                delay=ev.delay,
                message=str(ev.error) or type(ev.error).__name__,
            ),
        )
    if isinstance(ev, events.ContextCompacting):
        return frame("context_compacting", ContextCompactingData(active=ev.active))
    if isinstance(ev, events.ContextCompacted):
        # Forwarded whole, so a field added to CompactionNotice reaches the UI
        # without plumbing — the protocol test keeps ContextCompactedData in step.
        return frame("context_compacted", cast(ContextCompactedData, asdict(ev.notice)))
    if isinstance(ev, events.RunFailed):
        return frame("run_failed", _run_failed_data(ev.error))
    if isinstance(ev, events.RunCompleted):
        # default=str: last-resort stringification for exotic values nested
        # inside a dict/list output — never lose the terminal event over one
        # unserialisable field.
        done = RunCompletedData(
            output=_coerce(ev.result.output),
            usage=usage_dict(
                ev.result.usage, last_input_tokens=ev.result.last_input_tokens
            ),
        )
        if ev.result.direct:
            done["direct"] = True
        elif ev.result.finish_reason == "length":
            done["cut"] = True
        return frame("run_completed", done, default=str)
    return None


def _error_text(exc: BaseException) -> tuple[str, str | None]:
    """An exception's message and hint, a LoviaError's hint apart from it.

    Message-less exceptions (a bare ConnectError from a dropped connection)
    stringify to "" — fall back to the class name, same as the runner's own
    "Tool error: ..." string.
    """
    if isinstance(exc, LoviaError):
        return Exception.__str__(exc) or type(exc).__name__, exc.hint
    return str(exc) or type(exc).__name__, None


def _run_failed_data(exc: BaseException) -> RunFailedData:
    message, hint = _error_text(exc)
    data = RunFailedData(
        type=type(exc).__name__, message=message, code=run_error_code(exc)
    )
    if isinstance(exc, ProviderError):
        if exc.status_code is not None:
            data["status_code"] = exc.status_code
        if exc.retryable is not None:
            data["retryable"] = exc.retryable
    if hint:
        data["hint"] = hint
    return data


async def encode_stream(
    source: AsyncIterator[events.Event],
) -> AsyncIterator[dict[str, str]]:
    """Adapt a lovia event stream into an SSE-ready dict iterator."""
    async for ev in source:
        payload = event_to_sse(ev)
        if payload is not None:
            yield payload
