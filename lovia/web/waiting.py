"""Runs suspended on an approval: what a waiting chat keeps, and how it resumes.

A run whose card nobody answers within ``suspend_after`` stops at the call
(core's :class:`~lovia.exceptions.RunSuspended`). Its checkpoint and the
chat's pointer to it stay; its run record reads ``waiting``, with
``waiting_for`` holding the card (``request``) and the messages the run had
not read yet (``queued``). No controller is live, so it holds no slot.

Everything that would start a run in such a chat comes through here instead
(``RunSupervisor.start`` refuses it with ``run_waiting``): answering the card
resumes the run with that answer, a message resumes it and joins it, a stop
settles it, and a subagent's report waits in its queue.

A run cut off without a card (a turn or budget limit, a model or network
failure, a shutdown) keeps a resumable checkpoint too, with no ``waiting``
record: a person's message to the chat resumes it and joins it
(:func:`resume_interrupted`), never a fresh run beside it. One cut off by a
limit or a failure waits for that message (:func:`interrupted_by`); one cut
off by a shutdown resumes when a page reconnects.

Either way, a message kept for the chat while its run is stopped like this
waits on that run's record (``queued``), not in the Session, where it would
sit above the run's own turns: the run reads it when it starts again, and
it goes with a run that is discarded instead.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable, cast

from ..agent import Agent
from ..approvals import Approval
from ..checkpointer import CheckpointOptions, RunSnapshot
from ..runner import Runner
from ..runtime.loop import pending_tool_calls
from ..runtime.resume import normalize_replayed_entries
from ..session import NOTICE_META_KEY, STATE_META_KEY, TIMING_META_KEY
from ..steering import Injected, InjectedContent
from ..transcript import InputEntry, ToolResultEntry, entry_from_dict
from ..types import JsonObject
from .api.serialization import drop_system_entries
from .errors import WebError
from .run_deps import RunTrigger, build_run_deps
from .sse import RunFinishedData, run_error_data, usage_dict
from .store import ApprovalRow, ChatMeta, RunRow

if TYPE_CHECKING:
    from fastapi import Request

    from .api.deps import RouterDeps
    from .supervisor import RunController

log = logging.getLogger(__name__)

#: Checkpoint statuses a run can resume from.
RESUMABLE = ("interrupted", "running")

#: Who sends the queued messages a run that ends unread does not drop: a
#: report, a background command's exit. Their sender won't send them again;
#: a person's message or a schedule's instruction no guardrail saw is dropped.
KEPT_ORIGINS = ("subagent", "process")

#: A run's ``model`` when its caller names none: the chat's own, read as the
#: run starts. A message that names one runs on it, whatever the chat's saved
#: model is by then.
CHATS_OWN: Any = object()


def model_of_run(model: str | None, meta: ChatMeta | None) -> str | None:
    """The model a run is on: ``model``, unless it is :data:`CHATS_OWN`."""
    if model is CHATS_OWN:
        return meta.model if meta else None
    return model


# The result a stop gives the call its run was suspended on.
_STOPPED = "Not run: the run was stopped while this call waited for approval."


@dataclass(frozen=True)
class Waiting:
    """A chat's suspended run: its record and the checkpoint it resumes from."""

    record: RunRow
    snapshot: RunSnapshot

    @property
    def session_id(self) -> str:
        return cast(str, self.record.session_id)

    @property
    def kind(self) -> str:
        """``approval`` (a card, its ``approval_required`` frame as
        :attr:`request`), ``question`` (an ``ask_human`` question, its call as
        ``{id, name, arguments, question}``) or ``call`` (another tool that
        put its answer off, its call as ``{id, name, arguments}``)."""
        waiting_for = self.record.waiting_for or {}
        return str(waiting_for.get("kind") or "approval")

    @property
    def request(self) -> JsonObject:
        """What the run waits on: see :attr:`kind`."""
        waiting_for = self.record.waiting_for or {}
        return cast(JsonObject, waiting_for.get("request") or {})

    @property
    def question(self) -> str | None:
        """The ``ask_human`` question the run waits on, if that is what it is."""
        question = self.request.get("question") if self.kind == "question" else None
        return question if isinstance(question, str) else None

    @property
    def call_id(self) -> str | None:
        return cast("str | None", self.request.get("id"))

    @property
    def scopes(self) -> list[str]:
        """What "always allow" on the card would remember."""
        return [str(s) for s in cast("list[str]", self.request.get("scopes") or [])]


