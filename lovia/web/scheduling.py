"""Model-driven scheduling: a ``schedule_run`` tool for the default web agent.

Today a Scheduled run can only be created through the UI form
(``POST /api/schedules``). This plugin lets the *model* create one from chat —
"remind me in 10 minutes…", "every morning summarize…", "tomorrow at 9 check…"
— by calling :func:`schedule_run`. The tool writes the same
:class:`~lovia.web.store.ScheduleRow` the
:class:`~lovia.web.scheduler.Scheduler` already polls, reusing the REST handler's
validation helpers (:func:`~lovia.web.scheduler.validate_trigger`,
:func:`~lovia.web.scheduler.initial_next_fire`).

Because a scheduled run executes autonomously later, the tool is gated by
approval (``permission="ask"``): the model proposes the schedule and the user
approves or denies it inline before it is saved.

The tool needs only the :class:`~lovia.web.store.ChatStore`; everything else
comes from the :class:`~lovia.run_context.RunContext` (the active agent, the
session id). So the plugin closes the tool over the store — the same idiom
:class:`~lovia.plugins.Todo` uses for its list — and no run-path plumbing is
required.

The plugin also exposes ``list_schedules`` and ``cancel_schedule``, which —
unlike ``schedule_run`` — need **no** approval: cancelling only *deactivates*
a schedule (the user can resume or delete it in the panel; hard delete stays
user-only), and the self-cancel path of a stop condition (``until``) must work
inside a clientless scheduled run, where an approval request would only
suspend the run until someone answers it (see ``RunSupervisor._await_approval``).

``start_session`` is the "now, but elsewhere" sibling: it opens a new
top-level chat (provenance ``origin_kind = "spawn"``, no owner — unlike a
subagent's task chat) and starts this agent on it at once, reporting nothing
back. No approval either: the chat is visible right away, and the
supervisor's concurrency cap bounds it. It needs the serving app, not just the
store, and reads it off the run (``RUN_SERVER``).

Its ``workspace`` puts the new chat in another directory of this machine —
what a git worktree made a moment ago is. That one asks first, unless the
run's shell already goes anywhere unasked (:func:`_start_permission`): a
chat's file tools write its own directory freely, so an unasked start
elsewhere would be a way around "outside the workspace asks".
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from ..approvals import Verdict
from ..exceptions import ToolError
from ..messages import user
from ..plugins.base import PluginInstance
from ..run_context import RunContext
from ..tools import Tool, tool
from .errors import WebError
from .run_deps import RUN_CLIENT, RUN_SERVER, RunTrigger, build_run_deps
from .scheduler import initial_next_fire, validate_trigger
from .sse import SessionCreatedData
from .store import ChatStore, ScheduleRow
from .titles import provisional_title
from .workspaces import ChatBinding, WorkspaceRef, own_root

log = logging.getLogger(__name__)

_DESCRIPTION = (
    "Schedule a run to execute later, after a delay, or on a recurring basis: "
    "at each scheduled time the agent runs autonomously with `instruction` as "
    "its prompt. Creating a schedule requires the user's approval."
)

_INSTRUCTIONS = (
    "## Scheduling\n"
    "Use `schedule_run` when the user wants something to happen at a future "
    'time, after a delay, or repeatedly — "remind me in 10 minutes", "every '
    'morning…", "keep checking until…" — and never for what you could just do '
    "now. Anchor relative times by calling `now` first. `list_schedules` and "
    "`cancel_schedule` manage the schedules that exist.\n"
    "To do something now but in its own chat — the user asks for a new or "
    "separate chat — call `start_session` instead: the chat starts at once and "
    "the user can open it, but its results are not reported back here."
)


def _to_epoch(expr: str) -> str:
    """Normalize an ``at`` trigger to an epoch-seconds string.

    Accepts a raw epoch number (passed through) or an ISO-8601 datetime; a naive
    datetime is interpreted in the server's local time zone. Raises
    ``ValueError`` if the value is neither — models reliably produce ISO-8601
    (and have the ``now`` tool to anchor relative times) but not raw epochs.
    """
    try:
        float(expr)
        return expr  # already epoch seconds
    except ValueError:
        pass
    # Models often emit a trailing 'Z' for UTC, which datetime.fromisoformat only
    # accepts on Python 3.11+ — normalize it so our 3.10 floor parses it too.
    if expr[-1:] in ("Z", "z"):
        expr = expr[:-1] + "+00:00"
    dt = datetime.fromisoformat(expr)  # raises ValueError on anything unparseable
    if dt.tzinfo is None:
        dt = dt.astimezone()  # interpret a naive datetime as local time
    return str(dt.timestamp())


def _describe(kind: str, expr: str) -> str:
    """A short human-readable phrase for the confirmation message."""
    if kind == "every":
        return f"every {expr}s"
    if kind == "cron":
        return f"cron '{expr}'"
    return "one-time"


def _iso_minutes(epoch: float) -> str:
    """Local ISO-8601 time at minutes precision. astimezone() stamps the
    server's offset so the resolved absolute time is explicit (helps catch a
    timezone the model got wrong)."""
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="minutes")


def _make_tool(store: ChatStore) -> Tool:
    @tool(
        name="schedule_run",
        description=_DESCRIPTION,
        permission=Verdict("ask", "Creates a schedule that runs the agent repeatedly."),
    )
    async def schedule_run(
        ctx: RunContext[Any],
        instruction: Annotated[
            str,
            "The full, self-contained prompt the scheduled run will execute. "
            "Write it standalone even though it continues this conversation by "
            "default — a fire may happen long after the current context.",
        ],
        trigger_kind: Annotated[
            Literal["at", "every", "cron"],
            "'at' = once at a specific time; 'every' = repeat on a fixed "
            "interval; 'cron' = repeat on a calendar schedule.",
        ],
        trigger_expr: Annotated[
            str,
            "For 'at': an ISO-8601 datetime, ideally with the local UTC offset "
            "(e.g. 2026-06-29T09:00+08:00) — a bare time is read in the server's "
            "timezone; epoch seconds also work. For 'every': the interval in "
            "seconds. For 'cron': a 5-field cron expression like '0 9 * * *', "
            "matched against the server's LOCAL wall clock (crontab convention) "
            "— never convert the user's local time to UTC.",
        ],
        continue_session: Annotated[
            bool,
            "If true (the default), each fire continues THIS conversation so its "
            "results land inline here. Set false ONLY when the user explicitly "
            "asks for the scheduled task to run in a separate / new chat.",
        ] = True,
        until: Annotated[
            str | None,
            "Optional stop condition in natural language (e.g. 'the log "
            'contains "ready"\'). Each fire evaluates it after doing the task '
            "and cancels the schedule once it is met. Repeating triggers only; "
            'requires max_fires or expires_at as a safety net. For "keep doing '
            'X until Y", put Y here, not in `instruction`: a condition only '
            "written there never stops the schedule.",
        ] = None,
        max_fires: Annotated[
            int | None,
            "Safety net: deactivate the schedule after this many fires, even "
            "if `until` is never met. Size it generously from the user's intent "
            "(every 60s until a log line appears → 120).",
        ] = None,
        expires_at: Annotated[
            str | None,
            "Safety net: deactivate the schedule at this time (same formats "
            "as an 'at' trigger).",
        ] = None,
        name: Annotated[
            str | None,
            "A short name for the schedule (2-6 words, the user's language), "
            "shown in the user's list of schedules.",
        ] = None,
    ) -> str:
        text = instruction.strip()
        if not text:
            return "Nothing scheduled: the instruction was empty."

        expr = trigger_expr.strip()
        if trigger_kind == "at":
            try:
                expr = _to_epoch(expr)
            except ValueError:
                return (
                    "Couldn't parse the 'at' time — give an ISO-8601 datetime "
                    "like 2026-06-29T09:00 (call the `now` tool first to anchor "
                    "relative times such as 'tomorrow at 9')."
                )
        try:
            validate_trigger(trigger_kind, expr)
            next_fire = initial_next_fire(trigger_kind, expr, now=time.time())
        except (ValueError, RuntimeError) as exc:
            # RuntimeError = croniter not installed (cron triggers are opt-in).
            return f"Couldn't schedule that: {exc}"

        until_text = until.strip() if until else None
        if until_text and trigger_kind == "at":
            return (
                "A stop condition only makes sense for a repeating trigger "
                "('every' or 'cron') — a one-time 'at' run already stops itself."
            )
        if max_fires is not None and max_fires < 1:
            return "max_fires must be >= 1."
        expires_epoch: float | None = None
        if expires_at is not None and expires_at.strip():
            try:
                expires_epoch = float(_to_epoch(expires_at.strip()))
            except ValueError:
                return (
                    "Couldn't parse expires_at — give an ISO-8601 datetime like "
                    "2026-06-29T09:00 (call the `now` tool first to anchor "
                    "relative times)."
                )
        if until_text and max_fires is None and expires_epoch is None:
            return (
                "A stop condition needs a safety net: also set max_fires or "
                "expires_at so the schedule can't run forever if the condition "
                "is never met."
            )

        # Continue this chat by default so the user sees results inline; the
        # model only opts out (a fresh session per fire) when the user asks.
        # Falls back to a fresh session if this run has no session to continue.
        session_id = ctx.session_id if (continue_session and ctx.session_id) else None
        # Fires run in this chat's directory, under its permissions: a
        # schedule set up from a read-only chat can't run its fresh chats wider.
        server = RUN_SERVER.get()
        # The run's snapshot before any await (a stop would take it away).
        made_by = server.run_snapshot(ctx.session_id) if server else None
        # And the key this run's agent is served under, which a fire looks
        # up: its own name may be another key's too (two clones of one
        # agent). Outside the app's runs it goes by its name, and the
        # scheduler resolves a missing one at fire time.
        live = (
            server.supervisor.get(ctx.session_id) if server and ctx.session_id else None
        )
        agent_name = (
            live.agent_name
            if live is not None
            else (ctx.agent.name if ctx.agent is not None else None)
        )
        meta = await store.get(ctx.session_id) if ctx.session_id else None
        if meta is not None and meta.parent_id:
            session_id = None  # a task's chat takes no fire: each gets its own
        binding = (
            server.inherited(made_by, meta)
            if server
            else ChatBinding(
                meta.workspace_root if meta else None,
                meta.workspace_mode if meta else None,
            )
        )
        now = time.time()
        row = ScheduleRow(
            id=uuid.uuid4().hex,
            name=(name.strip()[:200] or None) if name else None,
            agent=agent_name,
            input=text,
            session_id=session_id,
            trigger_kind=trigger_kind,
            trigger_expr=expr,
            next_fire=next_fire,
            active=True,
            last_session_id=None,
            created_at=now,
            updated_at=now,
            until=until_text,
            max_fires=max_fires,
            expires_at=expires_epoch,
            # The fires run in this run's context (the page's, when a user
            # message started it), as if the user had sent them from here.
            context=RUN_CLIENT.get(),
            workspace_mode=binding.mode,
            workspace_root=binding.root,
        )
        await store.add_schedule(row)

        when = _iso_minutes(next_fire)
        scope = "continuing this conversation" if session_id else "as a new chat"
        notes = []
        if until_text:
            notes.append(f"stops when: {until_text}")
        if max_fires is not None:
            notes.append(f"max {max_fires} fires")
        if expires_epoch is not None:
            notes.append(f"expires {_iso_minutes(expires_epoch)}")
        extra = f"; {'; '.join(notes)}" if notes else ""
        return (
            f"Scheduled — first run at {when} ({_describe(trigger_kind, expr)}), "
            f"running {scope}{extra}. The user can manage it in the "
            "Scheduled runs page."
        )

    return schedule_run


_LIST_DESCRIPTION = (
    "List the user's scheduled runs: each one's id, instruction, trigger and "
    "status (active / paused / done), plus any stop condition and safety "
    "nets. Call this first when the user refers to a schedule by description "
    "rather than id."
)


def _make_list_tool(store: ChatStore) -> Tool:
    @tool(name="list_schedules", description=_LIST_DESCRIPTION, idempotent=True)
    async def list_schedules(ctx: RunContext[Any]) -> str:
        rows = await store.list_schedules()
        if not rows:
            return "No schedules exist."
        lines = []
        for r in rows:
            if r.active:
                status = "active"
            elif r.finished_reason:
                status = f"done ({r.finished_reason})"
            else:
                status = "paused"
            summary = r.input if len(r.input) <= 80 else r.input[:77] + "…"
            if r.name:
                summary = f"[{r.name}] {summary}"
            line = (
                f"- {r.id}: {summary} — "
                f"{_describe(r.trigger_kind, r.trigger_expr)}, {status}"
            )
            if r.until:
                line += f"; until: {r.until}"
            if r.max_fires is not None:
                line += f"; fires: {r.fire_count}/{r.max_fires}"
            if r.expires_at is not None:
                line += f"; expires: {_iso_minutes(r.expires_at)}"
            lines.append(line)
        return "\n".join(lines)

    return list_schedules


_CANCEL_DESCRIPTION = (
    "Stop a scheduled run. This only deactivates it — the user can resume or "
    "delete it in the Scheduled runs page — so no approval is needed. Use it "
    "when a schedule's stop condition is met, or when the user asks for a "
    "schedule to be stopped."
)


def _make_cancel_tool(store: ChatStore) -> Tool:
    # Not idempotent: rerun after the user turned the schedule back on, a
    # cancel would undo their decision.
    @tool(name="cancel_schedule", description=_CANCEL_DESCRIPTION)
    async def cancel_schedule(
        ctx: RunContext[Any],
        schedule_id: Annotated[
            str,
            "The schedule's id — list_schedules shows ids, and a scheduled "
            "run is told its own in its instruction.",
        ],
        reason: Annotated[
            str,
            "One line: why it is being stopped — e.g. the observed stop "
            "condition, or the user's request.",
        ],
    ) -> str:
        row = await store.get_schedule(schedule_id.strip())
        if row is None:
            return (
                f"No schedule with id {schedule_id!r} — call list_schedules "
                "to see current ids."
            )
        if not row.active:
            return f"Schedule {row.id} is already inactive."
        why = reason.strip() or "cancelled by agent"
        await store.set_schedule_active(row.id, active=False, finished_reason=why)
        return (
            f"Schedule {row.id} stopped: {why}. It is deactivated, not "
            "deleted — the user can resume or delete it in the "
            "Scheduled runs page."
        )

    return cancel_schedule


_START_DESCRIPTION = (
    "Open a new, separate chat and start working on `instruction` there right "
    "away, as this agent. The user can switch to that chat and keep talking in "
    "it. Its results are NOT reported back to this chat: the call only "
    "confirms the chat started."
)


def _local_dir(workspace: str | None) -> Path | None:
    """``workspace`` as a directory of this machine, resolved, or None: not
    given, not absolute, or a remote location's key."""
    given = (workspace or "").strip()
    if not given or WorkspaceRef.parse(given).remote:
        return None
    path = Path(given).expanduser()
    return path.resolve() if path.is_absolute() else None


