"""Server-owned run supervision: runs that outlive the HTTP connection.

A chat run — streamed or blocking — becomes a long-lived ``asyncio.Task``
owned by the process, not the request. SSE endpoints subscribe to the run's
:class:`EventHub` and may **detach** (disconnect) and **re-attach** without
affecting the run.
There is at most one run per session; the supervisor consolidates the
per-session cancel token + mailbox that the request handler used to own.

Single-worker by design (like the rest of the web layer's per-process state):
the hub + task live in one process. The hub is intentionally a small, swappable
class — a Redis-backed implementation could replace it without touching the
loop or the endpoints.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import time
import uuid
import weakref
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, cast

from .. import events
from ..approvals import Approval, ApprovalChannel, Verdict, _Suspension
from ..checkpointer import CheckpointOptions
from ..exceptions import RunSuspended
from ..log_config import CURRENT_AGENT
from ..messages import Message, ToolCall, Usage
from ..reliability import CancelToken, RunBudget
from ..parts import coerce_parts
from ..runner import Runner
from ..runtime.checkpoint import CheckpointWriter
from ..runtime.loop import pending_tool_calls
from ..runtime.resume import normalize_replayed_entries
from ..runtime.tool_calls import INTERRUPTED
from ..session import NOTICE_META_KEY, STATE_META_KEY, TIMING_META_KEY
from ..steering import Injected, InjectedContent, Mailbox
from ..transcript import (
    AssistantTextEntry,
    InputEntry,
    ReasoningEntry,
    ToolResultEntry,
    TranscriptEntry,
    as_new_input,
    entry_to_dict,
    input_to_entries,
)
from ..workspace import workspace_of
from ..workspace.types import CommandResult, ProcessOutput, ProcessStart
from .attachments import attachments_for_run
from .api.agents import model_name
from .api.serialization import (
    Run,
    Runs,
    drop_system_entries,
    segment_timing,
    segments_runs,
    user_turn_places,
    user_turn_refs,
    view_messages,
)
from .components import UI_DATA_SINK
from .errors import WebError, run_error_code
from .schemas import MessageOut
from .sse import (
    ApprovalAsked,
    ApprovalResolved,
    EntryAtData,
    FinishedStatus,
    LiveStatus,
    RunFinishedData,
    RunStartedData,
    RunStatusData,
    SessionAppendedData,
    SessionData,
    LegFrame,
    run_error_data,
    LegTiming,
    ElicitationAsked,
    ElicitationResolved,
    MCPUnavailable,
    SnapshotData,
    Suspended,
    TurnEntriesData,
    UserTurnRefs,
    approval_data,
    event_to_sse,
    frame,
    tool_call_frame,
    usage_dict,
)
from ..types import JsonObject
from ..workspace.remote import RemoteWorkspace
from ..workspace.workspace import LocalWorkspace, WorkspaceSessionBinding
from .run_deps import RUN_CLIENT, RUN_IN_TASK, RUN_PROJECT, RUN_SERVER
from .store import ApprovalOutcome, ApprovalRow, RunRow, grant_context
from .subagents import as_fork, is_fork_run
from .waiting import (
    CHATS_OWN,
    find_interrupted,
    find_waiting,
    model_of_run,
    queued_messages,
)
from .workspaces import ChatBinding

if TYPE_CHECKING:
    from ..agent import Agent
    from ..checkpointer import RunSnapshot
    from .api.deps import RouterDeps

log = logging.getLogger(__name__)

# What a stop says when its caller names no one else (the HTTP stop).
USER_STOP = "user requested stop"

# Why a call waiting for approval did not run: send now (Mailbox.interrupt)
# had the run read its waiting messages first. The model reads it after
# "Tool <name> was not approved: ".
NOT_APPROVED_FOR_MESSAGE = "a new message arrived before anyone answered"

# Who settled a waiting approval when no person did.
_SettledBy = Literal["policy", "stop", "message"]

# How long the agent's approval_handler may take to review a request before
# its card goes out anyway (seconds): long enough for a model call.
REVIEW_TIMEOUT = 10.0


def _by_mode(verdict: Verdict) -> Approval:
    """The answer a permission mode gives a request it no longer asks about."""
    if verdict.action == "allow":
        return Approval(True)
    return Approval(False, verdict.reason or "denied by the permission mode")


@dataclass(frozen=True)
class Kept:
    """What a run suspended in this process resumes with (see
    ``RunSupervisor.kept``): the agent it was handed, its mailbox and the
    source that started it."""

    agent: Agent[Any]
    mailbox: Mailbox
    source: str
    is_task: bool


def _described(arguments: str | None) -> str:
    """The ``description`` a tool call gave (shell's: what the command does)."""
    try:
        args = json.loads(arguments or "{}")
    except ValueError:
        return ""
    title = args.get("description") if isinstance(args, dict) else None
    # A title, not a page: the record keeps it on its first line.
    return " ".join(title.split())[:200] if isinstance(title, str) else ""


def _told_of_commands(result: object) -> tuple[str, float] | None:
    """What a tool result says of the session's background commands: the one
    it put there (``""``: none) and how long that had run. None when it says
    nothing of them."""
    if isinstance(result, ProcessStart):
        return result.process_id, 0.0
    if isinstance(result, ProcessOutput):
        return "", 0.0
    if isinstance(result, CommandResult) and result.process_id:
        # Moved there at its timeout, which is how long it had run.
        return result.process_id, result.timeout or 0.0
    return None


def _queued_entry(item: Injected) -> JsonObject:
    """A message a suspended run has not read yet, as its record keeps it:
    an input entry, plus the token its sender knows it by."""
    entry = entry_to_dict(
        InputEntry(role="user", content=item.content, origin=item.origin)
    )
    return {**entry, "token": item.token}


def agent_grant_context(name: str, agent: "Agent[Any]") -> str:
    """The :func:`~lovia.web.store.grant_context` of an agent as served: its
    name and where its workspace is — a local root, or a remote host and the
    root on it (neither without one of those two)."""
    ws = workspace_of(agent)
    if isinstance(ws, WorkspaceSessionBinding):
        ws = ws.workspace
    if isinstance(ws, RemoteWorkspace):
        return grant_context(name, ws.root, host=ws.host.name)
    root = ws.root if isinstance(ws, LocalWorkspace) else None
    return grant_context(name, root)


# What started the run this task serves: "user" | "schedule:<id>" |
# "subagent:<session>" (a child task run; "subagent:<session>:fork" a
# fork's) | "subagent-report:<task>" (the
# clientless run that delivers a report) | "subagent-message:<task>" (one
# that delivers a running task's message) | "spawn:<session>" (a chat that
# session's agent started). Set at the top of every supervised
# task, so every log line emitted inside that task's context — core RunLoop
# lines included, since ``create_task`` copies the context — can be
# attributed to its run.
RUN_SOURCE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "lovia_web_run_source", default=None
)


class _RunSourceFilter(logging.Filter):
    """Stamps ``record.run_source`` (``"[<source>/<agent>] "`` or ``""``).

    *source* is what started the supervised run (``RUN_SOURCE``); *agent* is
    who is running right now (:data:`lovia.log_config.CURRENT_AGENT`, kept
    current by the core loop). Either may be absent.

    Attach to a *handler* (filters on loggers don't apply to child loggers)
    and include ``%(run_source)s`` in its format — see ``lovia web``'s
    logging setup for the wiring.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        tag = "/".join(p for p in (RUN_SOURCE.get(), CURRENT_AGENT.get()) if p)
        # A control char in a free-form agent name would split the one-line
        # prefix and fabricate log lines.
        if tag and not tag.isprintable():
            tag = " ".join(tag.split())
        record.run_source = f"[{tag}] " if tag else ""
        return True


def run_source_log_filter() -> logging.Filter:
    """A handler filter exposing the current run's source as ``%(run_source)s``."""
    return _RunSourceFilter()


# --------------------------------------------------------------------------- #
# EventHub — synchronous fan-out + monotonic seq
# --------------------------------------------------------------------------- #


class _Overflow(Exception):
    """A subscriber fell too far behind and was dropped; it must re-attach."""


_CLOSED = object()  # run terminal → close the SSE normally
_DROPPED = object()  # subscriber overflowed → close the SSE so the client re-attaches


class _Subscription:
    __slots__ = ("_hub", "_q")

    def __init__(self, hub: EventHub, maxsize: int) -> None:
        self._hub = hub
        self._q: asyncio.Queue[Any] = asyncio.Queue(maxsize=maxsize)

    def __aiter__(self) -> _Subscription:
        return self

    async def __anext__(self) -> tuple[int, Any]:
        item = await self._q.get()
        if item is _CLOSED:
            raise StopAsyncIteration
        if item is _DROPPED:
            raise _Overflow()
        return cast("tuple[int, Any]", item)

    def close(self) -> None:
        self._hub._unsubscribe(self)


class EventHub:
    """Fan-out of events to per-subscriber queues, with a monotonic ``seq``.

    ``publish`` is synchronous (no ``await``), so it cannot interleave with a
    snapshot capture — the basis of the attach no-gap/no-overlap guarantee.

    The payload is opaque: each ``RunController`` runs one hub of
    :class:`~lovia.events.Event`, and ``RouterDeps.bus`` runs one process-wide
    hub of pre-encoded SSE dicts (the ``/api/events`` lifecycle stream).
    """

    def __init__(self, *, queue_maxsize: int = 512) -> None:
        self._subs: set[_Subscription] = set()
        self._seq = 0
        self._maxsize = queue_maxsize
        self._closed = False

    @property
    def seq(self) -> int:
        return self._seq

    def publish(self, ev: Any) -> int:
        self._seq += 1
        for sub in list(self._subs):
            try:
                sub._q.put_nowait((self._seq, ev))
            except asyncio.QueueFull:
                self._drop(sub)
        return self._seq

    def subscribe(self) -> _Subscription:
        sub = _Subscription(self, self._maxsize)
        if self._closed:
            sub._q.put_nowait(_CLOSED)
        else:
            self._subs.add(sub)
        return sub

    def close(self) -> None:
        self._closed = True
        for sub in list(self._subs):
            # Deliver any still-queued events, then the close sentinel — do NOT
            # drain, or a fast terminal publish + close loses the tail (e.g. the
            # final `run_completed`/`run_failed`). Only a full queue (overflow) is drained.
            try:
                sub._q.put_nowait(_CLOSED)
            except asyncio.QueueFull:
                self._drain(sub)
                sub._q.put_nowait(_CLOSED)
        self._subs.clear()

    def _drop(self, sub: _Subscription) -> None:
        self._subs.discard(sub)
        self._drain(sub)
        sub._q.put_nowait(_DROPPED)

    def _unsubscribe(self, sub: _Subscription) -> None:
        self._subs.discard(sub)

    @staticmethod
    def _drain(sub: _Subscription) -> None:
        while True:
            try:
                sub._q.get_nowait()
            except asyncio.QueueEmpty:
                break


# --------------------------------------------------------------------------- #
# RunController — one supervised run per session
# --------------------------------------------------------------------------- #


@dataclass
class _Attachment:
    """What a re-attaching subscriber receives: an authoritative snapshot of the
    completed turns, the current turn's events to replay, and the live tail."""

    snapshot: list[MessageOut]
    buffered: list[events.Event | LegFrame]
    subscription: _Subscription
    status: LiveStatus
    # When each running call began (``time.monotonic()``), so the replayed
    # card can say how long it has run.
    started: dict[str, float] = field(default_factory=dict)