async def find_waiting(deps: RouterDeps, session_id: str) -> Waiting | None:
    """The chat's run suspended on an approval, if it can still resume.

    A ``waiting`` record whose checkpoint is gone (an edit rewound the chat
    past it, a stop cleared it) has nothing left to resume: it is settled as
    ``cancelled`` here, so it never blocks the chat.
    """
    store = deps.store
    record = await store.waiting_run(session_id)
    if record is None:
        return None
    snapshot = None
    if store.checkpointer is not None and record.waiting_for:
        run_id = await store.get_active_run_id(session_id)
        if run_id and await store.get_active_record_id(session_id, run_id) == record.id:
            snapshot = await store.checkpointer.load(run_id)
    if snapshot is not None and snapshot.status in RESUMABLE:
        return Waiting(record, snapshot)
    await store.finish_run(
        record.id,
        status="cancelled",
        error="its checkpoint is gone",
        usage=record.usage,
    )
    log.info(
        "waiting run %s of session %s had no checkpoint: settled", record.id, session_id
    )
    return None


async def resume_waiting(
    deps: RouterDeps,
    waiting: Waiting,
    *,
    answer: Approval | None = None,
    reply: str | None = None,
    message: InjectedContent | None = None,
    request: Request | None = None,
    model: str | None = CHATS_OWN,
) -> RunController | None:
    """Resume ``waiting`` now, with no subscriber (a page attaches with
    reconnect): ``answer`` settles its approval card, ``reply`` answers its
    ``ask_human`` question, ``message`` joins what it reads next, on
    ``model``. None when another request took the run first (it is live
    then, or stopped)."""
    store, sid = deps.store, waiting.session_id
    await _wound_down(deps, sid)
    claimed = await store.claim_waiting(waiting.record.id)
    if claimed is None:
        return None
    try:
        # The agent the run was handed, when this process suspended it (a
        # subagent task's is an unregistered clone); else the run's agent by
        # the registry key its record keeps.
        kept = deps.supervisor.kept(sid)
        name = waiting.record.agent or waiting.snapshot.agent_name
        agent = kept.agent if kept is not None else deps.agents.get(name)
        if agent is None:
            raise WebError(
                409,
                "agent_unregistered",
                f"agent {name!r} is no longer served",
                hint="serve it again to resume this run, or stop the run",
            )
        meta = await store.get(sid)
        binding = deps.chat_binding(agent, meta)
        client = await store.get_active_context(sid) or {}
        run_deps = await build_run_deps(
            deps.run_deps,
            RunTrigger(
                session_id=sid,
                # On the run's model, as the run will be (``api/chat.py``).
                agent=deps.on_chat_model(
                    deps.at_root(agent, binding), model_of_run(model, meta)
                ),
                source="user",
                request=request,
                client_context=client,
                resumed=True,
            ),
        )
        # After what was queued with the card: the run takes that off its
        # record as it starts (``RunController._run``).
        inbox = [] if message is None else [Injected(message, "user", uuid.uuid4().hex)]
        answers = {waiting.call_id: answer} if answer and waiting.call_id else {}
        ctrl = await deps.supervisor.start_resume(
            session_id=sid,
            agent=agent,
            snapshot=waiting.snapshot,
            client=client,
            run_deps=run_deps,
            answers=answers,
            inbox=inbox,
            # A task's mailbox is shared with the run that spawned it.
            mailbox=kept.mailbox if kept is not None else None,
            source=kept.source if kept is not None else waiting.record.source,
            autostart=True,
            fresh_allowance=message is not None,
            model=model,
        )
        if reply is not None and waiting.question is not None and deps.questions:
            # Set before the task first runs (no await since it was begun):
            # the resumed run asks the question again, and is answered.
            # The resumed run keeps the snapshot's run_id: only it is answered.
            deps.questions.preanswer(waiting.snapshot.run_id, waiting.question, reply)
        return ctrl
    except BaseException:
        # Nothing resumed: the run waits on, as it was.
        await store.unclaim_waiting(waiting.record.id, claimed)
        raise


# Cut off by a stop, a shutdown or a lost process: a reconnect resumes these.
_RECONNECTABLE = ("RunCancelled", "CancelledError", "RunSuspended")


