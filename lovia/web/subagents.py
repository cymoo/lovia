"""Web delivery for background subagents: inject-or-start into the parent chat.

The core :class:`~lovia.plugins.Subagents` default is **bounded** — children
never outlive their run. A chat UI usually wants the detached experience
instead: the model answers now, and a subagent's report lands in the
conversation whenever it is ready. :func:`wire_subagents` flips every served
``Subagents`` plugin still on the core default (``deliver=None``) into
detached mode, with a deliver that hands each report to its parent chat
through :func:`~lovia.web.notify.notify_chat`: injected into a live run,
kept in a stopped chat, queued with a suspended one, continuing a cut-off one,
or starting a run in an idle one (recorded under source
``subagent-report:<task id>``, distinct from the child task run's
``subagent:<session>``, or ``subagent:<session>:fork`` for a fork's). A
running child's ``send_to_parent`` message goes the same way, under
``subagent-message:<task id>``.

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
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from ..agent import Agent
from ..approvals import Verdict
from ..exceptions import RunCancelled
from ..messages import ToolCall, user
from ..plugins import Memory
from ..plugins.subagents import (
    ChildSpec,
    DeliverFn,
    RunChildFn,
    SubagentMessage,
    SubagentReport,
    Subagents,
    _FORK_HEAD,
    _forked,
    _with_parent_tool,
)
from ..run_context import RunContext
from ..session import STATE_META_KEY
from .errors import WebError
from ..workspace import workspace_of
from ..workspace.remote import RemoteWorkspace
from ..workspace.workspace import WorkspaceSessionBinding, with_workspace
from .workspaces import workspace_config
from .notify import notify_chat
from .run_deps import RunTrigger, build_run_deps
from .scheduling import Scheduling
from .sse import SessionCreatedData
from .waiting import find_waiting, stop_waiting

if TYPE_CHECKING:
    from ..runtime.result import RunResult
    from .api.deps import RouterDeps
    from .store import ChatMeta

log = logging.getLogger(__name__)


def subagent_deliver(deps: "RouterDeps") -> DeliverFn:
    """Build the inject-or-start :data:`~lovia.plugins.subagents.DeliverFn` for ``deps``."""

    async def deliver(item: SubagentReport | SubagentMessage) -> None:
        sid = item.session_id
        if sid is None:
            log.info("subagent %s: no session to deliver to; dropped", item.id)
            return
        kind = "report" if isinstance(item, SubagentReport) else "message"
        delivered = await notify_chat(
            deps,
            sid,
            item.text,
            origin="subagent",
            source=f"subagent-{kind}:{item.id}",
        )
        if not delivered and kind == "message":
            # The task is still running and can say it in its report.
            raise RuntimeError("the chat that spawned you is gone")

    return deliver


# Why a follow-up could not go on in a task's chat: a run of its is going, or
# waits on a card that is the user's to answer. The parent can't see either,
# and waiting and sending again is a guess, so the text names what it can do
# instead. (A run that was cut off holds nothing: the supervisor settles it
# into the chat as it ends, and the follow-up goes on from there.)
_TASK_CHAT_BUSY = (
    "its chat has unfinished work (a run going, or one waiting on the user's "
    "approval or answer). Don't send again: spawn a new subagent with "
    "everything it needs, or tell the user"
)


async def _task_chat(deps: "RouterDeps", spec: ChildSpec) -> "ChatMeta":
    """The task chat a follow-up goes on in: the parent's task of this spawn."""
    if spec.parent_session_id is not None:
        for row in await deps.store.list_children(spec.parent_session_id):
            if row.origin_ref == spec.spawn_id:
                return row
    raise RuntimeError("its task chat is gone; spawn a new subagent")


# What a fork may not call on top of what the core refuses it (the Subagents
# tools): what default_app's fresh child is built without.
# start_session above all: it would open a chat with no limits at all.
_FORK_DENIED = frozenset(
    {
        "schedule_run",
        "list_schedules",
        "cancel_schedule",
        "start_session",
        "remember",
        "forget",
        "ask_human",
        "show_chart",
        "show_table",
        "show_html",
    }
)