class RunController:
    """Owns a run's supervised task, cancel token, mailbox, event hub, and the
    snapshot mirror used to serve late subscribers.

    The snapshot state (``history_runs``/``completed_mirror``/
    ``in_flight_buffer``/``pending_approval``) is mutated **only** inside the
    task, synchronously, immediately before each ``hub.publish`` — so
    :meth:`attach` can read a consistent snapshot against the hub's ``seq``.
    """

    def __init__(
        self,
        *,
        deps: RouterDeps,
        supervisor: RunSupervisor,
        session_id: str,
        agent: Agent[Any],
        agent_name: str,
        first_input: str | list[Message],
        first_checkpoint: CheckpointOptions | None,
        seed_entries: list[TranscriptEntry],
        is_new: bool,
        title_message: str | None,
        source: str,
        mailbox: Mailbox | None = None,
        client: JsonObject | None = None,
        run_deps: Any = None,
        await_approvals: bool = True,
        chat_created_at: float | None = None,
    ) -> None:
        self.deps = deps
        self.supervisor = supervisor
        self.session_id = session_id
        self.agent = agent
        # The agent as the run was handed it, before the chat's workspace was
        # bound in: what ``RunSupervisor.retune`` rebuilds for another mode.
        self.source_agent = agent
        # The registry key the agent is served under, resolved by the caller
        # *before* the workspace binding copied the agent (``name_of`` looks
        # up by identity, and a copy would fall back to ``agent.name``).
        self.agent_name = agent_name
        self.source = source
        # False for a turn whose caller can't answer an approval (a blocking
        # /api/chat): the run doesn't park, Runner.run's order decides.
        self.await_approvals = await_approvals
        # Set by a resume a person's message asked for: the resumed leg gets
        # its turn and budget limits afresh (see _counted_from).
        self.fresh_allowance = False
        # The page's client context and what run_deps= built from it: the
        # run's RunContext.deps, shared by every auto-chained leg. The client
        # is persisted beside each leg's checkpoint pointer for a resume.
        self.client = client
        self.run_deps = run_deps
        self.cancel = CancelToken()
        # Caller-supplied for runs steered from outside the HTTP surface
        # (a parent's send_to_subagent pushes into the same channel the
        # /inject endpoint uses); otherwise this run's own.
        self.mailbox = mailbox if mailbox is not None else Mailbox()
        self.hub = EventHub()
        # The current leg's checkpoint id: a fresh one per auto-chained leg,
        # None without a checkpointer.
        self.run_id = (
            first_checkpoint.resolved_run_id if first_checkpoint is not None else None
        )
        # The whole run's id, from its first leg to its end and across a
        # resume: its durable record, lifecycle events and GET /api/runs.
        # start()/start_resume() settle it before anyone can see the run.
        self.record_id = self.run_id or uuid.uuid4().hex
        self.status: LiveStatus = "running"
        self.turns = 0
        self.succeeded = False
        self.final_output: Any = None
        self.final_direct = False
        # Terminal outcome, set exactly once in the task's finally — lets a
        # programmatic owner (e.g. the subagent runner) await ``task`` and
        # read what happened without re-querying the run-record store.
        self.final_status: str | None = None
        self.final_error: str | None = None
        # The exception behind ``final_error``, when one ended the run.
        self.final_exception: Exception | None = None
        self.started_at = time.time()
        # Where a snapshot's untimed (pre-timing) history starts from.
        self.chat_created_at = chat_created_at or self.started_at
        # The directory and permission mode this run works under (a None
        # mode: the agent's own policy) — moved by a switch it can take
        # (``RunSupervisor.retune``). The chats it creates — a subagent task,
        # a spawned chat — work the same way.
        self.binding = ChatBinding(None, None)
        # The model the run is on, by id (``RouterDeps.run_model``: the
        # default's own id for a chat that picked none), read when it
        # started: a fork it spawns stays there though the default changes.
        self.chat_model: str | None = None
        # Whose remembered approvals answer this run's, and under which agent
        # key (``RouterDeps.grant_owner``): a task's are its chat's.
        self.grant_owner: tuple[str, str | None] = (session_id, None)
        # Cumulative usage across auto-chained legs, for the durable run record.
        self.usage = Usage()
        # Final model call's prompt size (context fill), from the last leg that
        # reported one — rides in the run record next to the cumulative usage.
        self.last_input_tokens: int | None = None
        # The window the last model call was budgeted against, for the ring.
        self.context_window: int | None = None
        # snapshot mirror (task-private until read synchronously by attach)
        # The session history, by run: a snapshot names its user turns and
        # times its messages from it.
        self.history_runs: Runs = []
        self.completed_mirror: list[TranscriptEntry] = []
        # The leg's compactions, as its finished segment would stow them: a
        # stop saves them with what the mirror shows.
        self._compactions: list[events.CompactionNotice] = []
        # The leg the mirror shows — trails ``run_id`` across an auto-chain hop
        # until the next leg resets the mirror; None before the first leg.
        self._mirror_run_id: str | None = None
        # Whether the run's input has passed the agent's input guardrails:
        # the runner asks them before its first turn, so a fresh run's has
        # once a turn starts, and a resumed one's did before it was saved.
        # Until then the input is shown, but must not reach the Session.
        self._admitted = False
        self.current_turn_entries: list[TranscriptEntry] = []
        self.in_flight_buffer: list[events.Event | LegFrame] = []
        # Calls whose progress may be in the buffer: the rest skip its scan.
        self._reporting: set[str] = set()
        # When each call in the buffer began (``time.monotonic()``), until
        # its result: a re-attach tells the card how long it has run.
        self._call_started: dict[str, float] = {}
        self.pending_approval: ApprovalAsked | None = None
        # Who settled the request the run waits on, when not a person: a mode
        # switch, a stop, or send now. Set only by the sweep that actually
        # settled it, so a person's claimed answer stays theirs.
        self._settled_by: tuple[events.ApprovalRequired, _SettledBy] | None = None
        # A resume's answers to the cards its run was suspended on, by call
        # id: the resumed run asks again (core judges a dangling call afresh)
        # and is answered from here, once.
        self._answers: dict[str, Approval] = {}
        # The card the run suspended on, once nobody answered it in time: the
        # record keeps it, so the chat can offer it with no run attached.
        self._suspended: ApprovalAsked | None = None
        # A subagent task's run (its chat has a parent): a shutdown stops it
        # rather than suspending it, since the run awaiting it ends too.
        self.is_task = False
        # first-run spec
        self._first_input = first_input
        self._first_ckpt = first_checkpoint
        self._seed_entries = seed_entries
        self._is_new = is_new
        self._title_message = title_message
        self._user_cancelled = False
        # Set when the session itself is being deleted: skip the partial-persist
        # in the finally, or the wind-down would re-create transcript rows for a
        # chat that no longer exists.
        self._discard_partial = False
        # The write of what a stop froze (see freeze); None until then.
        self._frozen: asyncio.Future[None] | None = None
        self.task: asyncio.Task[None] | None = None

    # -- lifecycle ------------------------------------------------------- #

    def _ensure_begun(self) -> None:
        """Create the supervised task on the first subscribe, so the very first
        events (RunStarted/early deltas) can never be published before a
        subscriber exists."""
        if self.task is None:
            self.task = asyncio.create_task(self._run())

    def subscribe_live(self) -> _Subscription:
        """Subscribe to a fresh run (START) and begin it. No snapshot — a first
        turn has no history-so-far, and the client already drew the user's own
        message."""
        sub = self.hub.subscribe()
        self._ensure_begun()
        return sub

    def subscribe_resume(self, runs: Runs) -> _Attachment:
        """Subscribe to a resumed run, opening with ``runs`` as its snapshot.

        A resume differs from a START in having a past: the interrupted turn is
        already on screen, and the run is about to re-announce the tool calls it
        drains (``_drain_pending_calls``). Sending the snapshot lets the client
        treat this exactly like a re-attach — continue the run's own bubble, and
        recognise the replayed calls instead of drawing them twice.

        ``runs`` comes from the caller (session history + the checkpoint's
        own), NOT from ``history_runs``/``completed_mirror``: those are
        task-private by design and still empty here, since the task has not
        begun. Subscribe first, then begin, so no early event is missed.
        """
        sub = self.hub.subscribe()
        attachment = _Attachment(
            snapshot=view_messages(
                runs, created_at=self.chat_created_at, updated_at=time.time()
            ),
            buffered=[],  # nothing has been published yet — the tail IS the run
            subscription=sub,
            status=self.status,
        )
        self._ensure_begun()
        return attachment

    def attach(self, *, with_snapshot: bool) -> _Attachment:
        """Re-attach to a live run: authoritative snapshot + current-turn replay
        + live tail, captured atomically against the hub seq."""
        sub = self.hub.subscribe()
        buffered = list(self.in_flight_buffer)
        if with_snapshot:
            # This run's turns get their refs when it finishes (the refs
            # frame), not before.
            runs = [*self.history_runs, Run(None, self.completed_mirror)]
            snapshot = view_messages(
                runs, created_at=self.chat_created_at, updated_at=time.time()
            )
        else:
            snapshot = []
        # Belt-and-suspenders: a parked approval is in the buffer, but re-add it
        # if it somehow isn't, so a late client can always decide.
        if self.pending_approval is not None and self.pending_approval not in buffered:
            buffered = [*buffered, self.pending_approval]
        return _Attachment(
            snapshot=snapshot,
            buffered=buffered,
            subscription=sub,
            status=self.status,
            started=dict(self._call_started),
        )

    def inject(
        self,
        content: InjectedContent,
        *,
        origin: str = "user",
        token: str | None = None,
    ) -> str:
        return self.mailbox.push(content, origin=origin, token=token)

    def uninject(self, token: str) -> bool:
        return self.mailbox.remove(token)

    def send_now(self, token: str) -> bool:
        """Have the run read its waiting messages now, ``token`` one of
        them (``Mailbox.interrupt``): its running tool calls are cut. A card
        nobody has answered yet goes as a stop's does; one being answered is
        that person's, and its call does not run either."""
        if not self.mailbox.interrupt(token):
            return False
        self._deny_pending("message", reason=NOT_APPROVED_FOR_MESSAGE)
        return True

    def _deny_pending(self, by: _SettledBy, **kw: str) -> None:
        """Deny the card nobody has claimed, and mark ``by`` as who settled it.
        Marked only when this denied it: a second sweep (a repeat click, a
        stop after send now) denies nothing and must not re-mark the first.
        (The waiter reads the mark on a later loop turn: deny_pending
        resolves, never runs.)"""
        asked = self.pending_approval
        if self.deps.approvals.deny_pending(self.session_id, **kw) and asked:
            self._settled_by = (asked.request, by)

    def cancel_run(self, *, user: bool, reason: str | None = None) -> None:
        self._user_cancelled = self._user_cancelled or user
        if user and not self._discard_partial:
            self.freeze()
        # The reason is what the run's logs say stopped it (the loop's
        # ``run.interrupted`` line); the record keeps the stable "cancelled".
        self.cancel.cancel(reason or (USER_STOP if user else "server shutdown"))
        # Unblock a run parked on a pending approval (deny) so it can wind down.
        self._deny_pending("stop")
        # Same for a run parked on an ask_human question (cancel).
        if self.deps.questions is not None:
            self.deps.questions.cancel_session(self.session_id)

    async def recheck_pending(self) -> None:
        """Judge the request the run waits on again, by the permissions as
        they are now (a mode switch). One the new mode decides is settled
        here — allowed, it runs; denied, the model is told why — the way a
        person's answer is: claimed first, so a click on its card and this
        never both decide. One the mode still asks about keeps its card."""
        asked = self.pending_approval
        if asked is None:
            return
        verdict = await asked.request.recheck()
        call_id = asked.request.call.id
        if (
            verdict.action == "ask"
            or self.pending_approval is not asked
            or not self.deps.approvals.claim(self.session_id, call_id)
        ):
            return
        self._settled_by = (asked.request, "policy")
        await self.deps.approvals.resolve(self.session_id, call_id, _by_mode(verdict))

    def _set_status(self, status: LiveStatus) -> None:
        """Change the live status and say so on ``/api/events``: a chat's page
        shows its tasks' pending approvals (``RunInfo.pending_approval``) and
        must learn when one starts or stops waiting."""
        self.status = status
        self.deps.emit(
            "run_status",
            RunStatusData(
                session_id=self.session_id, run_id=self.record_id, status=status
            ),
        )

    def grant_context(self) -> str:
        """Where this run's approvals are given: the agent and its workspace
        root. The agent is named by its registry key — a task's by its
        chat's, whose approvals it shares."""
        owner, owner_agent = self.grant_owner
        if owner == self.session_id or owner_agent is None:
            owner_agent = self.agent_name  # its own approvals
        return agent_grant_context(owner_agent, self.agent)

    async def _answer_approval(
        self, ev: events.ApprovalRequired, approvals: ApprovalChannel
    ) -> None:
        """Settle ``ev`` here, or put it to a person on a card and wait.

        In order: a resume's answer to the card it was suspended on; then,
        once the lookups below are done, a stop or send now; remembered
        approvals; the agent's ``approval_handler`` as a reviewer, whose yes
        approves this one call; else the card. The chat's permission mode
        may switch (``RunSupervisor.retune``) during any await here, before
        there is a card for ``recheck_pending`` to judge again: then what was
        looked up or advised under the old mode is dropped, and the request
        is judged again until the mode holds still.
        """
        answer = self._answers.pop(ev.call.id, None)
        if answer is not None:
            # The card this run was suspended on, answered while it waited:
            # asked again by the resume (core judges a dangling call afresh),
            # settled here, before any reviewer.
            if answer.approved:
                ev.approve()
            else:
                ev.reject(answer.reason)
            await self._settled(
                ev, ApprovalResolved(ev.call.id, answer.approved, "user", answer.reason)
            )
            return
        binding = self.binding
        granted = await self._granted(ev)
        reviewed = False
        if (
            not granted
            and self.agent.approval_handler is not None
            and self.binding is binding
            and not self.cancel.is_cancelled
            and not self.mailbox._interrupting()
        ):
            reviewed = await self._reviewed(ev)
        verdict = None
        while True:
            if not approvals.is_pending(ev.call.id):
                return  # settled meanwhile, out of band: nothing to say
            if self.cancel.is_cancelled:
                # A stop landed during the lookups, before the approval was
                # registered for ``deny_pending`` to find: answer it here or
                # the run parks forever. First: a stopped call is neither
                # remembered nor left for a newer message — nor judged again.
                ev.reject("the run was cancelled")
                return
            if self.mailbox._interrupting():
                # Send now came before the card or during the lookups: the
                # call will not run, granted or not, so nobody is asked.
                ev.reject(NOT_APPROVED_FOR_MESSAGE)
                await self._settled(
                    ev,
                    ApprovalResolved(
                        ev.call.id,
                        False,
                        "cancel",
                        NOT_APPROVED_FOR_MESSAGE,
                        superseded=True,
                    ),
                )
                return
            if self.binding is binding:
                break
            binding, granted, reviewed = self.binding, False, False
            verdict = await ev.recheck()
        if verdict is not None:
            if verdict.action != "ask":
                decided = _by_mode(verdict)
                approvals.resolve(ev.call.id, decided)
                await self._settled(
                    ev,
                    ApprovalResolved(
                        ev.call.id, decided.approved, "policy", decided.reason
                    ),
                )
                return
            # Asked as the new mode asks: its reason, its scopes to remember.
            ev = replace(ev, reason=verdict.reason, scopes=verdict.scopes)
        if granted:
            # Remembered: answer it here and publish a note in the card's
            # place. Never for a deny — a verdict with a scope is an ask by
            # construction.
            ev.approve()
            await self._settled(ev, ApprovalAsked(ev, granted=True))
            return
        if reviewed:
            # This call only: nothing is remembered, and no card went out.
            ev.approve()
            await self._settled(ev, ApprovalResolved(ev.call.id, True, "reviewer"))
            return
        # The awaiter is THIS task, not the HTTP request, so a detach can't
        # release it. The card goes out with its deadline and is settled by a
        # frame naming who decided — or, left unanswered, said to wait while
        # the run suspends.
        after = self.deps.suspend_after
        asked = ApprovalAsked(
            ev, expires_at=None if after is None else time.time() + after
        )
        self._publish_frame(asked)
        self.pending_approval = asked
        self._set_status("blocked_on_approval")
        try:
            resolved = await self._await_approval(ev)
        finally:
            self.pending_approval = None
            self._set_status("running")
        if resolved is None:
            self._suspended = asked
            self._publish_frame(Suspended(ev.call.id))
        else:
            await self._settled(ev, resolved)

    async def _reviewed(self, ev: events.ApprovalRequired) -> bool:
        """Whether the agent's ``approval_handler``, asked first
        (``ev.review()``), approves ``ev``. Waits at most
        :data:`REVIEW_TIMEOUT`, and a stop or send now ends the wait at
        once. A late answer is dropped: the review settles nothing itself.
        A sync handler runs inline, as core runs it, so the limit holds only
        for an async one."""
        loop = asyncio.get_running_loop()
        review = asyncio.ensure_future(ev.review())
        woken: asyncio.Future[None] = loop.create_future()

        def wake() -> None:
            if not woken.done():
                woken.set_result(None)

        def on_signal() -> None:  # any thread; may come after the wait
            with contextlib.suppress(RuntimeError):  # the loop has closed
                loop.call_soon_threadsafe(wake)

        unregister = self.cancel._on_cancel(on_signal)
        unwake = self.mailbox._on_interrupt(on_signal)
        try:
            done, _ = await asyncio.wait(
                (review, woken),
                timeout=REVIEW_TIMEOUT,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            unregister()
            unwake()
            review.cancel()
            woken.cancel()
        if review not in done or review.cancelled() or review.exception():
            return False
        return review.result() == "allow"

    async def _granted(self, ev: events.ApprovalRequired) -> bool:
        """Whether remembered approvals cover every one of ``ev.scopes``."""
        if not ev.scopes:
            return False
        try:
            return await self.deps.store.has_grants(
                self.grant_owner[0], ev.scopes, self.grant_context()
            )
        except Exception as exc:  # noqa: BLE001 — a lookup failure asks, never allows
            log.warning("grant lookup failed for %s: %s", self.session_id, exc)
            return False

    async def _await_approval(
        self, ev: events.ApprovalRequired
    ) -> ApprovalResolved | None:
        """Await the HTTP decision for ``ev``; returns how it was settled, for
        the clients' cards, or None when nobody answered within
        ``suspend_after`` and the run suspends on it.

        Without the deadline a clientless (scheduled) run parked on an approval
        holds its concurrency slot forever — ``RunBudget.max_seconds`` is only
        checked at turn boundaries, which a parked run never reaches.
        """
        # Visible before the wait, not only after a timeout: a clientless run
        # (schedule fire, subagent task) parked here is otherwise a silent
        # stall of up to ``suspend_after`` seconds.
        after = self.deps.suspend_after
        log.info(
            "run parked on approval: session=%s tool=%s (%s)",
            self.session_id,
            ev.call.name,
            "waits for a decision" if after is None else f"suspends after {after:.0f}s",
        )
        # ``await_decision`` registers the pending future in its first step,
        # before it yields — so awaiting the coroutine directly leaves no
        # window in which a concurrent ``cancel_run()`` → ``deny_pending()``
        # could run before registration and miss it (a task spawned via
        # ensure_future would open exactly that window). The deadline is a
        # timer that *suspends* the pending approval rather than cancelling
        # the awaiter: the run stops at the call to be resumed, not stopped.
        # (A tab's claim already in flight wins: the timer then finds nothing.)
        decision = self.deps.approvals.await_decision(self.session_id, ev)
        timer = (
            None
            if after is None
            else asyncio.get_running_loop().call_later(
                after, self.deps.approvals.suspend_pending, self.session_id
            )
        )
        try:
            approval = await decision
        finally:
            if timer is not None:
                timer.cancel()
        if isinstance(approval, _Suspension):
            log.info(
                "approval %s for session %s unanswered after %.0fs: run suspended",
                ev.call.id,
                self.session_id,
                after or 0,
            )
            return None
        # A sweep that found the approval still unclaimed decided it: a stop
        # or send now (deny_pending), or a mode switch (recheck_pending).
        # Anything else was a tab's answer.
        marked, self._settled_by = self._settled_by, None
        by = marked[1] if marked and marked[0] is ev else None
        return ApprovalResolved(
            ev.call.id,
            approval.approved,
            "user" if by is None else "policy" if by == "policy" else "cancel",
            approval.reason,
            superseded=by == "message",
        )

    async def _settled(
        self,
        ev: events.ApprovalRequired,
        frame: ApprovalResolved | ApprovalAsked,
    ) -> None:
        """Publish how ``ev`` was settled (``frame``: a decision, or remembered
        approvals' note), and keep it for the chat's history (best effort)."""
        self._publish_frame(frame)
        outcome: ApprovalOutcome = "auto"
        cause = None
        reason = ""
        if isinstance(frame, ApprovalResolved):
            cause = frame.cause
            if frame.approved:
                outcome = "approve"
            elif frame.superseded:
                outcome = "superseded"
            elif cause == "cancel":
                outcome = "cancel"
            else:
                outcome = "deny"
                # Only a person's reason is shown: a mode's is ours.
                reason = frame.reason if cause == "user" else ""
        row = ApprovalRow(
            call_id=ev.call.id,
            name=ev.call.name,
            arguments=ev.call.arguments,
            outcome=outcome,
            cause=cause,
            reason=reason,
            scopes=tuple(ev.scopes),
            decided_at=time.time(),
        )
        try:
            await self.deps.store.record_approval(self.session_id, row)
        except Exception as exc:  # noqa: BLE001 — a badge lost on reload, not the run
            log.warning("approval outcome not kept for %s: %s", self.session_id, exc)

    def freeze(self) -> None:
        """Fold what the user has seen of this leg into the durable Session.

        On a user stop (and a non-resumable failure) the chat that a reload or
        a follow-up message reads must be the one on screen — now, not once the
        run reaches its next safe point, which for a mid-flight tool is only
        after that tool returns. So the entries are captured synchronously,
        here; only the write is deferred, to ``_frozen``, which
        :meth:`RunSupervisor.settle` and the task's ``finally`` await.

        Keyed by the leg's checkpoint ``run_id``: ``Session.append`` ignores a
        stored one, and the task pulls no further event until this write lands,
        so a run finishing in the background anyway (a stop landing as its
        final answer ends) can neither store its version first nor add a
        second copy.
        Without a checkpointer the loop would mint its own id, so nothing is
        folded.

        On a stop, the reports and exit notices still queued are saved with
        it, below and on their own (the leg may be stored already, or have
        nothing to fold): their senders won't send them again, and a follow-up
        reads the chat only once this write lands (:meth:`RunSupervisor.settle`).
        A stop during a failure's write chains them onto it. A failed run's go
        again, through its input guardrails, once it is over; so do a stop's
        without a checkpointer, as the loop may still store the leg after.
        """
        from .waiting import KEPT_ORIGINS

        if self.deps.session is None:
            return
        notices: list[TranscriptEntry] = (
            [
                InputEntry(role="user", content=item.content, origin=item.origin)
                for item in self.mailbox.pending()
                if item.origin in KEPT_ORIGINS and self.mailbox.remove(item.token)
            ]
            if self._user_cancelled and self.deps.store.checkpointer is not None
            else []
        )
        if (prior := self._frozen) is not None:
            if notices:
                self._frozen = asyncio.ensure_future(self._after(prior, notices))
            return
        run_id, entries = self._seen()
        if (run_id is None or not entries) and not notices:
            return
        # The pointer names the current leg — past the mirror's on an
        # auto-chain hop, the leg the stop kept from starting.
        self._frozen = asyncio.ensure_future(
            self._write_frozen(
                run_id if entries else None,
                entries,
                list(self._compactions),
                notices,
                time.time(),
                self.run_id,
            )
        )

    def _seen(self) -> tuple[str | None, list[TranscriptEntry]]:
        """The current leg's ``run_id`` and its transcript as shown: the
        finished turns, the running turn so far, the model call still
        streaming, and an interrupted result for each unanswered call."""
        if not self._admitted:
            # Its input is all there is, and no guardrail has passed it yet.
            return self.run_id, []
        if self._mirror_run_id is None:
            # The task has not opened its first leg: the input is all there is.
            run_id, entries = self.run_id, list(self._seed_entries)
        else:
            run_id = self._mirror_run_id
            entries = [*self.completed_mirror, *self.current_turn_entries]
        # A model call's deltas become entries only with its ModelCallCompleted;
        # the ones after the turn's last such frame are a call still streaming.
        text: list[str] = []
        reasoning: list[str] = []
        for ev in self.in_flight_buffer:
            if isinstance(ev, events.ModelCallCompleted):
                text, reasoning = [], []
            elif isinstance(ev, events.TextDelta):
                text.append(ev.delta)
            elif isinstance(ev, events.ReasoningDelta):
                reasoning.append(ev.delta)
        if reasoning:
            # No provider: an unsigned fragment is shown, never replayed.
            entries.append(ReasoningEntry(content="".join(reasoning)))
        if text:
            entries.append(AssistantTextEntry(content="".join(text)))
        # Unanswered calls are the newest turn's (a turn's next model call waits
        # for all its results), so their results go at the end. Paired by
        # occurrence, as core does: a provider may reuse an id across turns.
        # The tool may still be running: say so rather than claim it never ran
        # (the result a resume gives such a call, too).
        entries += [
            ToolResultEntry(call_id=call.id, output=INTERRUPTED, is_error=True)
            for call in pending_tool_calls(entries)
        ]
        # The mirror holds ModelCallCompleted's copies, which keep the model's raw
        # arguments even for a call core rejected and rewrote. Session history
        # is replayed as is, so make every (now answered) call wire-safe here.
        return run_id, normalize_replayed_entries(entries)

    async def _write_frozen(
        self,
        run_id: str | None,
        entries: list[TranscriptEntry],
        compactions: list[events.CompactionNotice],
        notices: list[TranscriptEntry],
        stopped_at: float,
        pointer: str | None,
    ) -> None:
        if run_id is not None:
            await self._write_seen(run_id, entries, compactions, stopped_at, pointer)
        if notices:
            assert self.deps.session is not None  # freeze() checked
            try:
                await self.deps.session.append(self.session_id, notices)
            except Exception as exc:  # noqa: BLE001 — logged, like the leg's
                log.warning(
                    "could not keep session %s's unread notices: %s",
                    self.session_id,
                    exc,
                )
            else:
                self.deps.emit(
                    "session_appended", SessionAppendedData(session_id=self.session_id)
                )

    async def _after(
        self, prior: asyncio.Future[None], notices: list[TranscriptEntry]
    ) -> None:
        # Shielded: a caller giving up on this write must not cancel that one.
        await asyncio.shield(prior)
        await self._write_frozen(None, [], [], notices, time.time(), None)

    async def _write_seen(
        self,
        run_id: str,
        entries: list[TranscriptEntry],
        compactions: list[events.CompactionNotice],
        stopped_at: float,
        pointer: str | None,
    ) -> None:
        # Timed like a segment the loop writes, when the checkpoint knew the
        # leg's start. Best effort, like the run record: a failed write must
        # not break the stop, nor the task's finally that awaits it.
        # Once saved, the run's reconnect pointer goes too — for every way a
        # run is stopped, not only the HTTP cancel's eager clear — or a reload
        # would splice its checkpoint (still there until the run winds down)
        # in after the same turns, and offer to resume a stopped run.
        store, session = self.deps.store, self.deps.session
        assert session is not None  # freeze() checked
        try:
            snapshot = (
                await store.checkpointer.load(run_id)
                if store.checkpointer is not None
                else None
            )
            meta: JsonObject = {}
            if snapshot is not None and snapshot.started_at is not None:
                meta[TIMING_META_KEY] = {
                    "started_at": snapshot.started_at,
                    "finished_at": stopped_at,
                }
            if snapshot is not None and snapshot.context_state:
                # The context policy's carried state (calibration + sticky
                # decisions), as a finished run's segment has it: the next run
                # in this chat seeds from the latest segment, and without it
                # would estimate uncalibrated and re-derive every decision.
                meta[STATE_META_KEY] = snapshot.context_state
            # Its compaction cards, each where it happened, as a finished
            # run's segment has them: what the checkpoint has (earlier legs'
            # too), then the ones this leg made since it was written.
            saved = list(snapshot.context_notices) if snapshot is not None else []
            saved += [d for n in compactions if (d := asdict(n)) not in saved]
            if saved:
                meta[NOTICE_META_KEY] = saved
            await session.append(
                self.session_id, entries, run_id=run_id, meta=meta or None
            )
            if store.checkpointer is not None and pointer:
                await store.clear_active_run_id(self.session_id, expected=pointer)
        except Exception as exc:  # noqa: BLE001 — logged; the stop itself stands
            log.warning("could not save stopped run %s: %s", run_id, exc)

    # -- snapshot mirror ------------------------------------------------- #

    def _ingest(self, ev: events.Event) -> None:
        # A retry or compacting notice is current only until the next event,
        # so the buffer holds at most the latest one, as its tail: a reconnect
        # during the backoff (or the summary) shows it, one after it doesn't.
        if self.in_flight_buffer and isinstance(
            self.in_flight_buffer[-1],
            (events.ModelCallRetrying, events.ContextCompacting),
        ):
            self.in_flight_buffer.pop()
        if isinstance(ev, events.TurnStarted):
            self._admitted = True
            self.turns = ev.turn
            self.in_flight_buffer = []
            self.current_turn_entries = []
        # A call's progress is current only until the next one, its result,
        # or the run's end: a re-attach replays the latest per running call.
        if isinstance(ev, (events.ToolCallProgress, events.ToolCallCompleted)):
            self._drop_progress(ev.call.id)
        elif isinstance(ev, (events.RunCompleted, events.RunFailed)):
            self._drop_progress()
        if isinstance(ev, events.ToolCallProgress):
            self.in_flight_buffer.append(ev)
            self._reporting.add(ev.call.id)
        # A call's start, kept as long as its card is current (to its result,
        # which settles the card; a ToolCallFailed comes before that).
        if isinstance(ev, events.ToolCallStarted):
            self._call_started[ev.call.id] = time.monotonic()
        elif isinstance(ev, events.ToolCallCompleted):
            self._call_started.pop(ev.call.id, None)
        elif isinstance(
            ev,
            (
                events.TurnStarted,
                events.TurnEnded,
                events.RunCompleted,
                events.RunFailed,
            ),
        ):
            self._call_started.clear()
        if isinstance(
            ev,
            (
                events.TurnStarted,
                events.TextDelta,
                events.ReasoningDelta,
                events.OutputDiscarded,
                events.ModelCallRetrying,
                events.ModelCallCompleted,
                events.ToolCallStarted,
                events.ToolCallCompleted,
                # (an ApprovalRequired goes out as an ApprovalAsked frame)
                events.InputInjected,
                events.ContextCompacted,
                events.ToolCallFailed,
                events.RunCompleted,
                events.RunFailed,
            ),
        ) or (isinstance(ev, events.ContextCompacting) and ev.active):
            self.in_flight_buffer.append(ev)
        if isinstance(ev, events.ContextCompacted):
            self._compactions.append(ev.notice)
        if isinstance(ev, events.InputInjected):
            self.current_turn_entries.append(
                InputEntry(role="user", content=ev.content, origin=ev.origin)
            )
        elif isinstance(ev, events.ModelCallCompleted):
            self.current_turn_entries.extend(ev.entries)
        elif isinstance(ev, events.ToolCallCompleted):
            # ``ev.result`` is the tool's raw return value — for a
            # parts-returning tool that IS the parts list, so the mirror
            # carries them and the tool-images route can serve a live run's
            # images before any checkpoint persists the real entry.
            self.current_turn_entries.append(
                ToolResultEntry(
                    call_id=ev.call.id,
                    output=ev.output,
                    is_error=ev.is_error,
                    parts=None if ev.is_error else coerce_parts(ev.result),
                )
            )
        elif isinstance(ev, events.TurnEnded):
            self.completed_mirror.extend(self.current_turn_entries)
            self.current_turn_entries = []
            self.in_flight_buffer = []
        if isinstance(ev, events.OutputDiscarded):
            # A retry wiped this turn's partial output — drop the buffered deltas.
            self.in_flight_buffer = [
                e
                for e in self.in_flight_buffer
                if not isinstance(e, (events.TextDelta, events.ReasoningDelta))
            ]

    def _drop_progress(self, call_id: str | None = None) -> None:
        """Take a call's buffered progress out (every call's, without one).
        A new list, never an edit in place: an attach holds a copy of it."""
        if call_id is None:
            if not self._reporting:
                return
            self._reporting.clear()
        elif call_id in self._reporting:
            self._reporting.discard(call_id)
        else:
            return
        self.in_flight_buffer = [
            e
            for e in self.in_flight_buffer
            if not isinstance(e, events.ToolCallProgress)
            or (call_id is not None and e.call.id != call_id)
        ]

    def open_call(self) -> ToolCall | None:
        """The tool call under way, the newest of several; None between calls."""
        started: list[ToolCall] = []
        for ev in self.in_flight_buffer:
            if isinstance(ev, events.ToolCallStarted):
                started.append(ev.call)
            elif isinstance(ev, events.ToolCallCompleted):
                started = [call for call in started if call.id != ev.call.id]
        return started[-1] if started else None

    def _publish(self, ev: events.Event) -> None:
        if isinstance(ev, events.ToolCallCompleted) and (
            told := _told_of_commands(ev.result)
        ):
            self.deps.processes.mark(
                self.session_id,
                started=told[0],
                title=_described(ev.call.arguments),
                age=told[1],
            )
        self._ingest(ev)
        self.hub.publish(ev)

    def _publish_frame(self, frame: LegFrame) -> None:
        if isinstance(frame, Suspended):
            self._drop_progress(frame.call_id)  # the call waits: not running
        # Buffered like the run's own events: a re-attach replays the card
        # and how it was settled, so it never shows a decided card as open.
        self.in_flight_buffer.append(frame)
        self.hub.publish(frame)

    def announce(
        self, frame: MCPUnavailable | ElicitationAsked | ElicitationResolved
    ) -> None:
        """A frame from outside the run's events — a plugin saying something
        to the chat while the run goes on — sent and kept like the run's own."""
        self._publish_frame(frame)

    def _publish_refs(self, entries: list[TranscriptEntry]) -> None:
        """Name the finished leg's user turns (its segment is keyed by run_id)
        and place them and their replies in it.

        Numbered from the run's own canonical ``entries``. The client stamps
        the frame onto its bubbles by position, so it is sent only when those
        are the turns the mirror — what streamed — shows.
        """
        refs = user_turn_refs([Run(self.run_id, entries)])
        shown = sum(
            1
            for e in self.completed_mirror
            if isinstance(e, InputEntry) and e.role == "user"
        )
        run = self.run_id
        if run and len(refs) == shown:
            places = [
                TurnEntriesData(
                    question=EntryAtData(run=run, index=q),
                    answer=None if a is None else EntryAtData(run=run, index=a),
                )
                for q, a in user_turn_places(entries)
            ]
            frame = UserTurnRefs([r for r in refs if r], places)
            # Replayed with the leg's RunCompleted to a reconnect before this
            # leg is cleared away: its snapshot leaves these turns unnamed.
            self.in_flight_buffer.append(frame)
            self.hub.publish(frame)

    async def _publish_timing(self) -> None:
        """Send the just-finished leg's timing, read back from the segment the
        loop wrote before its ``RunCompleted`` — the very figures a replay
        shows, so a live answer and a reloaded one agree. Nothing when that
        segment went untimed (resumed from a checkpoint that predates timing).

        Best-effort: the answer is already saved, so a failed read-back only
        costs the live footer its duration — never the run its success.
        """
        session = self.deps.session
        if session is None:
            return
        try:
            segments = await session.segments(self.session_id)
        except Exception as exc:
            log.warning("timing read failed for session %s: %s", self.session_id, exc)
            return
        # Keyed by run_id when checkpointing; else the store minted one, and
        # this leg's segment is the newest.
        seg = next(
            (s for s in reversed(segments) if s.run_id == self.run_id),
            None if self.run_id else (segments[-1] if segments else None),
        )
        timing = segment_timing(seg.meta) if seg is not None else None
        if timing is None:
            return
        start, finish = timing
        frame = LegTiming(finished_at=finish, duration=max(0.0, finish - start))
        self.in_flight_buffer.append(frame)  # as for refs: a reconnect replays it
        self.hub.publish(frame)

    # -- the supervised task --------------------------------------------- #

    async def _run(self) -> None:
        RUN_SOURCE.set(self.source)  # tag every log line under this task
        deps, sid = self.deps, self.session_id
        session, store = deps.session, deps.store
        UI_DATA_SINK.set((store, sid))
        RUN_CLIENT.set(self.client or None)
        RUN_SERVER.set(deps)
        RUN_PROJECT.set(deps.project_of(self.binding))
        RUN_IN_TASK.set(self.is_task)
        next_input: str | list[Message] = self._first_input
        ckpt = self._first_ckpt
        seed = self._seed_entries
        title_args: tuple[str, str, Any, str] | None = None
        succeeded = False
        error_seen = False
        final_error: str | None = None  # message for the durable run record
        failed_terminally = False  # ended in a non-resumable failure (drop checkpoint)
        # Set when the run suspended on a card: what its record waits for.
        waiting_for: JsonObject | None = None
        # The durable run record, under the run's stable id — so a resumed run
        # finalizes the row it opened. Best-effort bookkeeping: never let it
        # break the run itself.
        record_id = self.record_id
        try:
            waited = await store.start_run(
                RunRow(
                    id=record_id,
                    session_id=sid,
                    agent=self.agent_name,
                    source=self.source,
                    status="running",
                    error=None,
                    started_at=self.started_at,
                    finished_at=None,
                    usage=None,
                    model=model_name(self.agent),
                )
            )
            # What waited with the run while it was stopped (on a card, or
            # cut off) is read first: it arrived before whatever resumed the
            # run, or was injected since. (No await: nothing slips between.)
            if waited:
                later = self.mailbox.drain()
                for item in [*queued_messages(waited), *later]:
                    self.mailbox.push(
                        item.content, origin=item.origin, token=item.token
                    )
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("run record insert failed for %s: %s", sid, exc)
        log.info("run started: session=%s agent=%s", sid, self.agent_name)
        deps.emit(
            "run_started",
            RunStartedData(
                session_id=sid,
                run_id=record_id,
                agent=self.agent_name,
                source=self.source,
            ),
        )
        try:
            # A task's own limits (its Subagents plugin's), on every leg it
            # runs; any other chat runs on the server's.
            own = await store.run_limits(sid)
            while True:
                self.run_id = ckpt.resolved_run_id if ckpt is not None else None
                # Bail before starting a leg that was cancelled mid-setup. On an
                # auto-chain hop the cancel endpoint can capture the prior leg's
                # run_id (this leg's pointer advanced a step earlier in
                # _checkpoint_for), so its eager active_run_id clear no-ops.
                # Starting this leg would then persist an ``interrupted``
                # checkpoint the stale clear left reachable, and a reconnect could
                # revive the stopped run; not starting it lets the finally clear
                # the pointer cleanly. self.run_id is set above, so cleanup targets
                # this leg.
                if self.cancel.is_cancelled:
                    break
                segments = await session.segments(sid) if session is not None else []
                self.history_runs = segments_runs(segments)
                self.completed_mirror = list(seed)
                self._compactions = []
                self._mirror_run_id = self.run_id
                self.current_turn_entries = []
                self.in_flight_buffer = []
                self._call_started.clear()
                budget = (
                    replace(own.budget)
                    if own.budget is not None
                    else deps.fresh_budget()
                )
                max_turns = (
                    deps.max_turns_for(self.agent_name)
                    if own.max_turns is None
                    else own.max_turns
                )
                if self.fresh_allowance and ckpt is not None and ckpt.resume_from:
                    # A person's message continues the run: its limits count
                    # from where it stopped, not from its first leg.
                    max_turns += ckpt.resume_from.turns
                    budget = _counted_from(budget, ckpt.resume_from)
                handle = Runner.stream(
                    self.agent,
                    next_input,
                    deps=self.run_deps,
                    session=session,
                    session_id=sid,
                    context_policy=deps.context_policy,
                    cancel_token=self.cancel,
                    mailbox=self.mailbox,
                    max_turns=max_turns,
                    budget=budget,
                    retry=deps.retry,
                    tracer=deps.tracer,
                    checkpoint=ckpt,
                )
                succeeded = False
                error_seen = False
                async for ev in handle:
                    if self._frozen is not None:
                        # The run advances only as this loop pulls it: holding
                        # the next pull until a stop's write lands means a run
                        # finishing in the background can't store first.
                        await asyncio.shield(self._frozen)
                    if isinstance(ev, events.ApprovalRequired):
                        # The loop gates on the consumer: the iterator does
                        # not advance until the request is settled here.
                        # Without someone to ask (a blocking /api/chat), it
                        # goes to the agent's approval_handler, else is denied.
                        if self.await_approvals:
                            await self._answer_approval(ev, handle.approvals)
                        continue
                    if isinstance(ev, events.RunFailed):
                        error_seen = True
                        if isinstance(ev.error, RunSuspended):
                            if self._suspended is None and ev.error.call is not None:
                                # A tool put its answer off (an ask_human
                                # question nobody answered in time).
                                self._publish_frame(Suspended(ev.error.call.id))
                            if self._suspended is not None or ev.error.call:
                                # Not a failure: the run waits on that call.
                                # It ends just below.
                                continue
                    if isinstance(ev, events.RunCompleted) and self.run_id:
                        self._publish_refs(ev.result.entries)
                    if isinstance(ev, events.RunCompleted):
                        await self._publish_timing()
                    if isinstance(ev, events.ModelCallCompleted) and ev.context_window:
                        self.context_window = ev.context_window
                    self._publish(ev)
                    if isinstance(ev, events.RunCompleted):
                        succeeded = True
                        self.succeeded = True
                        self.final_output = ev.result.output
                        self.final_direct = ev.result.direct
                        self.usage.add(ev.result.usage)
                        if ev.result.last_input_tokens is not None:
                            self.last_input_tokens = ev.result.last_input_tokens
                if not succeeded:
                    # The stream ends with RunFailed instead of raising;
                    # re-raise the terminal error here so the except path
                    # below classifies and persists it exactly as before.
                    await handle.result()
                if (
                    self._is_new
                    and succeeded
                    and title_args is None
                    and self._title_message is not None
                ):
                    title_args = (
                        sid,
                        self._title_message,
                        self.final_output,
                        # Registry key, not agent.name: schedule_title re-picks
                        # the agent from the registry by this string.
                        self.agent_name,
                    )
                if succeeded and store.checkpointer is not None:
                    # Before the check below, not after: from that check to
                    # the eviction nothing may yield, or a message injected
                    # in between is accepted and read by no run.
                    await store.clear_active_run_id(sid, expected=self.run_id)
                # Auto-chain: what is still queued stays queued (tokens and
                # all), and the next run starts with empty input, so the loop
                # takes it as user turns — past its input guardrails.
                if not self.mailbox or self.cancel.is_cancelled or not succeeded:
                    break
                next_input = []
                seed = []
                ckpt = await self.supervisor._checkpoint_for(
                    sid, uuid.uuid4().hex, self.client, record_id=record_id
                )
            if (
                succeeded
                and self.cancel.is_cancelled
                and store.checkpointer is not None
            ):
                # Stopped on an auto-chain hop: the pointer names the leg
                # the stop kept from starting.
                await store.clear_active_run_id(sid, expected=self.run_id)
        except RunSuspended as exc:
            # Suspended on a card nobody answered, or by a tool that put its
            # answer off: the checkpoint and its pointer stay (core classifies
            # this "interrupted"), and the record says what the run waits for.
            # A stop that landed with it wins.
            if self._user_cancelled:
                final_error = str(exc) or exc.__class__.__name__
                self.final_exception = exc
            elif self._suspended is not None:
                # The card no longer has a deadline: it waits for its answer.
                card = {**approval_data(self._suspended), "expires_at": None}
                waiting_for = {"kind": "approval", "request": cast(JsonObject, card)}
            elif exc.call is not None and not (self.is_task and exc.question is None):
                # An ask_human question (the exception carries its text: it is
                # answered with POST /api/chat/answer), or another tool that
                # put its answer off (a message resumes it). Not that one in a
                # task's chat, which takes no message: it ends there, below.
                request: JsonObject = {
                    "id": exc.call.id,
                    "name": exc.call.name,
                    "arguments": exc.call.arguments,
                }
                if exc.question is not None:
                    request["question"] = exc.question
                waiting_for = {
                    "kind": "question" if exc.question is not None else "call",
                    "request": request,
                }
            else:
                final_error = str(exc) or exc.__class__.__name__
                self.final_exception = exc
        except Exception as exc:
            # A terminal failure (MaxTurnsExceeded, provider error, …) that the
            # loop didn't already surface as a RunFailed: synthesize one so
            # subscribers see a clear notice, mirroring the old drive_stream.
            # Said once: a run that surfaced it (RunFailed) logged it too, as
            # ``run.<status>`` — one that failed before it ran did not.
            (log.debug if error_seen else log.warning)(
                "supervised run %s ended: %s", sid, exc
            )
            final_error = str(exc) or exc.__class__.__name__
            self.final_exception = exc
            if not error_seen:
                # Publish via _publish so the synthesized error also lands in the
                # snapshot mirror / in-flight buffer — a dropped client that
                # re-attaches then still replays the terminal error.
                self._publish(events.RunFailed(error=exc))
            # A non-resumable ("failed") end is never offered for reconnect, so the
            # next GET would silently drop its checkpoint and the partial work would
            # vanish on reload. Flag it so the finally folds it into the Session.
            failed_terminally = CheckpointWriter.classify(exc) == "failed"
        finally:
            # Terminal disposition of THIS leg's run_id (target our own run_id, not
            # a re-read pointer — a newer run may have claimed it; the expected=
            # guards below likewise won't clobber that run):
            #   * user stop, or a non-resumable failure -> persist the partial
            #     transcript, then drop the checkpoint + pointer so exactly one
            #     durable copy survives a reload (no resume, hence no double-count).
            #   * transient interrupt / graceful shutdown -> keep the checkpoint so
            #     a reconnect can resume it; the Session is left untouched.
            #   * the same in a subagent's task chat -> as a failure: nobody
            #     continues a run there (the chat takes no message, and the run
            #     that awaited it has its outcome), so a checkpoint would only
            #     hold the chat against its parent's follow-up. Only a run
            #     waiting on a card (an approval, a question) keeps one there.
            #   * success -> the loop already persisted + cleared; nothing to do.
            rid = self.run_id
            settled = (
                self.is_task
                and not succeeded
                and waiting_for is None
                and not self._user_cancelled
            )
            if (
                settled
                and self.final_exception is not None
                and not self.cancel.is_cancelled  # a shutdown is no failure
            ):
                failed_terminally = True
            # A leg that didn't complete published no RunCompleted, so its
            # spend lives only in the checkpoint head — fold it in before the
            # snapshot is (possibly) deleted below. Best effort, like the rest
            # of the run record.
            if not succeeded and rid and store.checkpointer is not None:
                try:
                    snapshot = await store.checkpointer.load(rid)
                    if snapshot is not None:
                        self.usage.add(snapshot.usage)
                        if snapshot.last_input_tokens is not None:
                            self.last_input_tokens = snapshot.last_input_tokens
                except Exception as exc:  # pragma: no cover - defensive
                    log.warning("usage read failed for run %s: %s", rid, exc)
            if (
                store.checkpointer is not None
                and rid
                and (self._user_cancelled or failed_terminally or settled)
            ):
                # A user stop froze at cancel time; a failure freezes now. Either
                # way the write lands before the checkpoint goes, so the run is
                # never in neither place. ``_discard_partial``: being deleted.
                if (failed_terminally or settled) and not self._discard_partial:
                    self.freeze()
                if self._frozen is not None:
                    await self._frozen
                await store.checkpointer.delete(rid)
                await store.clear_active_run_id(sid, expected=rid)
            if self._frozen is not None:
                # With no checkpoint too: a stop's unread notices are written
                # before the run leaves ``_draining`` (``settle`` waits there).
                await self._frozen
            if waiting_for is not None and self._user_cancelled:
                waiting_for = None  # a stop landed meanwhile: it wins
            if waiting_for is not None:
                # What the run had not read yet goes with it: a resume puts it
                # back in the mailbox. Recorded before the run leaves the
                # registry, so no start can slip in while the chat looks idle.
                # This is the record's one write: a report queued for it from
                # here on goes straight to the row (queue_for_run).
                waiting_for["queued"] = [
                    _queued_entry(item) for item in self.mailbox.drain()
                ]
                try:
                    await store.finish_run(
                        record_id,
                        status="waiting",
                        usage=usage_dict(
                            self.usage,
                            last_input_tokens=self.last_input_tokens,
                            context_window=self.context_window,
                        )
                        if self.usage.total_tokens
                        else None,
                        waiting_for=waiting_for,
                    )
                    # A message injected while that write was under way, into
                    # a run that will not read it: it waits with the run too.
                    # (No await between the last drain and the eviction below.)
                    while late := self.mailbox.drain():
                        for item in late:
                            await store.queue_for_run(record_id, _queued_entry(item))
                except Exception as exc:  # pragma: no cover - defensive
                    log.warning("run record write failed for %s: %s", sid, exc)
                self.supervisor._kept[sid] = Kept(
                    self.source_agent, self.mailbox, self.source, self.is_task
                )
            await deps.approvals.release(sid)
            self.hub.close()
            self.supervisor._evict(sid, self)
            # Nothing reaches this mailbox from here on (``get`` no longer
            # finds the run): what is still in it was accepted and read by no
            # run. A waiting run took its own, and keeps the mailbox.
            unread = self._unread() if waiting_for is None else []
            if title_args is not None:
                deps.schedule_title(*title_args)
            if self._user_cancelled or (not succeeded and final_error is None):
                # Stable outcome text for every cooperative stop: a user cancel
                # surfaces as RunCancelled ("user requested stop"), a shutdown
                # reaches here with no exception at all — both must read
                # "cancelled", not whatever the exception said.
                final_error = "cancelled"
            status: FinishedStatus
            if self._user_cancelled:
                # Even if the run finished in the background (a stop landing as
                # its final answer ended): the chat keeps what was frozen.
                status = "cancelled"
            elif succeeded:
                status = "completed"
            elif waiting_for is not None:
                # Answering its card resumes it (start_run flips the row back).
                status = "waiting"
            elif failed_terminally:
                status = "failed"
            else:
                # Cooperative shutdown or a resumable failure: the checkpoint
                # survives, so a reconnect may pick this run back up — in which
                # case start_run flips this same row back to "running".
                status = "interrupted"
            error = None if status in ("completed", "waiting") else final_error
            self.final_status = status
            self.final_error = error
            # The code the run's `run_failed` frame carried, for a chat opened later.
            error_code = (
                run_error_code(self.final_exception)
                if status in ("failed", "interrupted") and self.final_exception
                else None
            )
            try:
                # A waiting record was written above, before the eviction; a
                # second write here would drop what was queued for it since.
                if status != "waiting":
                    await store.finish_run(
                        record_id,
                        status=status,
                        error=error,
                        error_code=error_code,
                        usage=usage_dict(
                            self.usage,
                            last_input_tokens=self.last_input_tokens,
                            context_window=self.context_window,
                        )
                        if self.usage.total_tokens
                        else None,
                    )
            except Exception as exc:  # pragma: no cover - defensive
                log.warning("run record write failed for %s: %s", sid, exc)
            finally:
                # Only once the record says "cancelled": until then
                # ``stopping`` says it, or a report arriving meanwhile would
                # find the chat idle and wake the run the user just stopped.
                self.supervisor._drained(sid, self)
            log.info(
                "run finished: session=%s status=%s%s",
                sid,
                status,
                f" error={error}" if error else "",
            )
            deps.emit(
                "run_finished",
                RunFinishedData(
                    session_id=sid,
                    run_id=record_id,
                    status=status,
                    error=run_error_data(error, error_code, status),
                    source=self.source,
                ),
            )
            shut_down = self.supervisor._closing or (
                self.cancel.is_cancelled and not self._user_cancelled
            )
            if unread and not shut_down:
                self.supervisor._redeliver_later(sid, unread)
            elif status == "interrupted" and not settled:
                # A shutdown delivers nothing again, and left the run to be
                # resumed: what it had not read waits on its record, now
                # that the record reads "interrupted" (queue_for_run).
                for item in unread:
                    try:
                        await store.queue_for_run(record_id, _queued_entry(item))
                    except Exception as exc:  # pragma: no cover - defensive
                        log.warning("run record write failed for %s: %s", sid, exc)
            if (
                self.is_task
                and status != "waiting"
                and not self.supervisor._closing
                and not self._discard_partial
            ):
                # A task's background commands end with its run, however it
                # ended: nobody is left to read their exit. Not when it only
                # paused on a card (it goes on), nor when the session is about
                # to close anyway (shutdown, the chat's deletion). Before this
                # run's task ends, so the task's report follows the stop.
                try:
                    await deps.processes.stop_running(sid)
                except Exception as exc:  # noqa: BLE001 — the report still goes
                    log.warning("stopping %s's commands failed: %r", sid, exc)

    def _unread(self) -> list[Injected]:
        """Take what this run leaves unread that goes again, once its record
        is written (:func:`~lovia.web.notify.redeliver`): a report or an exit
        notice. A person's or a schedule's message is dropped, as on a stop
        of a waiting run: no guardrail saw it, and the page shows it unsent.
        On a shutdown nothing is delivered again: it waits with a run left
        resumable, and is dropped otherwise (the caller's call). Nothing
        goes out of a chat being deleted.

        Only what goes is taken out: a task's mailbox is its parent's
        ``send_to_subagent`` channel too (``ChildSpec.mailbox``), and the
        plugin names what the parent sent in the task's report once the task
        has ended. In a mailbox no one else holds, what stays is dropped."""
        from .waiting import KEPT_ORIGINS

        unread = self.mailbox.pending()
        kept = (
            []
            if self._discard_partial
            else [
                i
                for i in unread
                if i.origin in KEPT_ORIGINS and self.mailbox.remove(i.token)
            ]
        )
        going = {i.token for i in kept}
        dropped = sum(
            i.token not in going and not (self.is_task and i.origin == "agent")
            for i in unread
        )
        if dropped:
            log.info(
                "dropped %d unread message(s) of session %s's run",
                dropped,
                self.session_id,
            )
        return kept


# --------------------------------------------------------------------------- #
# RunSupervisor — process-wide registry (one controller per session)
# --------------------------------------------------------------------------- #


def _spent_before(record: JsonObject | None, leg: Usage) -> Usage:
    """What a resumed run's earlier legs spent: its record's usage, written
    when it was interrupted, less what the interrupted leg had spent then —
    the leg reports that again, in its own total, when it completes."""
    fields = (
        "input_tokens",
        "output_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
    )
    return Usage(
        **{
            f: max(0, int(cast(int, (record or {}).get(f) or 0)) - getattr(leg, f))
            for f in fields
        }
    )


def _counted_from(budget: RunBudget | None, snapshot: RunSnapshot) -> RunBudget | None:
    """``budget`` with every limit raised by what ``snapshot``'s run already
    spent: a resumed run carries its spend (tokens, tool calls, seconds), so
    this leaves the whole allowance for what comes after."""
    if budget is None:
        return None

    def more(limit: int | float | None, spent: int | float) -> Any:
        return None if limit is None else limit + spent

    used = snapshot.usage
    return replace(
        budget,
        max_input_tokens=more(budget.max_input_tokens, used.input_tokens),
        max_output_tokens=more(budget.max_output_tokens, used.output_tokens),
        max_total_tokens=more(budget.max_total_tokens, used.total_tokens),
        # As the loop carries it: pending calls count again when they replay.
        max_tool_calls=more(
            budget.max_tool_calls,
            max(0, snapshot.tool_calls - len(pending_tool_calls(snapshot.entries))),
        ),
        max_seconds=more(budget.max_seconds, snapshot.elapsed),
    )


class RunSupervisor:
    def __init__(self, deps: RouterDeps) -> None:
        self.deps = deps
        self._controllers: dict[str, RunController] = {}
        # Per-chat start locks (see start/start_resume); weak, so a chat's
        # lock is gone once no start holds or waits on it.
        self._starting: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        # Cancelled runs whose task is still winding down. Cancellation is
        # cooperative — the run only stops at its next safe point, which for a
        # mid-flight tool is after that tool returns — while ``cancel`` evicts
        # the controller immediately so the next message starts a fresh run.
        # Anything that must not race the wind-down's terminal persist waits
        # here; see :meth:`drain`. A *set* per session, not one controller: a
        # session whose replacement run is stopped just as fast has two runs
        # winding down at once, and both can still write.
        self._draining: dict[str, set[RunController]] = {}
        # The client context of each session's latest run, for the runs that
        # session starts on nobody's request: its subagent tasks, and the
        # report runs that deliver their results back into it.
        self.last_client: dict[str, JsonObject] = {}
        # What a run suspended on a card resumes with in this process: the
        # agent it was handed (a subagent task's is an unregistered clone,
        # which no registry lookup finds) and its mailbox (a task's is shared
        # with the run that spawned it). A restart loses it; a chat's run
        # then resumes by the registry, a task's is settled at startup.
        self._kept: dict[str, Kept] = {}
        # Set when a controller registers for a session, so a caller following
        # that session's run across suspensions (see :meth:`follow`) wakes.
        self._registered: dict[str, asyncio.Event] = {}
        # Deliveries of what ended runs left unread; shutdown closes the path.
        self._redelivering: set[asyncio.Task[None]] = set()
        # Tasks that report a run's end to another chat (a subagent's, to its
        # parent): shutdown waits for them, so the report is kept.
        self._reporting: set[asyncio.Task[Any]] = set()
        self._closing = False
        self._closed = asyncio.Event()  # set with _closing, for who sleeps

    @property
    def closing(self) -> bool:
        """Whether :meth:`shutdown` has begun: no run starts or resumes."""
        return self._closing

    async def closing_within(self, seconds: float) -> bool:
        """Sleep ``seconds``, or until :meth:`shutdown` begins: whether it has."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._closed.wait(), timeout=seconds)
        return self._closing

    def reports(self, task: asyncio.Task[Any]) -> None:
        """``task`` reports a run's end to another chat once that run is over:
        :meth:`shutdown` waits for it."""
        self._reporting.add(task)
        task.add_done_callback(self._reporting.discard)

    @property
    def max_background_runs(self) -> int:
        return self.deps.max_background_runs

    def kept(self, session_id: str) -> Kept | None:
        """What the session's suspended run resumes with here, if this
        process suspended it."""
        return self._kept.get(session_id)

    def forget(self, session_id: str) -> None:
        """Drop what a suspended run was kept with: it was stopped, or its
        chat deleted. Wakes whoever follows it (:meth:`follow`)."""
        self._kept.pop(session_id, None)
        if (event := self._registered.pop(session_id, None)) is not None:
            event.set()

    def forget_all(self) -> None:
        """:meth:`forget` every suspended run (every chat was deleted)."""
        for session_id in [*self._kept, *self._registered]:
            self.forget(session_id)

    def _register(self, session_id: str, ctrl: RunController) -> None:
        self._controllers[session_id] = ctrl
        self._kept.pop(session_id, None)
        if (event := self._registered.pop(session_id, None)) is not None:
            event.set()

    async def follow(
        self, session_id: str, ctrl: RunController
    ) -> RunController | None:
        """Wait for ``ctrl``'s run to end, following it across suspensions:
        the controller it finally ended with, or None when it was stopped (or
        its chat deleted) while it waited on a card."""
        from .waiting import find_waiting

        try:
            while True:
                if ctrl.task is not None:
                    await asyncio.wait([ctrl.task])
                if ctrl.final_status != "waiting":
                    return ctrl
                while True:
                    event = self._registered.setdefault(session_id, asyncio.Event())
                    # Its resume runs under the same record; any other run in
                    # the chat is a new one, started after it was stopped.
                    live = self.get(session_id)
                    if live is not None and live.record_id == ctrl.record_id:
                        if live is not ctrl:
                            ctrl = live
                            break
                    rows = await self.deps.store.list_runs(
                        run_id=ctrl.record_id, limit=1
                    )
                    status = rows[0].status if rows else None
                    if status == "waiting":
                        if await find_waiting(self.deps, session_id) is None:
                            return None  # its checkpoint went: settled
                    elif status != "running":
                        return None  # stopped, or its chat deleted
                    # "running" with no controller: a resume is registering.
                    # Woken by a register or a stop (forget); the timeout is a
                    # safety net for a path that settles it without either.
                    # asyncio's: not the builtin before Python 3.11.
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(event.wait(), timeout=5.0)
        finally:
            self._registered.pop(session_id, None)

    def get(self, session_id: str) -> RunController | None:
        return self._controllers.get(session_id)

    def __iter__(self) -> Any:
        return iter(list(self._controllers.items()))

    async def _checkpoint_for(
        self,
        sid: str,
        run_id: str,
        client: JsonObject | None,
        *,
        record_id: str | None = None,
    ) -> CheckpointOptions | None:
        """Point the chat at a leg's checkpoint ``run_id``; ``record_id`` names
        the run it continues (None: a first leg, whose record is ``run_id``)."""
        store = self.deps.store
        if store.checkpointer is None:
            return None
        await store.set_active_run_id(sid, run_id, context=client, record_id=record_id)
        return CheckpointOptions(
            checkpointer=store.checkpointer,
            run_id=run_id,
            delete_on_success=True,
        )

    async def start(
        self,
        *,
        session_id: str,
        agent: Agent[Any],
        input: str | list[Message],
        is_new: bool,
        title_message: str | None,
        autostart: bool = False,
        source: str = "user",
        mailbox: Mailbox | None = None,
        client: JsonObject | None = None,
        run_deps: Any = None,
        await_approvals: bool = True,
        model: str | None = CHATS_OWN,
    ) -> RunController:
        """Register a run for ``session_id``; the caller begins it
        (``subscribe_live``), or ``autostart`` does. It is on ``model``
        (None: the default), else on the chat's own.

        ``run_deps`` is the run's ``RunContext.deps``, built by the caller from
        ``client`` (the page's context) with :func:`build_run_deps` before
        it writes anything — so a refusal leaves no trace, and no deployer
        code runs between the checks here and the registration.

        ``await_approvals=False`` doesn't park the run on an approval: the
        agent's ``approval_handler`` decides, else the call is denied.
        """
        # A run stopped a moment ago must be in the history this one loads.
        await self.settle(session_id)
        # One start at a time per chat: binding the workspace may switch
        # the chat session's policy (set_policy), which a start about to
        # lose to a concurrent one must never do under the winner's run.
        async with self._start_lock(session_id):
            self._check_slot(session_id)
            # A run suspended on a card is still this chat's run: a fresh one
            # would take over its checkpoint pointer and lose it. Each starter
            # decides what to do instead (resume it, queue for it, skip).
            if await find_waiting(self.deps, session_id) is not None:
                raise WebError(
                    409,
                    "run_waiting",
                    "this chat's run waits on an approval",
                    hint="answer its approval card to resume it, or stop it",
                )
            # So is one cut off by a limit, a failure or a shutdown: its work
            # lives only in its checkpoint, which a fresh run would orphan. A
            # message continues it (resume_interrupted); others skip or queue.
            if await find_interrupted(self.deps, session_id) is not None:
                raise WebError(
                    409,
                    "run_interrupted",
                    "this chat's run stopped and waits for a message",
                    hint="send a message to the chat to continue it",
                )
            meta = await self.deps.store.get(session_id)
            agent_name = self.deps.name_of(agent)  # before binding copies the agent
            grants = await self.deps.grant_owner(session_id)
            # The chat's directory, checked against the server's constraints,
            # and its permission mode and model, read now: a later mode switch
            # reaches the run through ``retune``, a model switch the next run.
            binding = self.deps.chat_binding(agent, meta)
            handed = agent
            agent = self.deps.effective_agent(agent, binding)
            # Named and put on in one step, with no await between: Settings
            # may change the default while what follows awaits.
            chat_model = self.deps.run_model(model_of_run(model, meta))
            agent = self.deps.on_chat_model(agent, model_of_run(model, meta))
            # Every run of one web session shares that session's workspace session
            # (lazily opened here), so background processes survive across runs —
            # they die with the *chat* (deletion/shutdown), not with the turn.
            # Its policy reads the chat's attachment folder, never writes it
            # (a remote chat's: the host's copy, put there now).
            folder = await attachments_for_run(self.deps.store, session_id, agent)
            agent = await self.deps.workspaces.bind(session_id, agent, folder)
            # What a page attaching before the task opens its leg is shown —
            # one that follows the run_started event, from a run sent by
            # another client, gets there first: the task sets the same again.
            # Best effort: a history that won't load fails the run in its task,
            # as a failed run — raised here, it would stall a schedule's fire.
            history: Runs = []
            if self.deps.session is not None:
                try:
                    history = segments_runs(
                        await self.deps.session.segments(session_id)
                    )
                except Exception as exc:
                    log.warning("history prefill failed for %s: %s", session_id, exc)
            # Those awaits may have let a concurrent start for this chat in.
            # (Its workspace is this chat's too: nothing to undo.)
            self._check_slot(session_id, cap=False)
            client = dict(client or {})
            # ``input`` seeds the transcript for immediate display and is what the
            # runner consumes. A plain string is the text-only path; a list[Message]
            # (one ``user([...parts])``) carries composer attachments as content
            # parts, which input_to_entries preserves into the InputEntry.
            if isinstance(input, str):
                seed: list[TranscriptEntry] = (
                    [InputEntry(role="user", content=input, origin="user")]
                    if input
                    else []
                )
            else:
                seed = as_new_input(input_to_entries(input)) if input else []
            fork = is_fork_run(source)
            if fork:
                agent = as_fork(agent)
            agent = self.deps.chat_agent(agent, meta, fork=fork)
            ctrl = RunController(
                deps=self.deps,
                supervisor=self,
                session_id=session_id,
                agent=agent,
                agent_name=agent_name,
                first_input=input,
                first_checkpoint=None,
                seed_entries=seed,
                is_new=is_new,
                title_message=title_message,
                source=source,
                mailbox=mailbox,
                client=client,
                run_deps=run_deps,
                await_approvals=await_approvals,
                chat_created_at=meta.created_at if meta else None,
            )
            ctrl.binding, ctrl.source_agent = binding, handed
            ctrl.chat_model = chat_model
            ctrl.grant_owner = grants
            ctrl.is_task = bool(meta and meta.parent_id)
            ctrl.history_runs = history
            ctrl.completed_mirror = list(seed)
            # Reserve the session slot BEFORE the checkpoint await: two concurrent
            # starts (e.g. two tabs submitting at once) would otherwise both pass the
            # caller's live-check and the second would silently orphan the first's
            # running task. The loser now gets the 409 above and attaches instead.
            self._register(session_id, ctrl)
            self.last_client[session_id] = client
        # The first leg's checkpoint id is the run's id too.
        ctrl.record_id = uuid.uuid4().hex
        try:
            ckpt = await self._checkpoint_for(session_id, ctrl.record_id, client)
        except BaseException:
            self._controllers.pop(session_id, None)
            # A concurrent request may have attached during that await; close
            # the hub so its SSE ends instead of waiting on a task that will
            # never start. (After a *successful* start there is no such hang:
            # the caller reaches subscribe_live with no awaits in between, and
            # autostart begins the task right below.)
            ctrl.hub.close()
            raise
        if self._closing and self._controllers.get(session_id) is ctrl:
            # Shutdown began during that write and saw a controller with no
            # task to stop: beginning it now would run past the shutdown.
            self._controllers.pop(session_id, None)
            ctrl.hub.close()
            await self.deps.store.clear_active_run_id(
                session_id, expected=ctrl.record_id
            )
            self._check_slot(session_id)
        ctrl._first_ckpt = ckpt
        ctrl.run_id = ckpt.resolved_run_id if ckpt is not None else None
        if autostart:
            # Clientless (scheduled) run: begin the task now, with no subscriber.
            ctrl._ensure_begun()
        return ctrl

    async def start_resume(
        self,
        *,
        session_id: str,
        agent: Agent[Any],
        snapshot: RunSnapshot,
        client: JsonObject | None = None,
        run_deps: Any = None,
        answers: dict[str, Approval] | None = None,
        inbox: list[Injected] | None = None,
        mailbox: Mailbox | None = None,
        source: str = "user",
        autostart: bool = False,
        await_approvals: bool = True,
        fresh_allowance: bool = False,
        model: str | None = CHATS_OWN,
    ) -> RunController:
        """Register a resume of ``snapshot``; ``run_deps``, ``mailbox``,
        ``source``, ``autostart``, ``await_approvals`` and ``model`` as for
        :meth:`start`.

        A run suspended on a card resumes with that card's answer in
        ``answers`` (by call id: the resumed run asks again, see
        ``RunController._answers``). ``inbox`` holds what the resumed run
        reads at its next turn, after the messages that waited with it on
        its record (the task takes those as it starts).
        ``fresh_allowance``: a person's message asked for the resume, so its
        turn and budget limits count from here."""
        # One start at a time per chat: binding the workspace may switch
        # the chat session's policy (set_policy), which a start about to
        # lose to a concurrent one must never do under the winner's run.
        # A resume a person's message asked for is new work, held to the run
        # cap like a fresh start; a reconnect or an answer picks up old work.
        cap = fresh_allowance
        async with self._start_lock(session_id):
            self._check_slot(session_id, cap=cap)
            meta = await self.deps.store.get(session_id)
            agent_name = self.deps.name_of(agent)  # before binding copies the agent
            grants = await self.deps.grant_owner(session_id)
            # The chat's binding and model as they are now, like a fresh run's.
            binding = self.deps.chat_binding(agent, meta)
            handed = agent
            agent = self.deps.effective_agent(agent, binding)
            # Named and put on in one step, with no await between: Settings
            # may change the default while what follows awaits.
            chat_model = self.deps.run_model(model_of_run(model, meta))
            agent = self.deps.on_chat_model(agent, model_of_run(model, meta))
            # Same chat-scoped workspace binding as start(): the resumed leg's
            # background processes are gone (they never survive a restart), but
            # its shell/file tools must land on the chat's one live session.
            folder = await attachments_for_run(self.deps.store, session_id, agent)
            agent = await self.deps.workspaces.bind(session_id, agent, folder)
            self._check_slot(session_id, cap=cap)  # as in start()
            client = dict(client or {})
            ckpt = CheckpointOptions(
                checkpointer=self.deps.store.checkpointer,
                resume_from=snapshot,
                delete_on_success=True,
            )
            seed = drop_system_entries(list(snapshot.entries))
            # A leg past the first checkpoints under its own id; the pointer beside
            # it names the run it continues.
            record_id = await self.deps.store.get_active_record_id(
                session_id, snapshot.run_id
            )
            records = await self.deps.store.list_runs(run_id=record_id, limit=1)
            # What a page attaching before the task opens its leg is shown (an
            # autostarted resume has no subscriber of its own): the task sets
            # the same again when it starts.
            history = (
                segments_runs(await self.deps.session.segments(session_id))
                if self.deps.session is not None
                else []
            )
            self._check_slot(session_id, cap=cap)  # those awaits, as above
            # A fork's by what started the run, not by who resumes it: every
            # resume path hands in the agent without the fork's guardrail.
            fork = is_fork_run(records[0].source if records else source)
            if fork:
                agent = as_fork(agent)
            agent = self.deps.chat_agent(agent, meta, fork=fork)
            ctrl = RunController(
                deps=self.deps,
                supervisor=self,
                session_id=session_id,
                agent=agent,
                agent_name=agent_name,
                first_input=[],
                first_checkpoint=ckpt,
                seed_entries=seed,
                is_new=False,
                title_message=None,
                # The resumer's identity; if the run already has a record (it
                # normally does — same run_id), start_run keeps the original source.
                source=source,
                mailbox=mailbox,
                client=client,
                run_deps=run_deps,
                await_approvals=await_approvals,
                chat_created_at=meta.created_at if meta else None,
            )
            ctrl.fresh_allowance = fresh_allowance
            ctrl.is_task = bool(meta and meta.parent_id)
            ctrl.binding, ctrl.source_agent = binding, handed
            ctrl.chat_model = chat_model
            ctrl.grant_owner = grants
            ctrl.record_id = record_id
            ctrl.usage = _spent_before(
                records[0].usage if records else None, snapshot.usage
            )
            ctrl.history_runs = history
            ctrl.completed_mirror = list(seed)
            ctrl._admitted = True  # a snapshot holds only input that passed
            ctrl._answers = dict(answers or {})
            for item in inbox or ():
                ctrl.mailbox.push(item.content, origin=item.origin, token=item.token)
            self._register(session_id, ctrl)
            self.last_client[session_id] = client
        if autostart:
            # Begun with no subscriber: a page attaches with reconnect.
            ctrl._ensure_begun()
        return ctrl

    async def retune(self, session_id: str) -> bool:
        """Bring the chat's live run onto the permission mode stored for it
        now. From the run's next tool call on, its workspace session judges
        by that mode's policy (:meth:`WorkspaceSessions.retune`), and what
        the run creates from here on — subagent tasks, spawned chats —
        inherits the mode. The tools the run was given stay as they were.

        False, with nothing changed, when no run is live or its workspace
        can't change in place (a ``build`` hook that varies more than the
        policy per mode): the mode then lands on the next run.
        """
        # Under the start lock: a run starting meanwhile has read the mode
        # before this write, or reads it after — never binds half-way.
        async with self._start_lock(session_id):
            meta = await self.deps.store.get(session_id)
            ctrl = self._controllers.get(session_id)
            if ctrl is None or meta is None or ctrl.binding.root is None:
                return False
            mode = self.deps.effective_mode(meta.workspace_mode)
            binding = ChatBinding(ctrl.binding.root, mode)
            if binding == ctrl.binding:
                return True
            try:
                # From the agent as the run was handed it, not the bound one:
                # a remote chat's bound workspace is no local config to
                # rebuild, and the same build gives the session's own type.
                workspace = workspace_of(
                    self.deps.effective_agent(ctrl.source_agent, binding, hooks=False)
                )
            except Exception as exc:  # noqa: BLE001 — the switch is stored; it lands next run
                log.warning(
                    "mode switch for %s waits for its next run: %s", session_id, exc
                )
                return False
            if workspace is None or not self.deps.workspaces.retune(
                session_id, workspace
            ):
                log.info("mode switch for %s waits for its next run", session_id)
                return False
            ctrl.binding = binding
            # The request it waits on was judged by the old mode.
            await ctrl.recheck_pending()
            return True

    def _start_lock(self, session_id: str) -> asyncio.Lock:
        lock = self._starting.get(session_id)
        if lock is None:
            lock = self._starting[session_id] = asyncio.Lock()
        return lock

    def _check_slot(self, session_id: str, *, cap: bool = True) -> None:
        """Refuse a second run for one session, (``cap``) one over the limit,
        and any once the server is stopping."""
        if self._closing:
            raise WebError(
                503,
                "shutting_down",
                "the server is stopping",
                hint="send it again once the server is back",
            )
        if session_id in self._controllers:
            raise WebError(
                409, "run_active", "a run is already active for this session"
            )
        if cap and len(self._controllers) >= self.max_background_runs:
            raise WebError(429, "too_many_runs", "too many concurrent runs")

    def cancel(
        self, session_id: str, *, discard: bool = False, reason: str | None = None
    ) -> bool:
        """Cancel the live run, if any. ``discard`` additionally drops the
        partial transcript instead of persisting it — for session deletion.
        ``reason`` names who stopped it, for the logs (default: a user stop)."""
        ctrl = self._controllers.get(session_id)
        if ctrl is None:
            return False
        # Evict synchronously so an immediate follow-up /stream starts fresh;
        # the task winds down + deletes its checkpoint in the background.
        self._controllers.pop(session_id, None)
        if ctrl.task is not None:
            self._draining.setdefault(session_id, set()).add(ctrl)
        ctrl._discard_partial = discard
        reason = reason or USER_STOP
        # One line per stop, whatever the run was doing: a run stopped as its
        # final answer ended has no ``run.interrupted`` line to say why.
        log.info("run stop requested: session=%s (%s)", session_id, reason)
        ctrl.cancel_run(user=True, reason=reason)
        return True

    def stopping(self, session_id: str) -> bool:
        """Whether a stopped run of this session is still winding down — its
        record reads "cancelled" only once it has."""
        return bool(self._draining.get(session_id))

    async def settle(self, session_id: str) -> None:
        """Wait until this session's stopped runs have saved what they showed.

        One quick write each (see :meth:`RunController.freeze`) — unlike
        :meth:`drain`, which waits for the runs themselves to wind down.
        """
        for ctrl in list(self._draining.get(session_id, ())):
            if ctrl._frozen is not None:
                # Shielded: a caller giving up must not cancel the write.
                await asyncio.shield(ctrl._frozen)

    async def drain(
        self, session_id: str | None = None, *, timeout: float = 60.0
    ) -> bool:
        """Wait for this session's cancelled runs (every session's, given
        ``None``) to wind down. ``False`` on timeout.

        Returns once each stopped task's ``finally`` has folded its interrupted
        turn into the Session (and dropped its checkpoint) — the point after
        which the durable transcript matches what the client is looking at.
        Callers that rewrite history must go through here first, or they both
        read a transcript missing its last user turn and get that turn appended
        back underneath them a moment later.
        """
        deadline = time.monotonic() + timeout
        # Re-read ``_draining`` after every wait: nothing stops a client from
        # starting a replacement run (the session is free the moment its
        # predecessor is cancelled) and stopping that one too while we sit
        # here, and its tail can write just as late. Tracked by task so an
        # already-awaited one is never waited on twice — the loop consumes new
        # arrivals rather than spinning on settled ones.
        awaited: set[asyncio.Task[None]] = set()
        while True:
            groups = (
                self._draining.values()
                if session_id is None
                else [self._draining.get(session_id, set())]
            )
            tasks = [
                c.task
                for ctrls in groups
                for c in ctrls
                if c.task is not None and c.task not in awaited
            ]
            if not tasks:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            # asyncio.wait never cancels what it waits on (unlike wait_for), so
            # a timeout here leaves the run winding down instead of killing it.
            _done, pending = await asyncio.wait(tasks, timeout=remaining)
            if pending:
                return False
            awaited.update(tasks)

    def _evict(self, session_id: str, ctrl: RunController) -> None:
        if self._controllers.get(session_id) is ctrl:
            self._controllers.pop(session_id, None)

    def _drained(self, session_id: str, ctrl: RunController) -> None:
        """A stopped run's record is written: it no longer winds down."""
        draining = self._draining.get(session_id)
        if draining is not None:
            draining.discard(ctrl)
            if not draining:
                self._draining.pop(session_id, None)

    def _redeliver_later(self, session_id: str, unread: list[Injected]) -> None:
        from .notify import redeliver

        if self._closing:
            return
        task = asyncio.create_task(redeliver(self.deps, session_id, unread))
        self._redelivering.add(task)
        task.add_done_callback(self._redelivering.discard)

    async def shutdown(self, *, grace: float = 10.0) -> None:
        from .waiting import find_waiting, stop_waiting

        # Before the snapshot below: a delivery would start a run past it.
        self._closing = True
        self._closed.set()
        for task in list(self._redelivering):
            task.cancel()
        await asyncio.gather(*list(self._redelivering), return_exceptions=True)
        ctrls = list(self._controllers.values())
        for c in ctrls:
            if c.pending_approval is not None and not c.is_task:
                # Parked on a card: suspend it, so the card outlives the
                # restart and answering it resumes the run. (A task stops: the
                # run that awaits it ends with this process.)
                self.deps.approvals.suspend_pending(c.session_id)
            else:
                c.cancel_run(user=False)  # cooperative stop; KEEP the checkpoint
        tasks = [c.task for c in ctrls if c.task is not None]
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=grace)
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        # A task already suspended goes the same way: nothing here would
        # resume it after the restart.
        for sid, kept in list(self._kept.items()):
            if kept.is_task and (waiting := await find_waiting(self.deps, sid)):
                with contextlib.suppress(Exception):
                    await stop_waiting(self.deps, waiting)
        # The runs are down: what reports them (a task's end, to the chat
        # that spawned it) writes its report before the store closes.
        if self._reporting:
            await asyncio.wait(list(self._reporting), timeout=grace)