def interrupted_by(snapshot: RunSnapshot) -> str | None:
    """Why ``snapshot``'s run stopped, when it waits for a person's message to
    go on: ``max_turns``, ``budget``, or ``error`` (a model or network
    failure). Opening the chat doesn't resume these — it would hit the limit
    again at once, or spend without being asked. None for a run a reconnect
    resumes (a shutdown, a lost process)."""
    kind = (snapshot.error or {}).get("type")
    if kind is None or kind in _RECONNECTABLE:
        return None
    return {"MaxTurnsExceeded": "max_turns", "BudgetExceeded": "budget"}.get(
        str(kind), "error"
    )


@dataclass(frozen=True)
class Interrupted:
    """A chat's interrupted run: the checkpoint it resumes from, and the
    registry key of the agent it started on."""

    snapshot: RunSnapshot
    agent: str


async def find_interrupted(deps: RouterDeps, session_id: str) -> Interrupted | None:
    """The chat's interrupted run, when a message may resume it: a resumable
    checkpoint the chat points at, with no live run and no card (see
    :func:`find_waiting`), whose agent is still served."""
    store = deps.store
    if store.checkpointer is None or deps.supervisor.get(session_id) is not None:
        return None
    # A run stopped a moment ago retires its pointer once saved.
    await deps.supervisor.settle(session_id)
    run_id = await store.get_active_run_id(session_id)
    if run_id is None:
        return None
    snapshot = await store.checkpointer.load(run_id)
    if snapshot is None or snapshot.status not in RESUMABLE:
        return None
    name = await run_agent(deps, session_id, snapshot)
    return Interrupted(snapshot, name) if name in deps.agents else None


async def run_agent(deps: RouterDeps, session_id: str, snapshot: RunSnapshot) -> str:
    """The registry key of the agent the chat's checkpointed run started on.

    The snapshot names the agent by its own name, which may differ from the
    key it is served under (and be another served agent's key); the run's
    record keeps the key. A checkpoint with no record goes by its name."""
    store = deps.store
    record_id = await store.get_active_record_id(session_id, snapshot.run_id)
    records = await store.list_runs(run_id=record_id, limit=1)
    return (records[0].agent if records else None) or snapshot.agent_name


async def resume_interrupted(
    deps: RouterDeps,
    sid: str,
    interrupted: Interrupted,
    *,
    message: InjectedContent,
    request: Request | None = None,
    await_approvals: bool = True,
    origin: str = "user",
    source: str = "user",
    token: str | None = None,
    model: str | None = CHATS_OWN,
) -> RunController | None:
    """Resume chat ``sid``'s interrupted run (from :func:`find_interrupted`)
    now, with ``message`` read at its next turn and its limits counted afresh
    from where it stopped; with no subscriber (the caller attaches). None
    when it is no longer there to resume (another request resumed or cleared
    it meanwhile). ``origin`` says who wrote the message (a task's report:
    ``"subagent"``), ``source`` what started the run, for the run_deps hook;
    ``token`` names the message in the run's mailbox; ``model`` the one the
    run is on."""
    store = deps.store
    assert store.checkpointer is not None  # find_interrupted found one
    snapshot = interrupted.snapshot
    agent = deps.agents[interrupted.agent]
    # Checked like a fresh turn: a chat whose directory this server no longer
    # allows is refused, not resumed elsewhere.
    meta = await store.get(sid)
    binding = deps.chat_binding(agent, meta)
    # The run's own client context (a checkpoint keeps none).
    client = await store.get_active_context(sid) or {}
    run_deps = await build_run_deps(
        deps.run_deps,
        RunTrigger(
            session_id=sid,
            agent=deps.on_chat_model(
                deps.at_root(agent, binding), model_of_run(model, meta)
            ),
            source=source,
            request=request,
            client_context=client,
            resumed=True,
        ),
    )
    # Registered through the delete gate (the hook ran outside it): a chat
    # being deleted gets no run it would miss.
    async with deps._chat_alive(sid) as alive:
        if not alive:
            return None
        # The hook may have let another request resume (or clear) it meanwhile,
        # even to its end: resume only what the chat still points at, read afresh.
        if await store.get_active_run_id(sid) != snapshot.run_id:
            return None
        current = await store.checkpointer.load(snapshot.run_id)
        if current is None or current.status not in RESUMABLE:
            return None
        # ...or resumed and suspended on a card since, under the same
        # checkpoint: what is queued for that card must not be bypassed.
        if await find_waiting(deps, sid) is not None:
            return None
        # ...or resumed and cut off by a limit since: only a person's message
        # lifts one (the caller's, a report's, waits with the run).
        if origin != "user" and interrupted_by(current) in ("max_turns", "budget"):
            return None
        return await deps.supervisor.start_resume(
            session_id=sid,
            agent=agent,
            snapshot=current,
            client=client,
            run_deps=run_deps,
            inbox=[Injected(message, origin, token or uuid.uuid4().hex)],
            source=source,
            autostart=True,
            await_approvals=await_approvals,
            fresh_allowance=True,
            model=model,
        )


