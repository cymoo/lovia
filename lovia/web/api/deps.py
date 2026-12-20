"""Shared dependencies for the API routers.

A single :class:`RouterDeps` is built once in :func:`lovia.web.create_app` and
closed over by each ``build_*_router(deps)`` factory. Keeping it a plain object
(rather than wiring through ``app.state`` + ``Depends``) means a router stays
self-contained: a user can ``include_router(build_api_router(deps))`` into their
own FastAPI app with no extra plumbing — which is the point of decoupling the
API from the bundled UI.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from ...agent import Agent
from ...context.policy import ContextPolicy
from ...providers import Provider
from ...reliability import DEFAULT_MAX_TURNS, RetryPolicy, RunBudget
from ...session import Session
from ...tracing import Tracer
from ...exceptions import UserError
from ...workspace import WorkspaceError
from ...workspace.types import WorkspaceMode
from ...workspace.workspace import with_workspace
from ..approvals import ApprovalRegistry
from ..errors import WebError
from ..followups import with_ask_links
from ..processes import ProcessWatcher
from ..sse import (
    RunStatusData,
    SessionRetitledData,
    SessionWorkspaceChangedData,
    frame,
)
from ..store import ChatMeta, ChatStore
from ..titles import generate_title, provisional_title
from ..transcribe import TranscribeFn
from ..workspaces import (
    ChatBinding,
    WorkspaceRef,
    WorkspaceSessions,
    WorkspaceSwitch,
    own_root,
    resolve_root,
    workspace_config,
)

if TYPE_CHECKING:
    from ..config import ConfigRuntime
    from ..config.models import ModelRuntime
    from ..elicitations import Elicitations
    from ..questions import QuestionRegistry
    from ..sse import ElicitationAsked, ElicitationResolved
    from ..run_deps import RunDepsFn
    from ..supervisor import EventHub, RunSupervisor
    from ..update import UpdateCheck

log = logging.getLogger(__name__)

# How often a running server sweeps the chats' folders (attachments, process
# records).
_SWEEP_EVERY = 3600.0


@dataclass
class RouterDeps:
    """Everything the API routers need, plus process-wide mutable state.

    That state has a lifecycle — enter :meth:`lifespan` around the app's
    lifetime (``create_app`` does it for you).

    The supervisor (live runs, with their cancel tokens and mailboxes) and
    ``_bg_tasks`` are per-process: under multiple uvicorn workers each process
    has its own copies, so a cancel issued to one worker won't reach a stream
    running on another. Run a single worker if you rely on cooperative stop /
    reconnect across requests.
    """

    agents: dict[str, Agent[Any]]
    store: ChatStore
    approvals: ApprovalRegistry = field(default_factory=ApprovalRegistry)
    title: str = "lovia"
    context_policy: ContextPolicy | None = None
    title_model: str | Provider | None = None
    titles: bool = True
    # A chat's agent may end an answer with next questions as ``#ask`` links
    # (see :meth:`chat_agent`). An app configured in Settings asks its
    # configuration instead.
    followups: bool = False
    # Voice input's speech-to-text (``POST /api/transcribe``); None: off.
    # ``default_app`` leaves it unset — see :meth:`transcriber`.
    transcribe: TranscribeFn | None = None
    # One limit for every agent, or one per registry key (see max_turns_for).
    max_turns: int | Mapping[str, int] = DEFAULT_MAX_TURNS
    # Per-run limits. Used as a template: ``fresh_budget`` copies it per run so a
    # ``RunBudget``'s wall-clock/tool-call state never bleeds across runs.
    # ``None`` (default) leaves runs unbounded, like the core ``Runner``.
    budget: RunBudget | None = None
    retry: RetryPolicy | None = None
    tracer: Tracer | None = None
    # Cap on concurrent supervised (background) runs; over-cap interactive
    # starts are rejected (the scheduler, later, will defer).
    max_background_runs: int = 8
    # Suspend a run whose approval card is unanswered after this many seconds
    # (None = wait live forever): it stops at the call, keeps its checkpoint
    # and frees its slot, and answering the card resumes it. Without it a
    # clientless (scheduled) run parked on an
    # approval holds one of the ``max_background_runs`` slots indefinitely.
    suspend_after: float | None = None
    # How often (seconds) the scheduler started by ``lifespan`` checks for due
    # schedules.
    scheduler_poll: float = 1.0
    # Bridge for the ``ask_human`` tool (None = the app serves no question
    # channel and ``POST /api/chat/answer`` 404s). Built by ``create_app``
    # when a ``question_channel`` is supplied.
    questions: "QuestionRegistry | None" = None
    # What MCP servers ask the user mid-call (None = the app shows no such
    # cards and ``POST /api/chat/elicit`` 404s).
    elicitations: "Elicitations | None" = None
    # Chat-scoped workspace sessions (one per web session id), so background
    # processes survive across a chat's runs instead of dying at each run's
    # end. Bound by the supervisor at run start; closed on chat deletion and
    # at app shutdown. Per-process, like the supervisor.
    workspaces: WorkspaceSessions = field(default_factory=WorkspaceSessions)
    # Per-chat permission modes (create_app(workspaces=)); None: every chat
    # runs on its agent's own workspace.
    workspace_switch: WorkspaceSwitch | None = None
    # ``default_app``'s runtime-reconfiguration surface, set by ``create_app``
    # when it received one, in its two halves: ``models`` is the configured
    # models (the file, the registry swap, each chat's own model), and
    # ``config_runtime`` the lovia assistant's settings. ``None`` — an app
    # from ``create_app`` alone — means no ``/api/config`` routes and
    # neither the ``chat_model`` nor the ``settings`` feature flag.
    models: "ModelRuntime | None" = None
    config_runtime: "ConfigRuntime | None" = None
    # Serve "show in Finder" / "open in editor" (desktop.py): they act on this
    # machine, so only for a browser on it — ``create_app(desktop=)``, by
    # default when the API has no auth guard (a loopback server). Each request
    # is still checked for a local Host and Origin.
    desktop: bool = False
    # Whether a newer lovia is out (update.py); set by the ``lovia web`` CLI
    # only — an embedder's lock file decides its version.
    update: "UpdateCheck | None" = None
    # /api/extensions is served: set by Extensions.mount.
    extensions: bool = False
    # The server can start itself again (POST /api/extensions/restart): set
    # by Extensions.mount where ``lovia web`` gave it the way to.
    restart: bool = False
    # Builds each run's ``RunContext.deps`` from a RunTrigger (see
    # run_deps.py); ``None`` runs everything without deps, like core.
    run_deps: "RunDepsFn | None" = None
    # Hard references to fire-and-forget title tasks: without these the event
    # loop only holds a weak reference and may garbage-collect a task mid-flight.
    _bg_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    # Lazily-built process-wide run supervisor (owns live runs' tasks + hubs +
    # per-session cancel token + mailbox); exposed via the ``supervisor`` prop.
    _supervisor: RunSupervisor | None = field(default=None, init=False, repr=False)
    # Lazily-built process-wide lifecycle bus behind ``GET /api/events``
    # (run started/finished, session created/retitled); see ``bus``/``emit``.
    _bus: EventHub | None = field(default=None, init=False, repr=False)
    # Chats being deleted (counted; ``_deleting_all`` for every chat at once)
    # and the lock guarding them; see ``_deleting_tree`` / ``_chat_alive``.
    _tree_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock, init=False, repr=False
    )
    _deleting: Counter[str] = field(default_factory=Counter, init=False, repr=False)
    _deleting_all: int = field(default=0, init=False, repr=False)
    # One mode cascade at a time (``switch_mode``, and a task's catch-up in
    # ``run_child``): two interleaved ones could leave a task on the mode the
    # chat was switched away from. Taken before a chat's start lock.
    _mode_lock: asyncio.Lock = field(
        default_factory=asyncio.Lock, init=False, repr=False
    )
    # The spawns with a task leg under way (``run_child``), by spawn id, and
    # whether a rewind has cut the spawn out of its chat since: that leg
    # starts nothing more and reports nothing.
    _task_legs: dict[str, bool] = field(default_factory=dict, init=False, repr=False)

    # Watches what runs in ``workspaces`` and keeps the records of what ended.
    processes: ProcessWatcher = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.processes = ProcessWatcher(self)
        self.workspaces.on_close = self.processes.closing

    @property
    def session(self) -> Session:
        return self.store.session

    @property
    def supervisor(self) -> RunSupervisor:
        """The process-wide run supervisor (lazily constructed)."""
        if self._supervisor is None:
            from ..supervisor import RunSupervisor

            self._supervisor = RunSupervisor(self)
        return self._supervisor

    @property
    def bus(self) -> EventHub:
        """The process-wide lifecycle event bus (lazily constructed).

        Per-process, like the supervisor: under multiple uvicorn workers each
        process fans out only its own lifecycle facts.
        """
        if self._bus is None:
            from ..supervisor import EventHub

            self._bus = EventHub()
        return self._bus

    def emit(self, event: str, data: Mapping[str, object]) -> None:
        """Publish one lifecycle fact to the bus, pre-encoded as an SSE dict.

        ``data`` is the event's payload type from
        :data:`~lovia.web.sse.LIFECYCLE_EVENTS` — small JSON facts (ids,
        status, title), never the per-token stream, which stays on each run's
        own hub.
        """
        self.bus.publish(frame(event, data))

    # Deleting a chat vs registering something that must die with it — a run
    # in it, a task under it. Both sides hold ``_tree_lock`` while they decide,
    # so a registration either lands before the delete reads the tree (and is
    # stopped with it) or sees the mark and backs off.

    @asynccontextmanager
    async def _deleting_tree(self, session_id: str) -> AsyncIterator[Sequence[str]]:
        """Mark ``session_id`` and its task sessions as being deleted for the
        block; yields them. The mark is counted, so overlapping deletes of one
        chat lift it only when the last one ends."""
        async with self._tree_lock:
            tree = await self.store.task_tree(session_id)
            self._deleting.update(tree)
        try:
            yield tree
        finally:
            self._deleting.subtract(tree)
            for sid in tree:
                if self._deleting[sid] <= 0:
                    del self._deleting[sid]

    @asynccontextmanager
    async def _deleting_every_chat(self) -> AsyncIterator[None]:
        """``_deleting_tree`` for every chat at once (``DELETE /api/sessions``)."""
        async with self._tree_lock:
            self._deleting_all += 1
        try:
            yield
        finally:
            self._deleting_all -= 1

    @asynccontextmanager
    async def _chat_alive(
        self, session_id: str, *, stored: bool = True
    ) -> AsyncIterator[bool]:
        """Whether ``session_id`` is not being deleted and (with ``stored``)
        still stored — held for the block, so register the run or task inside
        it. ``stored=False`` is for a caller that may create the chat."""
        async with self._tree_lock:
            yield (
                not self._deleting_all
                and session_id not in self._deleting
                and (not stored or await self.store.get(session_id) is not None)
            )

    @asynccontextmanager
    async def lifespan(self, _app: Any = None) -> AsyncIterator[None]:
        """Run the API's background machinery for the app's lifetime.

        On entry: settles runs a dead process left "running", removes the
        folders no chat claims, starts the schedule poller, the process
        watcher and the ``ask_human`` bridge. On exit: winds down live
        runs cooperatively (leaving resumable checkpoints), closes chat
        workspaces with their background processes, and ends ``/api/events``
        streams.

        :func:`~lovia.web.create_app` enters it as part of the app's lifespan.
        """
        from ..scheduler import Scheduler
        from ..waiting import settle_leftovers

        await self.store.sweep_stale_runs()
        await settle_leftovers(self)
        await self._sweep_folders()
        sweeper = asyncio.create_task(self._sweep_hourly())
        watcher = asyncio.create_task(self.processes.run())
        scheduler = Scheduler(self, poll_interval=self.scheduler_poll)
        scheduler.start()
        if self.questions is not None:
            self.questions.on_change = self._question_changed
            self.questions.start()
        if self.elicitations is not None:
            self.elicitations.publish = self._elicitation
        try:
            yield
        finally:
            sweeper.cancel()
            with suppress(asyncio.CancelledError):
                await sweeper
            if self.questions is not None:
                # A chat's run parked on a question suspends, so the question
                # outlives the restart (a task's is cancelled: nothing would
                # resume it). Before supervisor shutdown: cancelling the rest
                # lets their runs wind down instead of being killed.
                for sid, ctrl in self.supervisor:
                    if not ctrl.is_task:
                        self.questions.suspend_session(sid)
                await self.questions.aclose()
            await scheduler.stop()
            # Before the runs wind down, like the scheduler: a command that
            # exits now must not wake a chat. The watcher itself goes on
            # recording until the runs are down.
            await self.processes.silence()
            await self.supervisor.shutdown()
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
            if self.config_runtime is not None:
                # The MCP connections chats kept between their runs.
                await self.config_runtime.mcp.close()
            # After the runs: workspace processes deliberately outlive run
            # ends, so only this closes them (kill -9 orphans them) — and
            # records what they wrote.
            await self.workspaces.aclose()
            if self.workspace_switch is not None:
                # After their sessions: the connections chats there shared.
                await self.workspace_switch.aclose()
            if self._bus is not None:
                self._bus.close()

    async def _sweep_folders(self) -> None:
        await self.store.sweep_attachments()
        await self.store.sweep_process_logs()

    async def _sweep_hourly(self) -> None:
        """Sweep the chats' folders every hour (the lifespan swept once before
        serving): a server that never restarts still lets go of drafts never
        sent, of folders a held file kept from a delete, and of the oldest
        process records."""
        while True:
            await asyncio.sleep(_SWEEP_EVERY)
            try:
                await self._sweep_folders()
            except Exception as exc:  # noqa: BLE001 — the next hour tries again
                log.warning("sweeping the chats' folders failed: %s", exc)

    def fresh_budget(self) -> RunBudget | None:
        """A per-run copy of ``budget`` (``None`` when unset), so a ``RunBudget``'s
        wall-clock/tool-call state never bleeds between runs — the same reason
        :func:`~lovia.agent_tool.agent_as_tool` copies its budget per invocation."""
        return replace(self.budget) if self.budget is not None else None

    # ------------------------------------------------- workspace binding -

    def effective_mode(self, mode: str | None) -> str | None:
        """The mode a chat storing ``mode`` runs in; None: the agent's own."""
        switch = self.workspace_switch
        if switch is None or mode is None:
            return None
        return switch.effective(mode)

    def admit_root(self, agent: Agent[Any], root: str | Path) -> Path:
        """``root`` resolved, once this server lets ``agent``'s chats work
        there — else a 409 naming the constraint. The switch's ``general``
        directory is created here, on first use."""
        switch = self.workspace_switch
        own = own_root(agent)
        path = Path(root).expanduser()
        if not path.is_absolute():
            raise WebError(
                400,
                "invalid_request",
                f"workspace {str(root)!r} is not an absolute path",
                hint="give the full path, e.g. /home/me/project or ~/project",
            )
        path = path.resolve()
        why = (
            switch.refusal(path, own)
            if switch is not None
            else (
                None if path == own else "this server keeps every chat in its directory"
            )
        )
        if why is not None:
            raise WebError(
                409, "workspace_not_allowed", f"{path} is not allowed", hint=why
            )
        if switch is not None and path == switch.general:
            path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            raise WebError(
                409,
                "workspace_missing",
                f"{path} is not a directory",
                hint="it was moved or deleted; start a new chat in another directory",
            )
        return path

    def admit(
        self, agent: Agent[Any], root: str | Path, mode: str | None = None
    ) -> str:
        """``root`` as a chat stores it, once this server lets ``agent``'s
        chats work there — else a 409 naming the constraint.

        A local directory goes through :meth:`admit_root`. A remote location
        (:class:`~lovia.web.workspaces.WorkspaceRef`) is checked against the
        switch's ``remotes``, and that the workspace a run would be given
        there can be built at all — in ``mode``, the one the chat runs in,
        since ``build`` decides per mode what a workspace carries. Whether
        the directory exists over there is found out when a session opens:
        asking now would mean a round trip to the host on every run.
        """
        ref = WorkspaceRef.parse(str(root))
        if not ref.remote:
            return self.admit_root(agent, root).as_posix()
        switch = self.workspace_switch
        why = (
            switch.remote_refusal(ref)
            if switch is not None
            else "this server keeps every chat in its directory"
        )
        if why is not None:
            raise WebError(
                409, "workspace_not_allowed", f"{ref.key} is not allowed", hint=why
            )
        assert switch is not None
        try:
            switch.remote_host(ref)
        except UserError as exc:
            raise WebError.from_exc(400, "invalid_request", exc) from exc
        try:
            # The workspace a run there is given, in this mode, built and
            # thrown away. Whatever cannot be built (a sandboxing executor that would be
            # left behind) is refused here, by the same code the run uses,
            # so the two cannot come to disagree.
            self.effective_agent(agent, ChatBinding(ref.key, mode), hooks=False)
        except UserError as exc:
            raise WebError.from_exc(409, "workspace_not_allowed", exc) from exc
        return ref.key

    async def admit_new(self, agent: Agent[Any], root: str) -> str:
        """:meth:`admit` for a location being added to the list. A remote one
        is looked up on its host first: the directory must exist there, and
        the key stored is its resolved path — so one directory is one entry."""
        key = self.admit(agent, root)
        ref = WorkspaceRef.parse(key)
        if not ref.remote:
            return key
        assert self.workspace_switch is not None
        host = self.workspace_switch.remote_host(ref)
        try:
            resolved = await host.resolve_root(ref.root)
        except (UserError, OSError) as exc:  # not there, or not ours to look at
            raise WebError.from_exc(404, "file_not_found", exc) from exc
        except WorkspaceError as exc:
            raise WebError.from_exc(502, "workspace_unreachable", exc) from exc
        return replace(ref, root=resolved).key

    def new_chat_binding(
        self, agent: Agent[Any], mode: str | None, root: str | Path | None = None
    ) -> ChatBinding:
        """The binding to store on a new chat of ``agent``.

        ``root`` (checked by :meth:`admit`) defaults to the agent's own;
        ``mode`` is stored as given (an inherited None stays None: the
        agent's own policy) — both None-free only with a switch.
        """
        own = own_root(agent)
        if own is None:
            return ChatBinding(None, None)
        if self.workspace_switch is None:
            return ChatBinding(own.as_posix(), None)
        where = own.as_posix() if root is None else self.admit(agent, root, mode)
        return ChatBinding(where, mode)

    def requested_binding(
        self, agent: Agent[Any], mode: str | None, root: str | None
    ) -> ChatBinding:
        """:meth:`new_chat_binding` for a directory and mode a client asked
        for, which must be ones this server offers — else a 400."""
        switch = self.workspace_switch
        if mode is not None and (switch is None or mode not in switch.modes):
            offered = ", ".join(switch.modes) if switch else "none"
            raise WebError(
                400,
                "invalid_request",
                f"mode {mode!r} is not available on this server",
                hint=f"offered: {offered}",
            )
        if root is not None and switch is None:
            raise WebError(
                400,
                "invalid_request",
                "this server doesn't let a chat pick its directory",
                hint="leave out the workspace: chats work in the agent's own",
            )
        return self.new_chat_binding(agent, mode, root)

    def chat_binding(self, agent: Agent[Any], meta: ChatMeta | None) -> ChatBinding:
        """Where and how a stored chat of ``agent`` runs, checked against
        this server's constraints now (a 409 when its directory isn't
        allowed — a chat is never moved). A chat stored with no directory
        (from before chats had one) runs in the agent's own. The mode is the
        one the run gets: capped to what this server offers."""
        own = own_root(agent)
        if own is None:
            return ChatBinding(None, None)
        stored = meta.workspace_root if meta is not None else None
        if self.workspace_switch is None:
            # Every chat works in the agent's own directory here; one stored
            # elsewhere (by a server that had a switch, or an agent since
            # moved) is refused like any other, never run in this one.
            if stored is not None:
                self.admit(agent, stored)
            return ChatBinding(own.as_posix(), None)
        mode = self.effective_mode(meta.workspace_mode if meta is not None else None)
        where = own.as_posix() if stored is None else self.admit(agent, stored, mode)
        return ChatBinding(where, mode)

    def project_of(self, binding: ChatBinding) -> str | None:
        """The project a chat with ``binding`` belongs to — its directory's
        key — or ``None``: no workspace, or the switch's "General" catch-all.
        What a run's memory is scoped by (:func:`~lovia.web.run_deps.chat_project`)."""
        root = binding.root
        if root is None:
            return None
        switch = self.workspace_switch
        if switch is not None and switch.general is not None:
            if not WorkspaceRef.parse(root).remote and Path(root) == switch.general:
                return None
        return root

    def effective_agent(
        self, agent: Agent[Any], binding: ChatBinding, *, hooks: bool = True
    ) -> Agent[Any]:
        """``agent`` as a run of a chat with ``binding`` uses it.

        The agent gets ``agent_for`` for the chat's directory, then its
        workspace rebuilt there in the chat's mode (capped to what this
        server offers). Unchanged without a switch; an agent whose workspace isn't a plain ``LocalWorkspace``
        (a custom backend) keeps its own. The original is never touched.

        A chat at a remote location gets ``agent_for_remote`` instead of
        ``agent_for`` (which reads the project's files on this machine), and
        the same policy on a ``RemoteWorkspace`` there.

        ``hooks=False`` leaves the two project hooks out: the same workspace
        gets built, for a caller that only wants to know it can be (the hooks
        read disk on every call, and belong to the run).
        """
        switch = self.workspace_switch
        if switch is None:
            return agent
        ref = WorkspaceRef.parse(binding.root) if binding.root is not None else None
        mode = cast("WorkspaceMode | None", self.effective_mode(binding.mode))
        source = agent
        # A session binding (a self-cloned subagent's) → its config: the
        # rebuilt workspace opens a session of its own.
        base = workspace_config(agent)
        workspace: Any
        if base is None:
            return agent
        if ref is not None and ref.remote:
            if hooks and switch.agent_for_remote is not None:
                agent = switch.agent_for_remote(agent, ref)
            workspace = switch.remote_workspace(source, ref, mode)
        else:
            where = Path(ref.root) if ref is not None else resolve_root(base.root)
            if hooks and switch.agent_for is not None:
                agent = switch.agent_for(agent, where)
            workspace = switch.workspace(source, where, mode)
        return with_workspace(agent, workspace)

    def at_root(self, agent: Agent[Any], binding: ChatBinding) -> Agent[Any]:
        """``agent`` with its workspace moved to the chat's directory, and
        nothing else: what attachments resolve against, what an approval is
        remembered under, and the agent a ``run_deps`` hook is shown, before
        the run binds the whole thing."""
        base = workspace_config(agent)
        if base is None or binding.root is None:
            return agent
        ref = WorkspaceRef.parse(binding.root)
        if not ref.remote:
            return with_workspace(agent, replace(base, root=binding.root))
        switch = self.workspace_switch
        if switch is None or switch.remote_refusal(ref) is not None:
            return agent  # not a place this server opens; the run says so
        return with_workspace(agent, switch.remote_workspace(agent, ref, None))

    def run_snapshot(self, session_id: str | None) -> ChatBinding | None:
        """The binding of the run live in ``session_id``, read now; None when
        none is.

        Take it before the first ``await`` of whatever creates a chat from
        that run: a stop meanwhile removes the run, and its binding with it.
        """
        if session_id is not None and self._supervisor is not None:
            ctrl = self._supervisor.get(session_id)
            if ctrl is not None:
                return ctrl.binding
        return None

    @staticmethod
    def inherited(snapshot: ChatBinding | None, meta: ChatMeta | None) -> ChatBinding:
        """The binding a chat created from that run inherits: the one the run
        works under now — a ``None`` mode (the agent's own policy) included,
        and a switch it took mid-run, never one still waiting for the next
        run — else the chat's stored one (an empty binding without a chat:
        the agent's own)."""
        if snapshot is not None:
            return snapshot
        if meta is None:
            return ChatBinding(None, None)
        return ChatBinding(meta.workspace_root, meta.workspace_mode)

    async def associate(
        self, session_ids: Sequence[str], root: str
    ) -> tuple[str, Sequence[str]]:
        """Bind the chats of ``session_ids`` that have no directory yet to
        ``root`` — checked for each chat's agent first, so a refusal binds
        none. Returns the resolved root and the chats it bound; announces
        each on the event stream.

        A chat with a live run (a schedule fire or task report, which run an
        unbound chat in the agent's own directory) can't be bound elsewhere
        under it: its tools would stay there while the Files panel and new
        attachments moved. Checked under each chat's start lock, so no run
        starts between the check and the write."""
        metas = [m for m in [await self.store.get(s) for s in session_ids] if m]
        if not metas:
            raise WebError(404, "session_not_found", "session not found")
        resolved = ""
        for meta in metas:
            agent = self.pick(self.agent_of(meta))
            resolved = self.admit(agent, root)
        async with AsyncExitStack() as locks:
            # One order for every caller: two overlapping batches can't
            # each hold a lock the other waits for.
            for sid in sorted({m.id for m in metas}):
                await locks.enter_async_context(self.supervisor._start_lock(sid))
            for meta in metas:
                ctrl = self.supervisor.get(meta.id)
                if ctrl is not None and ctrl.binding.root != resolved:
                    raise WebError(
                        409,
                        "run_active",
                        "a run is active in this chat, in another directory",
                        hint="stop it (or let it finish), then link the chat",
                    )
            bound = await self.store.associate([m.id for m in metas], resolved)
        if bound:
            await self.store.touch_workspace(resolved)
        for sid in bound:
            now = await self.store.get(sid)
            if now is not None:
                self.emit_workspace(now)
        return resolved, bound

    async def grant_owner(self, session_id: str) -> tuple[str, str | None]:
        """Whose remembered approvals a chat's runs use — the chat at the top
        of its task tree — and the agent key that chat's runs are served
        under (:meth:`agent_of`). A task works for the chat that spawned it,
        in its directory, so an "always allow" given in either holds for
        both, and for siblings."""
        meta = await self.store.get(session_id)
        owner, seen = session_id, {session_id}
        while meta is not None and meta.parent_id and meta.parent_id not in seen:
            parent = await self.store.get(meta.parent_id)
            if parent is None:  # being deleted, with its tasks
                break
            owner, meta = parent.id, parent
            seen.add(owner)
        return owner, self.agent_of(meta)

    async def switch_mode(self, session_id: str, mode: str | None) -> None:
        """Store ``mode`` for the chat and every task under it, bringing each
        live run onto it (:meth:`RunSupervisor.retune`): a task works for its
        chat, under the chat's permissions. Each task is announced; the chat
        itself is its caller's to announce. Switches run one at a time, so the
        last one applies to the whole tree."""
        async with self._mode_lock:
            await self._switch_tree(session_id, mode)

    async def _switch_tree(self, session_id: str, mode: str | None) -> None:
        from ..waiting import find_waiting, resume_waiting

        await self.store.set_workspace_mode(session_id, mode)
        await self.supervisor.retune(session_id)
        # A run suspended on a card resumes under the new mode, which judges
        # the call again (as a live run's card is, see recheck_pending): run,
        # refused, or asked again, live.
        if (waiting := await find_waiting(self, session_id)) is not None:
            try:
                await resume_waiting(self, waiting)
            except Exception as exc:  # noqa: BLE001 — the switch itself stands
                log.warning(
                    "could not resume %s after a mode switch: %s", session_id, exc
                )
        for task in await self.store.list_children(session_id):
            await self._switch_tree(task.id, mode)
            if (moved := await self.store.get(task.id)) is not None:
                self.emit_workspace(moved)

    def _question_changed(self, session_id: str) -> None:
        """A live run's ask_human question started or stopped waiting: say so
        (``run_status``), as for an approval, so pages refetch the runs and
        see it in ``waits_on``."""
        ctrl = self.supervisor.get(session_id)
        if ctrl is not None:
            self.emit(
                "run_status",
                RunStatusData(
                    session_id=session_id, run_id=ctrl.record_id, status=ctrl.status
                ),
            )

    def _elicitation(
        self, session_id: str, frame: "ElicitationAsked | ElicitationResolved"
    ) -> None:
        """An MCP server's question to the user opened or closed: its frame
        goes to the chat's run, and pages hear that what the run waits on
        changed (``run_status``), as for a question."""
        ctrl = self.supervisor.get(session_id)
        if ctrl is not None:
            ctrl.announce(frame)
        self._question_changed(session_id)

    def emit_workspace(self, meta: ChatMeta) -> None:
        """Announce a chat's binding (``session_workspace_changed``)."""
        self.emit(
            "session_workspace_changed",
            SessionWorkspaceChangedData(
                session_id=meta.id,
                workspace_mode=meta.workspace_mode,
                workspace_mode_rev=meta.workspace_mode_rev,
                workspace_root=meta.workspace_root,
            ),
        )

    @property
    def default_agent(self) -> str | None:
        """The agent a request that names none gets: the first served."""
        return next(iter(self.agents), None)

    def pick(self, name: str | None) -> Agent[Any]:
        """Resolve an agent by name; ``None`` is the default agent."""
        if name is None:
            name = self.default_agent
            if name is None:
                raise WebError(404, "agent_not_found", "no agent is served")
        if name not in self.agents:
            raise WebError(404, "agent_not_found", f"unknown agent {name!r}")
        return self.agents[name]

    def agent_of(self, meta: ChatMeta | None) -> str | None:
        """The agent a stored chat runs on: the one it was created with,
        else — that one no longer served — the default."""
        if meta is not None and meta.agent in self.agents:
            return meta.agent
        return self.default_agent

    def check_chat_model(self, model: str) -> None:
        """Refuse a model a chat asks for that this server can't put it on:
        only ``default_app`` — which has models to pick from — lets a chat
        pick one."""
        runtime = self.models
        if runtime is None:
            raise WebError(
                404,
                "feature_unavailable",
                "this server doesn't let chats pick a model",
            )
        if runtime.config.profile(model) is None:
            known = ", ".join(p.id for p in runtime.config.models)
            raise WebError(
                400,
                "invalid_request",
                f"unknown model {model!r}",
                hint=f"choose one of: {known}",
            )

    def run_model(self, model: str | None) -> str | None:
        """The model a run of a chat that picked ``model`` is on, by id: the
        default's for a chat that picked none (None on a server with no
        models to pick from). What a fork is pinned to: the default may
        change while it works."""
        runtime = self.models
        if runtime is None:
            return model
        # A pick that is gone runs on the default too (``on_chat_model``).
        known = model if runtime.config.profile(model) is not None else None
        return known or runtime.config.roles.chat

    def model_labels(self) -> dict[str, str]:
        """A run record's ``model`` → the name Settings → Models gives it;
        empty on a server with no model settings."""
        if self.models is None:
            return {}
        # A run names its model without the vendor prefix a profile may carry.
        return {
            p.model.split(":", 1)[-1]: p.display_name for p in self.models.config.models
        }

    def on_chat_model(self, agent: Agent[Any], model: str | None) -> Agent[Any]:
        """``agent`` on the model a chat picked; unchanged for a chat that
        picked none, or whose pick is gone or is the default. A pick that
        can't be run on (its key cleared since) is refused, saying why."""
        runtime = self.models
        if runtime is None or model is None:
            return agent
        try:
            return runtime.on_model(agent, model)
        except UserError as exc:
            raise WebError.from_exc(400, "invalid_request", exc) from exc

    def max_turns_for(self, agent: str) -> int:
        """The turn limit for a run of the agent served as ``agent``."""
        limit = self.max_turns
        return limit if isinstance(limit, int) else limit.get(agent, DEFAULT_MAX_TURNS)

    def name_of(self, agent: Agent[Any]) -> str:
        """The registry key an agent is served under — the API-facing identity.

        ``create_app({"alpha": Agent(name="bot")})`` serves the agent as
        "alpha": that key is what ``pick``/AgentInfo/session metadata all speak,
        so anything persisted or displayed must use it, never ``agent.name``
        (which is only the agent's internal self-identity).
        """
        for name, a in self.agents.items():
            if a is agent:
                return name
        return agent.name  # unregistered (shouldn't happen) — best effort

    def schedule_title(
        self, session_id: str, user_msg: str, output: Any, agent_name: str
    ) -> None:
        """Generate a chat title in the background; failures never propagate."""
        # Settings → Models can turn them off too: the aux role's Off.
        if not self.titles or (
            self.models is not None and self.models.config.roles.aux is False
        ):
            return
        # The provisional title the session was inserted with. The generated
        # title is only applied if this is still in place — see _run_title.
        provisional = provisional_title(user_msg).strip()[:120]
        task = asyncio.create_task(
            self._run_title(session_id, user_msg, output, agent_name, provisional)
        )
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _run_title(
        self,
        session_id: str,
        user_msg: str,
        output: Any,
        agent_name: str,
        provisional: str,
    ) -> None:
        model = self.title_model or self.agents[agent_name].model
        if model is None:  # pragma: no cover - a just-run agent has a model
            log.warning(
                "title generation for %s skipped: agent %r has no model",
                session_id,
                agent_name,
            )
            return
        try:
            title = await generate_title(user_msg, output, model=model)
            # Compare-and-set: skip if the user renamed the chat meanwhile.
            await self.store.set_title_if_unchanged(
                session_id, title, expected=provisional
            )
            # Emit whatever title actually stuck (the generated one, or the
            # user's rename the CAS protected) so sidebars catch up either way.
            meta = await self.store.get(session_id)
            if meta is not None and meta.title:
                self.emit(
                    "session_retitled",
                    SessionRetitledData(session_id=session_id, title=meta.title),
                )
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("title generation for %s failed: %s", session_id, exc)

    def transcriber(self) -> TranscribeFn | None:
        """The transcriber voice input uses right now; None when it is off.

        One answer for the route and for ``features.transcription``. An app
        configured in Settings asks its configuration each time, so a save
        takes effect on the next take.
        """
        if self.config_runtime is not None:
            return self.config_runtime.transcriber()
        return self.transcribe

    def take_seconds(self) -> int | None:
        """The longest take the configured service accepts, where known."""
        if self.config_runtime is not None:
            return self.config_runtime.take_seconds()
        return None

    def chat_agent(
        self, agent: Agent[Any], meta: ChatMeta | None, *, fork: bool = False
    ) -> Agent[Any]:
        """``agent`` as a run of the chat ``meta`` uses it: told it may end
        an answer with ``#ask`` links while follow-ups are on, unless the
        chat is a task's, whose answer is a report to its parent. A fork is
        told all the same: its prompt must stay its parent's, byte for byte,
        to read the parent's provider cache."""
        if meta is not None and meta.parent_id and not fork:
            return agent
        runtime = self.config_runtime
        on = runtime.config.assistant.followups if runtime else self.followups
        return with_ask_links(agent) if on else agent