# --------------------------------------------------------------------------- #
# SSE bridge
# --------------------------------------------------------------------------- #


async def forward(
    source: _Attachment | _Subscription,
    *,
    sid: str,
    run_id: str,
) -> AsyncIterator[dict[str, str]]:
    """Stream a subscription (START/resume) or a re-attach to SSE payloads,
    opening with the ``session`` frame that names the chat and the run.

    On client disconnect, sse-starlette cancels this generator → the ``finally``
    unsubscribes (the entire **detach** mechanism); the run is never touched.
    """
    yield frame("session", SessionData(session_id=sid, run_id=run_id))
    if isinstance(source, _Attachment):
        sub = source.subscription
        yield frame(
            "snapshot",
            SnapshotData(
                session_id=sid,
                status=source.status,
                entries=[m.model_dump() for m in source.snapshot],
            ),
        )
        for ev in source.buffered:
            if isinstance(ev, events.ToolCallStarted) and ev.call.id in source.started:
                # Timed as it goes out, after the snapshot: that can take a while.
                elapsed = time.monotonic() - source.started[ev.call.id]
                payload: dict[str, str] | None = tool_call_frame(ev, elapsed)
            else:
                payload = event_to_sse(ev)
            if payload is not None:
                yield payload
    else:
        sub = source
    try:
        async for _seq, ev in sub:
            payload = event_to_sse(ev)
            if payload is not None:
                yield payload
    except _Overflow:
        return  # subscriber fell behind → close the SSE so the client re-attaches
    finally:
        sub.close()
