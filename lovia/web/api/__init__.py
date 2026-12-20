"""The decoupled JSON + SSE API for lovia agents.

:func:`build_api_router` returns the UI-free :class:`fastapi.APIRouter` that
:func:`~lovia.web.create_app` serves (the ``/api/...`` routes). Internal: to serve the
API without the page, use ``create_app(agent, ui=False)``.
"""

from __future__ import annotations

try:
    from fastapi import APIRouter
except ImportError as exc:  # pragma: no cover - depends on optional env
    from .._deps import raise_missing_web_extra

    raise_missing_web_extra(exc)

from ... import __version__
from .. import desktop
from ..schemas import (
    DesktopInfo,
    Features,
    ServerInfo,
    UpdateInfo,
    WorkspaceModesInfo,
)
from .agents import build_agents_router
from .attachments import build_attachments_router
from .chat import build_chat_router
from .deps import RouterDeps
from .events import build_events_router
from .memory import build_memory_router, memory_plugin
from .routing import GuardedRoute
from .schedules import build_schedules_router
from .sessions import build_sessions_router
from .transcribe import build_transcribe_router
from ..workspaces import files_config
from .workspace import build_workspace_router
from .workspaces import build_workspaces_router

__all__ = ["RouterDeps", "build_api_router"]


def _workspace_modes(deps: RouterDeps) -> WorkspaceModesInfo | None:
    switch = deps.workspace_switch
    if switch is None:
        return None
    default: str | None = switch.default_mode
    runtime = deps.config_runtime
    if runtime is not None:
        # The CLI's follows Settings, as this server runs it.
        default = runtime.deployment.effective_mode(runtime.config.assistant.mode)
    if default is not None:
        default = switch.effective(default)
    # A chat with no mode stored runs on the agent's own workspace. The CLI
    # builds that one in the default mode, so it can say which; an embedder's
    # may carry a custom policy no mode name describes.
    own = default if runtime is not None else None
    return WorkspaceModesInfo(modes=list(switch.modes), default=default, own=own)


def build_api_router(deps: RouterDeps) -> APIRouter:
    """Assemble the complete JSON + SSE API (no HTML UI)."""
    router = APIRouter(route_class=GuardedRoute)
    # default_app(originals=True) on an on-disk database: the files' earlier
    # versions (lovia/web/originals.py).
    runtime = deps.config_runtime
    kept = runtime.originals if runtime is not None else None
    originals = kept.store if kept is not None else None

    @router.get("/api/info", response_model=ServerInfo)
    async def info() -> ServerInfo:
        update = None
        if deps.update is not None:
            deps.update.refresh_soon()  # the next read has the answer
            found = deps.update.cached()
            if found is not None:
                update = UpdateInfo(latest=found.latest, command=found.command)
        return ServerInfo(
            title=deps.title,
            agents=list(deps.agents),
            default_agent=deps.default_agent,
            version=__version__,
            # False only in the CLI's not-yet-configured state (no served
            # agents): the UI then shows the first-run setup instead of chat.
            configured=bool(deps.agents),
            take_seconds=deps.take_seconds(),
            features=Features(
                checkpointing=deps.store.checkpointer is not None,
                titles=deps.titles,
                transcription=deps.transcriber() is not None,
                workspace=any(
                    files_config(a) is not None for a in deps.agents.values()
                ),
                memory=any(memory_plugin(a) is not None for a in deps.agents.values()),
                rewind=hasattr(deps.session, "rewind"),
                settings=deps.config_runtime is not None,
                chat_model=deps.models is not None,
                workspace_switch=deps.workspace_switch is not None,
                originals=originals is not None,
                extensions=deps.extensions,
                restart=deps.restart,
            ),
            workspace_modes=_workspace_modes(deps),
            desktop=(
                DesktopInfo(reveal=desktop.reveal_kind(), edit=desktop.can_edit())
                if deps.desktop
                else None
            ),
            update=update,
        )

    if deps.models is not None:
        from .config import (
            ConfigDocument,
            build_assistant_router,
            build_models_router,
        )

        document = ConfigDocument(deps.models)
        router.include_router(build_models_router(document))
        if deps.config_runtime is not None:
            router.include_router(
                build_assistant_router(document, deps.config_runtime, deps)
            )
    router.include_router(build_agents_router(deps))
    router.include_router(build_chat_router(deps))
    router.include_router(build_events_router(deps))
    router.include_router(build_sessions_router(deps))
    router.include_router(build_attachments_router(deps))
    router.include_router(build_schedules_router(deps))
    counter = None
    if originals is not None:
        from ..originals import Baselines, build_originals_router

        router.include_router(build_originals_router(originals, deps))
        counter = Baselines(originals, deps).counter
    router.include_router(build_workspace_router(deps, counter))
    router.include_router(build_workspaces_router(deps))
    router.include_router(build_memory_router(deps))
    router.include_router(build_transcribe_router(deps))
    return router
