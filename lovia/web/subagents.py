"""Web delivery for background subagents: inject-or-start into the parent chat.

The core :class:`~lovia.plugins.Subagents` default is **bounded** — children
never outlive their run. A chat UI usually wants the detached experience
instead: the model answers now, and a subagent's report lands in the
conversation whenever it is ready. :func:`wire_subagents` flips every served
``Subagents`` plugin still on the core default (``deliver=None``) into
detached mode, with a deliver that routes each report to its parent session
the same way the scheduler routes a fire (see ``Scheduler._fire``):

* the session has a live supervised run → inject into its mailbox (the next
  turn sees it; the supervisor's auto-chain covers a run that is just
  finishing);
* no live run, and the chat's last run was stopped → keep the report in the
  chat as a message, starting nothing: the user said stop, so the model reads
  it with their next message (``session_appended`` tells open pages);
* no live run otherwise → start a clientless supervised run with the report as its
  input (recorded under source ``subagent-report:<task id>``, distinct from
  the child task run's ``subagent:<session>``), so the model reacts to the
  report and the exchange persists in the transcript;
* the concurrency cap (or a lost start race) → retry with backoff, then drop
  with a warning.

Attaching the plugin stays the user's explicit choice; *adapting* an
attached plugin to the serving context is automatic — ``create_app`` wires
any served ``Subagents`` still on core defaults (opt out with
``create_app(..., wire_subagents=False)``). Wired children keep running
after their spawning run ends and after a user stop of the parent (the
model can still ``cancel_subagent`` them; the task's own stop button works
too). Deleting the parent chat stops its tasks and deletes them with it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from ..agent import Agent
from ..exceptions import RunCancelled
from ..handoff import Handoff
from ..messages import user
from ..plugins.subagents import (
    ChildSpec,
    DeliverFn,
    RunChildFn,
    SubagentReport,
    Subagents,
)
from .errors import WebError
from ..workspace.remote import RemoteWorkspace
from ..workspace.workspace import WorkspaceSessionBinding
from .workspaces import workspace_config
from .run_deps import RunTrigger, build_run_deps
from .sse import SessionAppendedData, SessionCreatedData
from ..transcript import InputEntry, entry_to_dict
from .waiting import find_interrupted, find_waiting, resume_interrupted, stop_waiting

if TYPE_CHECKING:
    from ..runtime.result import RunResult
    from .api.deps import RouterDeps

log = logging.getLogger(__name__)

# Backoff between delivery attempts when the supervisor is at its concurrency
# cap (or a start race was lost). Long enough for a slot to free up, short
# enough that a report still lands while the user is around.
_RETRY_DELAYS = (0.0, 2.0, 5.0, 15.0, 30.0)


def _report_entry(report: SubagentReport) -> InputEntry:
    return InputEntry(role="user", content=report.text, origin="subagent")


def subagent_deliver(deps: "RouterDeps") -> DeliverFn:
    """Build the inject-or-start :data:`~lovia.plugins.DeliverFn` for ``deps``."""

    async def deliver(report: SubagentReport) -> None:
        sid = report.session_id
        if sid is None:
            log.info("subagent %s: no session to deliver to; dropped", report.id)
            return
        for delay in _RETRY_DELAYS:
            if delay:
                await asyncio.sleep(delay)
            live = deps.supervisor.get(sid)
            if live is not None:
                live.inject(report.text, origin="subagent")
                log.info(
                    "subagent %s: report injected into session %s's live run "
                    "(visible at its next turn)",
                    report.id,
                    sid,
                )
                return
            row = await deps.store.get(sid)
            if row is None:
                log.info(
                    "subagent %s: session %s is gone; report dropped",
                    report.id,
                    sid,
                )
                return
            if await _stopped(deps, sid):
                await _hold(deps, report, sid)
                return
            if (waiting := await find_waiting(deps, sid)) is not None:
                # The chat's run is suspended on a card: the report waits with
                # it and is read once the card is answered. A fresh run would
                # take the suspended one's place, and a resume would only
                # suspend again: the card is the user's to answer.
                entry = entry_to_dict(_report_entry(report))
                if await deps.store.queue_for_waiting(waiting.record.id, entry):
                    log.info(
                        "subagent %s: report queued for session %s's waiting run",
                        report.id,
                        sid,
                    )
                    return
                continue  # resumed meanwhile: the next attempt injects into it
            source = f"subagent-report:{report.id}"
            if (interrupted := await find_interrupted(deps, sid)) is not None:
                # The chat's run was cut off and nobody has continued it: the
                # report continues it, as a person's message would. A fresh
                # run would orphan its work (it lives in its checkpoint).
                last = (await deps.store.latest_runs([sid])).get(sid)
                if last is not None and last.status == "running":
                    # Not cut off: suspended on a card that a request has just
                    # claimed and is about to resume (its record reads
                    # "running", no run registered yet). The answer and what
                    # was queued with the card go first: try again then.
                    continue
                try:
                    resumed = await resume_interrupted(
                        deps,
                        sid,
                        interrupted,
                        message=report.text,
                        origin="subagent",
                        source=source,
                    )
                except WebError as exc:
                    # Taken by another run meanwhile (the next attempt injects
                    # into it), or at the run cap: try again, as a start does.
                    if exc.code in ("run_active", "too_many_runs"):
                        continue
                    log.warning(
                        "subagent %s: could not continue session %s's run (%s); "
                        "report dropped",
                        report.id,
                        sid,
                        exc.detail,
                    )
                    return
                except Exception as exc:  # the run_deps hook refused it
                    log.warning(
                        "subagent %s: could not continue session %s's run (%s); "
                        "report dropped",
                        report.id,
                        sid,
                        exc,
                    )
                    return
                if resumed is not None:
                    log.info(
                        "subagent %s: report continues session %s's interrupted run",
                        report.id,
                        sid,
                    )
                    return
                continue  # resumed or cleared meanwhile: try again
            try:
                agent = deps.pick(deps.agent_of(row))
            except WebError:
                log.warning(
                    "subagent %s: no agent is served anymore; report dropped",
                    report.id,
                )
                return
            # The chat's own directory, checked before the hook sees it.
            try:
                binding = deps.chat_binding(agent, row)
            except WebError as exc:
                log.warning(
                    "subagent %s: session %s's directory is refused (%s); "
                    "report dropped",
                    report.id,
                    sid,
                    exc.detail,
                )
                return
            # The chat's own context: this run continues it.
            client = deps.supervisor.last_client.get(sid)
            try:
                run_deps = await build_run_deps(
                    deps.run_deps,
                    RunTrigger(
                        session_id=sid,
                        agent=deps.at_root(agent, binding),
                        source=source,
                        client_context=client or {},
                    ),
                )
            except Exception as exc:
                log.warning(
                    "subagent %s: run_deps refused the report run (%s); report dropped",
                    report.id,
                    exc,
                )
                return
            try:
                # While run_deps ran, the chat may have been deleted, or the
                # user may have started a run in it and stopped it.
                async with deps._chat_alive(sid) as alive:
                    if not alive:
                        log.info(
                            "subagent %s: session %s is gone; report dropped",
                            report.id,
                            sid,
                        )
                        return
                    held = await _stopped(deps, sid)
                    if not held:
                        await deps.supervisor.start(
                            session_id=sid,
                            agent=agent,
                            input=[user(report.text, origin="subagent")],
                            is_new=False,
                            title_message=None,
                            autostart=True,  # clientless: consume it unattended
                            source=source,
                            client=client,
                            run_deps=run_deps,
                        )
                if held:  # outside the block: _hold takes the chat itself
                    await _hold(deps, report, sid)
                    return
                log.info(
                    "subagent %s: report delivered to idle session %s via a new run",
                    report.id,
                    sid,
                )
                return
            except WebError as exc:
                # run_active: another run claimed the session between get() and
                # start() — the next attempt injects into it. too_many_runs: at
                # the concurrency cap — wait for a slot. run_waiting: suspended
                # on a card meanwhile — the next attempt queues for it.
                # run_interrupted: cut off meanwhile — the next one continues it.
                if exc.code not in (
                    "run_active",
                    "too_many_runs",
                    "run_waiting",
                    "run_interrupted",
                ):
                    raise
        log.warning(
            "subagent %s: could not deliver to session %s "
            "(supervisor busy); report dropped",
            report.id,
            sid,
        )

    return deliver


async def _stopped(deps: "RouterDeps", sid: str) -> bool:
    """Whether the chat's last run was stopped: one still winding down (its
    record reads "cancelled" only once it has), or the newest record says so."""
    if deps.supervisor.stopping(sid):
        return True
    last = (await deps.store.latest_runs([sid])).get(sid)
    return last is not None and last.status == "cancelled"


async def _hold(deps: "RouterDeps", report: SubagentReport, sid: str) -> None:
    """The chat's last run was stopped: the user said stop, so the report
    starts nothing. It is kept in the chat as a message — shown now, read by
    the model with the user's next one."""
    # After the stopped run's own save, or the report would sit above the
    # turns it stopped in.
    await deps.supervisor.settle(sid)
    async with deps._chat_alive(sid) as alive:
        if not alive:
            log.info("subagent %s: session %s is gone; report dropped", report.id, sid)
            return
        if (live := deps.supervisor.get(sid)) is not None:
            # The user spoke again in the meantime: that run reads it.
            live.inject(report.text, origin="subagent")
            return
        await deps.session.append(sid, [_report_entry(report)])
    deps.emit("session_appended", SessionAppendedData(session_id=sid))
    log.info(
        "subagent %s: session %s was stopped; report kept for its next message",
        report.id,
        sid,
    )