async def stop_waiting(deps: RouterDeps, waiting: Waiting) -> bool:
    """Stop a suspended run the way a stop ends a live one: the chat keeps
    what it showed, its card's call is recorded as not run, and the
    checkpoint goes. False when another request took the run first."""
    store, session, sid = deps.store, deps.session, waiting.session_id
    await _wound_down(deps, sid)
    claimed = await store.claim_waiting(waiting.record.id)
    if claimed is None:
        return False
    snapshot = waiting.snapshot
    entries = drop_system_entries(list(snapshot.entries))
    entries += [
        ToolResultEntry(call_id=call.id, output=_STOPPED, is_error=True)
        for call in pending_tool_calls(entries)
    ]
    # A report (or a background command's exit) it had not read yet stays in
    # the chat, as one that arrives after a stop does: read with the user's
    # next message. Nothing else queued does — a message of the user's, a
    # schedule's instruction: no input guardrail saw it, and from the Session
    # the next run would read it unasked. (A record from before origins names
    # none, and is kept as then.)
    queued = cast("list[dict[str, Any]]", claimed.get("queued") or [])
    entries += [
        e
        for e in map(entry_from_dict, queued)
        if isinstance(e, InputEntry) and (e.origin is None or e.origin in KEPT_ORIGINS)
    ]
    try:
        if session is not None and entries:
            await session.append(
                sid,
                normalize_replayed_entries(entries),
                run_id=snapshot.run_id,
                meta=_segment_meta(snapshot) or None,
            )
    except BaseException:
        # Nothing saved: the run waits on, as it was.
        await store.unclaim_waiting(waiting.record.id, claimed)
        raise
    # The chat holds the run now, so it is over whatever fails from here.
    try:
        if store.checkpointer is not None:
            await store.checkpointer.delete(snapshot.run_id)
            await store.clear_active_run_id(sid, expected=snapshot.run_id)
    finally:
        await store.finish_run(
            waiting.record.id,
            status="cancelled",
            error="cancelled",
            usage=waiting.record.usage,
        )
        # After the record says so: a follower woken here reads "cancelled".
        deps.supervisor.forget(sid)
    if waiting.kind == "approval" and waiting.call_id:
        # Its card was stopped, as a live run's is.
        req = waiting.request
        try:
            await store.record_approval(
                sid,
                ApprovalRow(
                    call_id=waiting.call_id,
                    name=str(req.get("name") or ""),
                    arguments=cast("str | None", req.get("arguments")),
                    outcome="cancel",
                    cause="cancel",
                    reason="",
                    scopes=tuple(waiting.scopes),
                    decided_at=time.time(),
                ),
            )
        except Exception as exc:  # noqa: BLE001 — a badge lost on reload, not the stop
            log.warning("approval outcome not kept for %s: %s", sid, exc)
    log.info("run stop requested: session=%s (a stop while it waited on approval)", sid)
    meta = await store.get(sid)
    if meta is not None and meta.parent_id:
        # A task's commands end with its run, as when a live one ends.
        try:
            await deps.processes.stop_running(sid)
        except Exception as exc:  # noqa: BLE001 — the stop itself has landed
            log.warning("stopping %s's commands failed: %r", sid, exc)
    deps.emit(
        "run_finished",
        RunFinishedData(
            session_id=sid,
            run_id=waiting.record.id,
            status="cancelled",
            error=run_error_data("cancelled", None, "cancelled"),
            source=waiting.record.source,
        ),
    )
    return True


