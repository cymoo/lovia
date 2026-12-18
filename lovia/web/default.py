"""``default_app``: the app ``lovia web`` serves, as a function.

:func:`~lovia.web.create_app` serves the agent you built, as you built it.
This builds the ready-made one instead — configured in the browser, saved in
a home directory — and takes the same handful of switches the CLI does, plus
``customize`` for what the CLI can't express.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI

from ..agent import Agent
from ..exceptions import UserError
from ..reliability import RunBudget
from ..tools import HumanChannel
from ..tracing import Tracer
from ..workspace.types import WorkspaceMode
from . import awake
from . import config as webconfig
from .app import Lifespan, _around, create_app
from .builder import Customize, Deployment
from .config.skills import ExtensionSkills
from .elicitations import Elicitations
from .originals import originals_root, sweeping
from .run_deps import RunDepsFn
from .store import ChatStore
from .ui import ChatUI
from .workspaces import WorkspaceSwitch

# An unanswered approval card or question suspends its run after this long:
# the slot is freed and nothing is lost, since answering the card later
# resumes the run. Someone watching answers within a minute; anyone else
# answers whenever.
SUSPEND_AFTER = 60

# What an MCP server asks in the middle of a call waits this long for its
# answer. Longer than a suspension's minute because it is lost afterwards,
# not kept: long enough to go and look a path up, short enough that a run
# nobody watches gives its slot back.
ELICITATION_TIMEOUT = 600


def _keep_awake(runtime: webconfig.ConfigRuntime) -> Lifespan:
    """Settings → General's Keep awake, as a lifespan around the app's own:
    while it is on and a run is working, the machine doesn't sleep on idle.
    A run that waits on a person (an approval, a question) is not working —
    whoever walked away from it should find the machine asleep."""

    def working(app: FastAPI) -> bool:
        deps = app.state.deps
        return any(
            ctrl.status == "running"
            and ctrl.pending_approval is None
            and (deps.questions is None or deps.questions.pending(sid) is None)
            for sid, ctrl in deps.supervisor
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(
            awake.keep_awake(lambda: runtime.config.keep_awake and working(app))
        )
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return lifespan


def default_app(
    *,
    home: str | Path = webconfig.DEFAULT_HOME,
    workspace: str | Path | None = ".",
    readonly: bool = False,
    lock_workspace: bool = False,
    db_path: str | Path | None = None,
    originals: bool = True,
    customize: Customize | None = None,
    title: str = "lovia",
    budget: RunBudget | None = None,
    max_background_runs: int = 8,
    token: str | None = None,
    auth: Callable[..., Any] | None = None,
    desktop: bool | None = None,
    ui: bool | ChatUI = True,
    cors_origins: Sequence[str] | None = None,
    lifespan: Lifespan | None = None,
    run_deps: RunDepsFn | None = None,
    tracer: Tracer | None = None,
    extension_skills: Sequence[ExtensionSkills] = (),
) -> FastAPI:
    """Build the app ``lovia web`` serves: its assistant, Settings and all.

    The first five arguments are the CLI's own switches:

    * ``home`` — where ``config.json``, the chat history and memory live
      (``--home``). It becomes lovia's own directory: owner-only, with a
      ``*`` ``.gitignore``.
    * ``workspace`` — the directory new chats work in (``DIR``); ``None``
      for no filesystem or shell at all (``--no-workspace``).
    * ``readonly`` — every run is read-only, whatever Settings says
      (``--readonly``).
    * ``lock_workspace`` — every chat stays in ``workspace``
      (``--lock-workspace``).
    * ``db_path`` — the chat history file (``--db``); default
      ``<home>/lovia.db``.

    ``originals`` keeps what a file held before the assistant first wrote
    it in a message, in ``<db_path>.originals/``; ``False`` keeps nothing.

    ``customize`` is the seam for the rest: it is handed each agent the
    configuration builds — the assistant, ``lovia``, and its background
    child, ``lovia.sub`` — and returns the one to serve, under the same
    name (``agent.clone(tools=[*agent.tools, mine])``). It runs at start and
    again after every save in Settings. Its base ``instructions``, its
    workspace and its ``Skills`` are rebuilt for each chat, so add tools,
    plugins, hooks or instruction fragments: an agent that replaced one of
    those three is refused (:class:`UserError`).

    ``extension_skills`` is what ``Extensions.app_options()`` hands over:
    lovia's own skill directory (how to write an extension), then those
    extensions ship, read after every other.

    The remaining arguments are :func:`~lovia.web.create_app`'s, unchanged:
    ``budget`` and ``max_background_runs`` cap spend and concurrency, and
    no save in Settings changes them. What a chat may do beyond them — turn
    limits, follow-ups, permission modes, models — comes from
    ``config.json``, edited in Settings. Until a
    model is configured the app serves the setup screen.
    """
    # Absolute, so both name one place whatever the working directory
    # becomes: the agent is rebuilt from them on every save in Settings.
    home = Path(home).expanduser().absolute()
    if workspace is not None:
        workspace = Path(workspace).expanduser().absolute()
    webconfig.protect_home(home)
    loaded = webconfig.load_active(home)
    store = ChatStore.sqlite(db_path if db_path is not None else home / "lovia.db")
    deployment = Deployment(
        workspace=None if workspace is None else str(workspace),
        readonly=readonly,
        lock_workspace=lock_workspace,
        home=home,
        originals=originals_root(store) if originals else None,
    )
    question_channel = HumanChannel()
    elicitations = Elicitations(timeout=ELICITATION_TIMEOUT)
    runtime = webconfig.ConfigRuntime(
        deployment=deployment,
        loaded=loaded,
        store=store,
        question_channel=question_channel,
        elicitations=elicitations,
        customize=customize,
        extension_skills=extension_skills,
    )
    workspaces: WorkspaceSwitch | None = None
    if deployment.workspace is not None:
        roots = deployment.roots()
        workspaces = WorkspaceSwitch(
            roots=roots,
            modes=cast("tuple[WorkspaceMode, ...]", deployment.modes()),
            build=runtime.workspace_for,
            agent_for=runtime.agent_for,
            general=deployment.general_workspace() if roots == "any" else None,
            remotes=deployment.remotes(),
            agent_for_remote=runtime.agent_for_remote,
        )
    agents: dict[str, Agent[Any]] = {}
    aux_model = None
    if runtime.configured:
        # The same build a save in Settings uses, so the two can't drift.
        # Eager, so a vendor-prefix typo surfaces now, not on the first chat.
        try:
            agents, aux_model = runtime.build()
        except ValueError as exc:
            raise UserError(str(exc)) from exc
    if awake.supported():
        runtime.keeps_awake = True
        mine = _keep_awake(runtime)
        lifespan = mine if lifespan is None else _around(lifespan, mine)
    if runtime.originals is not None:
        mine = sweeping(runtime.originals.store, store)
        lifespan = mine if lifespan is None else _around(lifespan, mine)
    return create_app(
        agents,
        title=title,
        store=store,
        max_turns=runtime.max_turns(),
        budget=budget,
        max_background_runs=max_background_runs,
        token=token,
        auth=auth,
        desktop=desktop,
        title_model=aux_model,
        suspend_after=SUSPEND_AFTER,
        question_channel=question_channel,
        elicitations=elicitations,
        ui=ui,
        cors_origins=cors_origins,
        lifespan=lifespan,
        run_deps=run_deps,
        tracer=tracer,
        config_runtime=runtime,
        workspaces=workspaces,
    )