def _served(
    deps: "RouterDeps", key: str | None, spec: ChildSpec
) -> "Agent[Any] | None":
    """What ``spec.agent`` was made from, as served now: the agent served as
    ``key`` for a fork, the child of that name in its Subagents catalog for
    a fresh task. ``None`` when there is no such agent (a self-clone)."""
    served = deps.agents.get(key or "")
    if served is None:
        return None
    if spec.context == "fork":
        return served if served.name == spec.agent.name else None
    for plugin in served.plugins:
        if isinstance(plugin, Subagents) and spec.agent.name in plugin._catalog:
            return plugin._catalog[spec.agent.name]
    return None


def _is_own_clone(deps: "RouterDeps", key: str | None, spec: ChildSpec) -> bool:
    """Whether the child is a fresh self-clone (``Subagents()`` with no
    catalog) of the agent served as ``key``."""
    served = deps.agents.get(key or "")
    return (
        served is not None
        and spec.context == "fresh"
        and spec.agent.name == f"{served.name}-sub"
        and any(isinstance(p, Subagents) and not p._catalog for p in served.plugins)
    )


def _task_plugins(agent: "Agent[Any]") -> "Agent[Any]":
    """A self-clone as a task runs it here: the core keeps every plugin but
    Subagents; a task also schedules nothing, and its transcript is not user
    memory (as the default assistant's own child, web/builder.py)."""
    kept = [
        p for p in agent.plugins if not isinstance(p, (Subagents, Memory, Scheduling))
    ]
    return agent.clone(plugins=kept)


def _own_clone(
    deps: "RouterDeps", key: str | None, spec: ChildSpec
) -> "Agent[Any] | None":
    """A fresh self-clone, made again from the agent served as ``key``, on
    the model its spawn chose. ``None`` for any other child."""
    if not _is_own_clone(deps, key, spec):
        return None
    child = _task_plugins(deps.agents[key or ""]).clone(name=spec.agent.name)
    if spec.model is not None and deps.models is None:
        child = child.clone(model=spec.model)
    return child


def is_fork_run(source: str) -> bool:
    """Whether a run recorded under ``source`` is a fork's task run."""
    return source.startswith("subagent:") and source.endswith(":fork")


def as_fork(agent: "Agent[Any]") -> "Agent[Any]":
    """``agent`` as a fork's run uses it: the core's guardrail and this one."""

    def web_limits(
        call: ToolCall, args: dict[str, Any], ctx: RunContext[Any]
    ) -> Verdict | None:
        if call.name in _FORK_DENIED:
            return Verdict("deny", f"a fork cannot call {call.name}")
        return None

    forked = _forked(agent)
    return forked.clone(tool_guardrails=[*forked.tool_guardrails, web_limits])