def subagent_runner(deps: "RouterDeps") -> RunChildFn:
    """Build the supervised :data:`~lovia.plugins.RunChildFn` for ``deps``.

    Each spawn becomes a **clientless supervised run in its own task
    session** (``parent_id`` = the spawning chat), so the child streams over
    the ordinary session SSE, shows up in the UI's Tasks group, can be
    stopped there, and leaves a run record + transcript behind. The child's
    outcome is read off the controller (``final_status``/``final_output``)
    once its task finishes.

    Cancellation bridges both ways: the UI's stop button cancels the
    supervised run (→ :class:`~lovia.exceptions.RunCancelled` here → no
    report), and a ``cancel_subagent`` call trips ``spec.token``, which a
    small watcher translates into ``supervisor.cancel`` — going through the
    supervisor keeps its terminal bookkeeping (partial persist, checkpoint
    drop, "cancelled" record) intact, which a raw shared token would bypass.
    """

    async def run_child(spec: ChildSpec) -> "RunResult":
        from ..runtime.result import RunResult
        from .titles import provisional_title

        # The spawning run's permissions, read before anything awaits: a stop
        # in the meantime would take the run — and its snapshot — away.
        spawned_by = deps.run_snapshot(spec.parent_session_id)

        child_sid = uuid.uuid4().hex
        # The registry key the task chat speaks afterwards. The child agent
        # itself is unregistered (often a clone), so record the parent chat's
        # agent — a follow-up message in the finished task then runs the
        # served agent closest to it.
        agent_key: str | None = None
        # The task works in the directory and under the permissions of the
        # run that spawned it — its binding, not the chat's stored mode, which
        # may hold a switch that run could not take.
        row = (
            await deps.store.get(spec.parent_session_id)
            if spec.parent_session_id is not None
            else None
        )
        if row is not None:
            agent_key = row.agent
        inherited = deps.inherited(spawned_by, row)
        child = spec.agent
        if deps.workspace_switch is not None:
            # A self-cloned child carries the parent chat's session
            # binding. With per-chat modes that session's policy changes
            # when the parent switches, so the task gets a session of its
            # own, judged by the spawning run's permissions throughout.
            ws = child.workspace
            if isinstance(ws, WorkspaceSessionBinding):
                ws = ws.workspace
                child = child.clone(workspace=ws)
            if isinstance(ws, RemoteWorkspace):
                # … and when that chat is on a remote host, the remote
                # workspace the run was given. A chat's place and mode are
                # worked out from the agent's own local workspace (the task
                # run gets the remote one built again), so put that back.
                own = workspace_config(deps.agents.get(agent_key or "") or child)
                if own is not None:
                    child = child.clone(workspace=own)
        # Checked before the hook sees where the task works.
        binding = deps.new_chat_binding(child, inherited.mode, inherited.root)
        # A task works for the chat that spawned it, so in its context. The
        # run_deps hook decides before the task chat exists: a refusal
        # fails the spawn and leaves nothing behind.
        client = (
            deps.supervisor.last_client.get(spec.parent_session_id)
            if spec.parent_session_id
            else None
        )
        run_deps = await build_run_deps(
            deps.run_deps,
            RunTrigger(
                session_id=child_sid,
                agent=deps.at_root(child, binding),
                source=f"subagent:{child_sid}",
                client_context=client or {},
            ),
        )
        # The parent chat may have been deleted while run_deps ran.
        parent = spec.parent_session_id
        gate: contextlib.AbstractAsyncContextManager[bool] = (
            deps._chat_alive(parent) if parent else contextlib.nullcontext(True)
        )
        async with gate as alive:
            if not alive:
                raise RunCancelled("the chat that spawned this task was deleted")
            await deps.store.upsert(
                child_sid,
                agent=agent_key,
                # Not its task id (t1): the user never names a task so.
                title=provisional_title(spec.prompt),
                parent_id=parent,
                spawn_id=spec.spawn_id,
                workspace_root=binding.root,
                workspace_mode=binding.mode,
                # The plugin's own limits, for every leg the task runs.
                max_turns=spec.max_turns,
                budget=spec.budget,
            )
            if parent is not None:
                # A switch of the parent's mode reaches the tasks it lists;
                # one made while this task was being set up missed it. Read
                # by the same rule again now the row exists — a later switch
                # lists the task — and before the task runs: a call it has
                # already parked for approval would not be judged again. Under
                # the cascade's lock, so a switch can't land between the read
                # and the write.
                async with deps._mode_lock:
                    snapshot = deps.run_snapshot(parent)
                    meta = await deps.store.get(parent)
                    mode = deps.inherited(snapshot, meta).mode
                    if mode != binding.mode:
                        await deps.store.set_workspace_mode(child_sid, mode)
            try:
                ctrl = await deps.supervisor.start(
                    session_id=child_sid,
                    agent=child,
                    input=[user(spec.prompt, origin="agent")],
                    is_new=False,  # no title generation for task sessions
                    title_message=None,
                    autostart=True,
                    source=f"subagent:{child_sid}",
                    # The parent's send_to_subagent pushes into this same
                    # channel, joining whatever the task chat's own /inject sends.
                    mailbox=spec.mailbox,
                    client=client,
                    run_deps=run_deps,
                )
            except WebError as exc:
                # No-op for today's 409/429 (both raise before the workspace
                # binding), but keeps "delete session ⇒ close its workspace"
                # airtight if start()'s failure points ever move.
                await deps.workspaces.close(child_sid, keep_records=False)
                await deps.store.delete(child_sid)
                if exc.code == "too_many_runs":
                    raise RuntimeError(
                        "the server is at its concurrent-run limit; "
                        "wait for other work to finish and spawn again"
                    ) from exc
                raise
        assert ctrl.task is not None  # autostart began it
        log.info(
            "subagent %s: task session %s started (agent=%s, parent=%s)",
            spec.id,
            child_sid,
            spec.agent.name,
            spec.parent_session_id,
        )
        deps.emit(
            "session_created",
            SessionCreatedData(
                session_id=child_sid,
                agent=agent_key,
                title=provisional_title(spec.prompt),
            ),
        )

        async def watch_token() -> None:
            while not spec.token.is_cancelled:
                await asyncio.sleep(0.3)
            # Say who stopped it — the token's own reason ("cancelled by the
            # parent agent"), never the default user stop: no one clicked.
            if deps.supervisor.cancel(
                child_sid, reason=spec.token.reason or "cancelled by its parent run"
            ):
                return
            # Suspended on a card: no run to cancel, so stop the waiting one.
            if (waiting := await find_waiting(deps, child_sid)) is not None:
                await stop_waiting(deps, waiting)

        watcher = asyncio.create_task(watch_token())
        try:
            # Across suspensions: a card nobody answered in time suspends the
            # task, and answering it (in its chat, or in the tray of the chat
            # that spawned it) resumes it under a new controller.
            final = await deps.supervisor.follow(child_sid, ctrl)
        finally:
            # Cancel *and* join (the Scheduler.stop() idiom) so no pending
            # watcher outlives run_child.
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher
        log.info(
            "subagent %s: task session %s ended: %s",
            spec.id,
            child_sid,
            final.final_status if final is not None else "stopped while waiting",
        )
        if final is None:
            raise RunCancelled("subagent stopped")
        ctrl = final
        if ctrl.final_status == "completed":
            return RunResult(
                output=ctrl.final_output,
                entries=[],
                final_agent=spec.agent,
                usage=ctrl.usage,
                turns=ctrl.turns,
            )
        if ctrl.final_status == "cancelled":
            raise RunCancelled("subagent stopped")
        raise RuntimeError(ctrl.final_error or "subagent run did not complete")

    return run_child