_LOST = "Interrupted: the server went down before this tool returned; its outcome is unknown."


async def settle_leftovers(deps: RouterDeps) -> None:
    """Settle the runs a dead process left behind. Call once at startup,
    after ``sweep_stale_runs``.

    * A run that completed but died before its Session append: its result is
      saved into its chat, in any chat. Its checkpoint is the only copy, and
      every later path that meets a completed checkpoint just drops it.
    * A subagent task chat's unfinished run: folded into the chat as it
      stands. It is nobody's to resume: the run that awaited it went with the
      process, and its chat takes no message. A live process settles one as
      it ends (the supervisor's ``finally``); this is for the ones a kill
      left. The chat keeps what was done, and a follow-up from its parent
      goes on from it.

    An ordinary chat's unfinished run is left as it is: its person continues
    it (a reconnect, or their next message).
    """
    store, session = deps.store, deps.session
    if store.checkpointer is None:
        return
    for sid, run_id, task in await store.run_pointers():
        try:
            snapshot = await store.checkpointer.load(run_id)
            if (
                session is not None
                and snapshot is not None
                and snapshot.status == "completed"
            ):
                # The core's replay of a completed run saves it (once,
                # whatever was saved) and drops the checkpoint. The agent
                # only names the run; a replay calls no model.
                record = await store.get_active_record_id(sid, run_id)
                await Runner.run(
                    Agent(name=snapshot.agent_name),
                    "",
                    session=session,
                    session_id=sid,
                    checkpoint=CheckpointOptions(
                        checkpointer=store.checkpointer,
                        run_id=run_id,
                        delete_on_success=True,
                    ),
                )
                # ``sweep_stale_runs`` called it interrupted. Its spend was
                # never written (a record gets it as it ends): the checkpoint
                # kept it.
                spent = snapshot.usage
                await store.finish_run(
                    record,
                    status="completed",
                    usage=usage_dict(spent) if spent.total_tokens else None,
                )
            elif not task and snapshot is not None:
                continue
            elif (
                session is not None
                and snapshot is not None
                and snapshot.status in RESUMABLE
            ):
                entries = drop_system_entries(list(snapshot.entries))
                entries += [
                    ToolResultEntry(call_id=call.id, output=_LOST, is_error=True)
                    for call in pending_tool_calls(entries)
                ]
                if entries:
                    await session.append(
                        sid,
                        normalize_replayed_entries(entries),
                        run_id=snapshot.run_id,
                        meta=_segment_meta(snapshot) or None,
                    )
            if snapshot is not None:
                await store.checkpointer.delete(run_id)
            await store.clear_active_run_id(sid, expected=run_id)
        except Exception:  # noqa: BLE001 — one chat's leftover must not stop startup
            log.warning("settling chat %s's leftover run failed", sid, exc_info=True)


def _segment_meta(snapshot: RunSnapshot) -> JsonObject:
    """What a Session segment keeps of the run ``snapshot`` held, ended now."""
    meta: JsonObject = {}
    if snapshot.started_at is not None:
        meta[TIMING_META_KEY] = {
            "started_at": snapshot.started_at,
            "finished_at": time.time(),
        }
    if snapshot.context_state:
        meta[STATE_META_KEY] = snapshot.context_state
    if snapshot.context_notices:
        meta[NOTICE_META_KEY] = snapshot.context_notices
    return meta


def queued_messages(queued: Iterable[JsonObject]) -> list[Injected]:
    """The messages that waited on a stopped run's record, oldest first: back
    as a mailbox holds them. A record from before origins and tokens names
    neither; such a message is shown as the user's, as it was then."""
    out: list[Injected] = []
    for raw in cast("Iterable[dict[str, Any]]", queued):
        entry = cast(InputEntry, entry_from_dict(raw))
        token = raw.get("token") or uuid.uuid4().hex
        out.append(Injected(entry.content, entry.origin or "user", token))
    return out


async def _wound_down(deps: RouterDeps, session_id: str) -> None:
    """Let the run that just suspended leave the registry. Its record reads
    ``waiting`` a moment before it does (so no fresh start slips in), and a
    resume can't register beside it — nor may a stop race its last writes."""
    live = deps.supervisor.get(session_id)
    if live is not None and live.task is not None and not live.task.done():
        await asyncio.wait([live.task])