def _start_permission(args: dict[str, Any], ctx: RunContext[Any]) -> Verdict:
    """Ask before a chat starts in a directory other than this run's.

    Not asked: no ``workspace``, the run's own, one the tool refuses anyway
    (so nobody is asked about a start that cannot happen) — and any, where
    the run's shell is not asked either: it reaches that directory already,
    so a prompt here would protect nothing. That holds only for a run on this
    machine; a shell on another host or in a container reaches nothing here,
    however freely it runs. The grant covers every directory, for the chat:
    the prompt names the one at hand.
    """
    where = _local_dir(args.get("workspace"))
    deps = RUN_SERVER.get()
    if where is None or deps is None or deps.workspace_switch is None:
        return Verdict("allow")
    here = deps.run_snapshot(ctx.session_id)
    if here is not None and here.root == where.as_posix():
        return Verdict("allow")
    root = here.root if here is not None else None
    local = root is not None and not WorkspaceRef.parse(root).remote
    ws = ctx.workspace
    if local and ws is not None and ws.policy.shell_default == "allow":
        return Verdict("allow")
    return Verdict(
        "ask",
        f"Starts a chat that works in {where}.",
        scopes=("start_session:elsewhere",),
    )


def _make_start_tool() -> Tool:
    # retries=0: a start is not idempotent — a retry could open a second chat.
    @tool(
        name="start_session",
        description=_START_DESCRIPTION,
        retries=0,
        permission=_start_permission,
    )
    async def start_session(
        ctx: RunContext[Any],
        instruction: Annotated[
            str,
            "The new chat's first message: a complete, self-contained prompt — "
            "the new chat sees none of this conversation.",
        ],
        title: Annotated[
            str | None,
            "A short title for the new chat; omit it to have one generated.",
        ] = None,
        workspace: Annotated[
            str | None,
            "The absolute path of an existing directory on this machine for "
            "the new chat to work in, e.g. a git worktree just created. Omit "
            "it to work in this chat's directory.",
        ] = None,
    ) -> dict[str, str]:
        text = instruction.strip()
        if not text:
            raise ToolError("Nothing started: the instruction was empty.")
        given = (workspace or "").strip()
        where = _local_dir(given)
        if given and where is None:
            raise ToolError(
                f"Nothing started: {given!r} is not an absolute path on this machine.",
                hint="give the directory's full path, or leave `workspace` out",
            )
        deps, origin = RUN_SERVER.get(), ctx.session_id
        if deps is None or origin is None:
            raise ToolError("start_session only works in a chat of the web app.")
        started_by = deps.run_snapshot(origin)  # before any await, as in run_child
        row = await deps.store.get(origin)
        try:
            # This chat's agent, as served now (a settings change may have
            # swapped it since this run started).
            agent = deps.pick(deps.agent_of(row))
        except WebError as exc:
            raise ToolError(f"Couldn't start a chat: {exc}") from exc
        agent_key = deps.name_of(agent)
        # The new chat works in this run's directory, under its permissions,
        # so a read-only chat can't start a writer — checked before the hook
        # sees where it works.
        inherited = deps.inherited(started_by, row)
        # This chat's own directory, spelled out, is no change of directory.
        elsewhere = (
            where.as_posix()
            if where is not None and where.as_posix() != inherited.root
            else None
        )
        if elsewhere is not None:
            # A task's chat has nobody at its approvals; and where chats
            # can't pick a directory, new_chat_binding hands back the agent's
            # own without a word — the task would then run in this checkout.
            if row is not None and row.parent_id:
                raise ToolError(
                    "Nothing started: a task can't start a chat in another directory.",
                    hint="leave `workspace` out, or have the main chat start it",
                )
            if deps.workspace_switch is None or own_root(agent) is None:
                raise ToolError(
                    "Nothing started: chats on this server can't work in "
                    "another directory.",
                    hint="leave `workspace` out",
                )
        try:
            binding = deps.new_chat_binding(
                agent, inherited.mode, elsewhere or inherited.root
            )
        except WebError as exc:
            raise ToolError(f"Couldn't start a chat: {exc}") from exc

        # The low-level path the scheduler's fire and a subagent's task share
        # — a chat row, then a clientless supervised run — minus the
        # schedule's bookkeeping. The new chat works in this run's context.
        sid = uuid.uuid4().hex
        source = f"spawn:{origin}"
        client = RUN_CLIENT.get()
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
            raise ToolError(f"The new chat's run was refused: {exc}") from exc
        named = (title or "").strip() or None
        shown = named or provisional_title(text)
        async with deps._chat_alive(sid, stored=False) as alive:
            if not alive:
                raise ToolError("Nothing started: chats are being deleted.")
            try:
                await deps.store.upsert(
                    sid,
                    agent=agent_key,
                    title=shown,
                    spawned_from=origin,
                    workspace_root=binding.root,
                    workspace_mode=binding.mode,
                )
                await deps.supervisor.start(
                    session_id=sid,
                    agent=agent,
                    input=[user(text, origin="agent")],  # the model wrote it
                    # A given title stays; otherwise one is generated.
                    is_new=named is None,
                    title_message=text if named is None else None,
                    autostart=True,
                    source=source,
                    client=client,
                    run_deps=run_deps,
                )
            except BaseException as exc:
                # Undo the empty chat, as a subagent's failed start does —
                # also when a tool timeout cancels the start part way.
                await deps.workspaces.close(sid, keep_records=False)
                await deps.store.delete(sid)
                if isinstance(exc, WebError) and exc.code == "too_many_runs":
                    raise ToolError(
                        "Nothing started: the server is at its concurrent-run limit.",
                        hint="wait for other runs to finish, then try again",
                    ) from exc
                raise
        created = SessionCreatedData(session_id=sid, agent=agent_key, title=shown)
        if elsewhere is not None and binding.root is not None:
            # Listed like a directory a person's new chat is the first to use.
            # The chat runs by now: a failed write here must not read as a
            # failed start, which the model would try again.
            try:
                await deps.store.touch_workspace(binding.root)
            except Exception:  # noqa: BLE001 — bookkeeping after the start
                log.warning("couldn't list %s as a folder", binding.root, exc_info=True)
            created["workspace_root"] = binding.root
        deps.emit("session_created", created)
        return {"session_id": sid, "title": shown, "status": "started"}

    return start_session


@dataclass
class Scheduling:
    """Plugin: tools that let the model create and manage Scheduled runs.

    Construct it with the same :class:`~lovia.web.store.ChatStore` the web app
    uses; ``schedule_run`` writes :class:`~lovia.web.store.ScheduleRow`s the
    :class:`~lovia.web.scheduler.Scheduler` polls, and
    ``list_schedules``/``cancel_schedule`` read and deactivate them;
    ``start_session`` opens a new chat now. Only ``schedule_run`` is gated by
    approval (see the module docstring for why the others are not).
    """

    store: ChatStore
    instructions: str | None = _INSTRUCTIONS
    name: str = "scheduling"

    async def setup(self, ctx: RunContext[Any]) -> PluginInstance:
        return PluginInstance(
            tools=[
                _make_tool(self.store),
                _make_list_tool(self.store),
                _make_cancel_tool(self.store),
                _make_start_tool(),
            ],
            instructions=self.instructions,
        )


__all__ = ["Scheduling"]