def _wire(deps: "RouterDeps") -> int:
    """Adapt served ``Subagents`` plugins to this app; returns how many.

    A plugin still entirely on core defaults (``deliver`` **and**
    ``run_child`` both ``None``) gets the pair set together: supervised
    children + inject-or-start delivery. A plugin with either seam already
    set is considered hand-wired and left untouched.
    """
    deliver = subagent_deliver(deps)
    run_child = subagent_runner(deps)
    wired: set[int] = set()
    for agent in _reachable(deps.agents.values()):
        for plugin in agent.plugins:
            if (
                isinstance(plugin, Subagents)
                and plugin.deliver is None
                and plugin.run_child is None
                and id(plugin) not in wired
            ):
                plugin.deliver = deliver
                plugin.run_child = run_child
                wired.add(id(plugin))
    return len(wired)


def _reachable(roots: "Iterable[Agent[Any]]") -> list["Agent[Any]"]:
    """Every agent a served agent's run can reach: itself, its handoff
    targets, and its Subagents' children — transitively.

    A Subagents plugin on any of them would otherwise spawn through the
    core's in-process path, outside this app: its tasks would neither show
    in the UI nor run under the chat's permission mode.
    """
    seen: dict[int, Agent[Any]] = {}
    stack = list(roots)
    while stack:
        agent = stack.pop()
        if id(agent) in seen:
            continue
        seen[id(agent)] = agent
        for h in agent.handoffs:
            stack.append(h.target if isinstance(h, Handoff) else h)
        for plugin in agent.plugins:
            if isinstance(plugin, Subagents):
                stack.extend(plugin._catalog.values())
    return list(seen.values())


def wire_subagents(deps: "RouterDeps") -> int:
    """Adapt served ``Subagents`` plugins to web semantics; returns how many.

    ``create_app`` calls this automatically (disable with
    ``create_app(..., wire_subagents=False)``); the helper exists for apps
    that mount :func:`~lovia.web.build_api_router` into their own FastAPI
    app, passing the same :class:`~lovia.web.RouterDeps`. See
    :func:`subagent_runner` and :func:`subagent_deliver` for what the wiring
    does.
    """
    return _wire(deps)


__all__ = ["subagent_deliver", "subagent_runner", "wire_subagents"]