def subagent_runner(deps: "RouterDeps") -> RunChildFn:
    """Build the supervised :data:`~lovia.plugins.subagents.RunChildFn` for ``deps``.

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

    A model the spawn chose (``ChildSpec.model``, a profile id under
    ``default_app``) becomes the task chat's model, as a chat's own pick:
    every leg of the task, follow-ups and resumes too, runs on it.
    """

    async def run_child(spec: ChildSpec) -> "RunResult":
        # Known from before anything awaits, so a rewind that cuts the spawn
        # finds the leg however far it has got (see ``stop_rewound``).
        deps._task_legs[spec.spawn_id] = False
        try:
            return await run_leg(spec)
        finally:
            del deps._task_legs[spec.spawn_id]

    async def run_leg(spec: ChildSpec) -> "RunResult":
        from ..runtime.result import RunResult
        from .titles import provisional_title

        # The spawning run's permissions, read before anything awaits: a stop
        # in the meantime would take the run — and its snapshot — away.
        spawned_by = deps.run_snapshot(spec.parent_session_id)
        # And the model the chat picked for that run: a fork goes on there.
        spawner = (
            deps.supervisor.get(spec.parent_session_id)
            if spec.parent_session_id is not None
            else None
        )
        fork = spec.context == "fork"

        # A follow-up goes on in the task's own chat, with all it has in it.
        task = await _task_chat(deps, spec) if spec.continues else None
        child_sid = task.id if task is not None else uuid.uuid4().hex
        # What every leg of a fork runs under: the supervisor recognizes it,
        # on a resume too, and adds the fork's guardrail.
        source = f"subagent:{child_sid}:fork" if fork else f"subagent:{child_sid}"
        # Named by its task, not by the head saying what a fork is.
        title = provisional_title(spec.prompt.removeprefix(_FORK_HEAD))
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
        runtime = deps.models
        # One of the configured models, by profile id (default_app's list).
        chosen = spec.model is not None and runtime is not None
        if spec.model is not None and runtime is not None:
            if task is None and runtime.config.profile(spec.model) is None:
                # Offered when the spawning run began, removed since: not a
                # choice to make up for with the default.
                raise RuntimeError(
                    f"model {spec.model!r} is no longer configured; spawn "
                    "again on another, or with none"
                )
            picked = deps.run_model(spec.model)
        elif spawner is not None:
            picked = spawner.chat_model
        else:
            picked = deps.run_model(row.model if row is not None else None)
        # What the task chat records, by id even for the default (which may
        # change meanwhile), so every leg and resume of the task runs there:
        # a fork's model always, a fresh task's when the spawn chose one —
        # and a remade self-clone's, which no longer carries its chat's.
        remade = (
            _own_clone(deps, agent_key, spec)
            if deps.workspace_switch is not None
            else None
        )
        inherits = remade is not None and runtime is not None
        # A child built with no model of its own (create_app(settings_dir=)'s
        # agents are) has none to run on but its chat's.
        unmodeled = runtime is not None and child.model is None
        pinned = picked if fork or chosen or inherits or unmodeled else None
        model = task.model if task is not None else pinned
        if fork or chosen or model is not None:
            # The supervisor puts that model on the served agent a fork is,
            # or the catalog child a fresh task was cloned from, as on a
            # resume: the clone may be on the parent chat's model, or carry
            # a profile id as its model (still, when the task chat's own
            # pick was cleared since).
            child = _served(deps, agent_key, spec) or child
            if runtime is None and spec.model is not None:
                # No configured models to pick from: the chosen one, as the
                # core puts it on. Nothing records it: a resume of the task
                # runs the registered agent's own model.
                child = child.clone(model=spec.model)
        if deps.workspace_switch is not None:
            # A self-clone was made from the spawning run's agent, which the
            # switch's project hook had already been through; the task's run
            # goes through it too. Made from the served agent, it is once.
            child = remade or child
            # A self-cloned child carries the parent chat's session
            # binding. With per-chat modes that session's policy changes
            # when the parent switches, so the task gets a session of its
            # own, judged by the spawning run's permissions throughout.
            ws = workspace_of(child)
            if isinstance(ws, WorkspaceSessionBinding):
                ws = ws.workspace
                child = with_workspace(child, ws)
            if isinstance(ws, RemoteWorkspace):
                # … and when that chat is on a remote host, the remote
                # workspace the run was given. A chat's place and mode are
                # worked out from the agent's own local workspace (the task
                # run gets the remote one built again), so put that back.
                own = workspace_config(deps.agents.get(agent_key or "") or child)
                if own is not None:
                    child = with_workspace(child, own)
        elif _is_own_clone(deps, agent_key, spec):
            child = _task_plugins(child)
        # The agent picked above may be a served one, without the tool a
        # fresh child messages its parent with (a fork has it from its
        # plugin). The supervisor keeps this agent across a suspension, and
        # the tool finds the parent by the task's mailbox, which it keeps too.
        child = _with_parent_tool(child)
        # Checked before the hook sees where the task works.
        binding = (
            deps.chat_binding(child, task)
            if task is not None
            else deps.new_chat_binding(child, inherited.mode, inherited.root)
        )
        # A task works for the chat that spawned it, so in its context. The
        # run_deps hook decides before the task chat exists: a refusal
        # fails the spawn and leaves nothing behind.
        client = (
            deps.supervisor.last_client.get(spec.parent_session_id)
            if spec.parent_session_id
            else None
        )
        shown = deps.at_root(child, binding)
        if model is not None:
            # On the task's model, as the supervisor will run it: the hook
            # sees the agent a run is on (a chat's, in ``api/chat.py``).
            shown = deps.on_chat_model(shown, model)
        run_deps = await build_run_deps(
            deps.run_deps,
            RunTrigger(
                session_id=child_sid,
                agent=shown,
                source=source,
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
            if deps._task_legs[spec.spawn_id]:  # while run_deps ran
                raise RunCancelled(_REWOUND)
            if task is None:
                try:
                    if spec.seed is not None:
                        # A fork's chat opens on the conversation it goes on
                        # from, as frozen at the spawn: the parent's session
                        # may hold the spawning turn by now. With the parent's
                        # cards' data and approval outcomes, for the calls in it.
                        await deps.session.append(
                            child_sid,
                            spec.seed.entries,
                            meta={STATE_META_KEY: spec.seed.context_state},
                        )
                        if parent is not None:
                            await deps.store.copy_ui_data(parent, child_sid)
                            await deps.store.copy_approvals(parent, child_sid)
                    await deps.store.upsert(
                        child_sid,
                        agent=agent_key,
                        # Not its task id (t1): the user never names a task so.
                        title=title,
                        parent_id=parent,
                        spawn_id=spec.spawn_id,
                        workspace_root=binding.root,
                        workspace_mode=binding.mode,
                        model=pinned,
                        # The plugin's own limits, for every leg the task runs.
                        max_turns=spec.max_turns,
                        budget=spec.budget,
                    )
                except Exception:
                    # The row is what makes the chat exist: nothing written
                    # before it stays behind a failure.
                    await deps.store.delete(child_sid)
                    raise
            # A follow-up: the task's own chat may be gone or going (deleted by
            # itself — the gate covers the parent's tree, under the same lock).
            elif child_sid in deps._deleting or await deps.store.get(child_sid) is None:
                raise RuntimeError("its task chat was deleted; spawn a new subagent")
            # … or hold unfinished work (a run going, or one waiting on a
            # card, whatever its agent): not the parent's to take over. It
            # runs under the task chat's own mode, which a switch of the
            # parent's already reaches.
            elif (
                deps.supervisor.get(child_sid) is not None
                or await find_waiting(deps, child_sid) is not None
            ):
                raise RuntimeError(_TASK_CHAT_BUSY)
            # … or keep nothing to go on from (its task never got in: an input
            # guardrail turned it away): the message alone is no task.
            elif not await deps.session.load(child_sid):
                raise RuntimeError(
                    "its chat kept nothing of the task; spawn a new subagent "
                    "with everything it needs"
                )
            if parent is not None and task is None:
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
                    source=source,
                    # The parent's send_to_subagent pushes into this same
                    # channel, beside the reports and exit notices the task's
                    # chat is sent.
                    mailbox=spec.mailbox,
                    client=client,
                    run_deps=run_deps,
                )
            except WebError as exc:
                if task is None:
                    # No-op for today's 409/429 (both raise before the
                    # workspace binding), but keeps "delete session ⇒ close
                    # its workspace" airtight if start()'s failure points
                    # ever move.
                    await deps.workspaces.close(child_sid, keep_records=False)
                    await deps.store.delete(child_sid)
                if exc.code == "too_many_runs":
                    raise RuntimeError(
                        "the server is at its concurrent-run limit; "
                        "wait for other work to finish and try again"
                    ) from exc
                if task is not None and exc.code in ("run_active", "run_waiting"):
                    # Someone got there first, since the look above.
                    raise RuntimeError(_TASK_CHAT_BUSY) from exc
                raise
        assert ctrl.task is not None  # autostart began it
        log.info(
            "subagent %s: task session %s %s (agent=%s, parent=%s)",
            spec.id,
            child_sid,
            "continued" if task is not None else "started",
            spec.agent.name,
            spec.parent_session_id,
        )
        if task is None:
            deps.emit(
                "session_created",
                SessionCreatedData(
                    session_id=child_sid,
                    agent=agent_key,
                    title=title,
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

        if (me := asyncio.current_task()) is not None:
            deps.supervisor.reports(me)
        watcher = asyncio.create_task(watch_token())
        if deps._task_legs[spec.spawn_id]:
            # Rewound between the look above and the start: the rewind found
            # no run to stop.
            deps.supervisor.cancel(child_sid, reason=_REWOUND)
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
        if deps._task_legs[spec.spawn_id]:
            # However it ended, a stop being cooperative: the chat that would
            # read its report no longer spawned it.
            raise RunCancelled(_REWOUND)
        # A shutdown's stop is nobody's choice, unlike a cancel: the parent
        # is told, as of any cut, or after the restart it waits for a task
        # that is no longer running.
        status = final.final_status if final is not None else None
        shutdown = deps.supervisor.closing and status in (None, "interrupted")
        if final is not None and status == "completed":
            return RunResult(
                output=final.final_output,
                entries=[],
                usage=final.usage,
                turns=final.turns,
            )
        if status == "cancelled" or (final is None and not shutdown):
            raise RunCancelled("subagent stopped")
        # Cut off (a limit, a failure, a shutdown): its chat keeps what it
        # did, and takes a follow-up. The parent is told, or it would only
        # spawn again. A task refused before it began (an input guardrail)
        # kept nothing.
        if shutdown:
            why = "stopped by a server shutdown, not by an error of its own"
        else:
            why = (final and final.final_error) or "the run did not complete"
        if await deps.session.load(child_sid):
            raise RuntimeError(
                f"{why}\n"
                "What it did so far is kept: send_to_subagent continues it from there."
            )
        raise RuntimeError(
            f"{why}\n"
            "Nothing of it is kept: to try again, spawn a new subagent"
            + ("." if shutdown else " with a prompt it accepts.")
        )

    return run_child


_REWOUND = "its spawn was rewound out of the chat"


async def stop_rewound(
    deps: "RouterDeps", parent: str, spawn_ids: Collection[str]
) -> None:
    """Stop the tasks of chat ``parent`` that the spawns ``spawn_ids``
    started, a rewind having cut those spawns out of it: each as a person's
    stop of it would, and with no report. Their chats stay."""
    for spawn_id in deps._task_legs.keys() & spawn_ids:
        deps._task_legs[spawn_id] = True
    for row in await deps.store.list_children(parent):
        if row.origin_ref not in spawn_ids:
            continue
        try:
            if deps.supervisor.cancel(row.id, reason=_REWOUND):
                continue
            # Suspended on a card: no run to cancel, so stop the waiting one.
            if (waiting := await find_waiting(deps, row.id)) is not None:
                await stop_waiting(deps, waiting)
        except Exception:  # noqa: BLE001 — the rewind itself stands
            log.warning("could not stop rewound task %s", row.id, exc_info=True)


def _wire(deps: "RouterDeps") -> int:
    """Adapt served ``Subagents`` plugins to this app; returns how many.

    A plugin still entirely on core defaults (``deliver`` **and**
    ``run_child`` both ``None``) gets the pair set together: supervised
    children + inject-or-start delivery. A plugin with either seam already
    set is considered hand-wired and left untouched. Under ``default_app``
    (a config runtime: the models on offer are its profile ids) the pair
    comes with ``current_model``, unless one is set already.
    """
    deliver = subagent_deliver(deps)
    run_child = subagent_runner(deps)
    current = _run_model(deps) if deps.models is not None else None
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
                if plugin.current_model is None:
                    plugin.current_model = current
                wired.add(id(plugin))
    return len(wired)


def _run_model(deps: "RouterDeps") -> Callable[[RunContext[Any]], str | None]:
    """The profile id a run is on: its controller's, which ``start`` and
    ``start_resume`` set before they register it, and the run begins only
    after that."""

    def current_model(ctx: RunContext[Any]) -> str | None:
        ctrl = deps.supervisor.get(ctx.session_id) if ctx.session_id else None
        return ctrl.chat_model if ctrl is not None else None

    return current_model


def _carry_over(
    old: "Mapping[str, Agent[Any]]", new: "Mapping[str, Agent[Any]]"
) -> None:
    """Hand the children a served agent's Subagents still run on to its
    rebuild of the same key: the very tables, so a child that ends later
    leaves the new plugin's too, and its task stays strongly held."""
    for key, agent in new.items():
        before = old.get(key)
        if before is None:
            continue
        was = [p for p in before.plugins if isinstance(p, Subagents)]
        now = [p for p in agent.plugins if isinstance(p, Subagents)]
        for prev, plugin in zip(was, now):
            plugin._running = prev._running
            plugin._detached = prev._detached


def _reachable(roots: "Iterable[Agent[Any]]") -> list["Agent[Any]"]:
    """Every agent a served agent's run can reach: itself and its
    Subagents' children — transitively.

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
        for plugin in agent.plugins:
            if isinstance(plugin, Subagents):
                stack.extend(plugin._catalog.values())
    return list(seen.values())


def wire_subagents(deps: "RouterDeps") -> int:
    """Adapt served ``Subagents`` plugins to web semantics; returns how many.

    ``create_app`` calls this automatically (disable with
    ``create_app(..., wire_subagents=False)``). See :func:`subagent_runner`
    and :func:`subagent_deliver` for what the wiring does.
    """
    return _wire(deps)


__all__ = ["subagent_deliver", "subagent_runner", "wire_subagents"]
