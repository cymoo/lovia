"""Optional web layer: serve any lovia agent over HTTP + SSE plus a chat UI.

Install with ``pip install lovia[web]``. The module is fully decoupled from
``lovia`` core: nothing in ``lovia`` imports ``lovia.web`` automatically, so
agents that don't need HTTP keep their lightweight dependency footprint.

Public surface::

    from lovia.web import serve, create_app

    serve(agent)                       # single agent on 127.0.0.1:8000
    serve({"writer": a, "researcher": b})

    app = create_app(agents, db_path="chats.db")  # every option lives here
    serve(app, host="0.0.0.0")         # ... or run it with any ASGI server
    app = create_app(agents, ui=False) # JSON + SSE only — bring your own UI
    app = create_app(agent, ui=ChatUI(welcome_title="Ask me"))  # customize it

    app = default_app(workspace=".")   # what ``lovia web`` serves, as an app

Bring your own UI: mount the UI-free app into your own FastAPI app, entering
its lifespan from yours (a mounted app's never starts on its own)::

    from contextlib import asynccontextmanager
    from fastapi import FastAPI

    api = create_app(agent, ui=False)

    @asynccontextmanager
    async def lifespan(app):
        async with api.router.lifespan_context(api):
            yield

    app = FastAPI(lifespan=lifespan)
    app.mount("/lovia", api)           # API at /lovia/api/...
"""

from __future__ import annotations

try:
    from .app import create_app, serve
    from .auth import generate_token, is_loopback, require_token
    from .charts import show_chart, validate_chart_option
    from .components import keep_ui_data, put_ui_data, ui_result
    from .default import default_app
    from .followups import FollowupFn, FollowupRequest, generate_followups
    from .goal import Goal
    from .html import show_html
    from .introspection import Introspection
    from .run_deps import RunDepsFn, RunTrigger, chat_project
    from .scheduling import Scheduling
    from .store import ChatMeta, ChatStore
    from .tables import show_table
    from .ui import SURFACE_NOTE, ChatUI
    from .workspaces import WorkspaceSwitch
except ImportError as exc:  # pragma: no cover - depends on optional env
    from ._deps import raise_missing_web_extra

    raise_missing_web_extra(exc)

__all__ = [
    "ChatMeta",
    "ChatStore",
    "ChatUI",
    "FollowupFn",
    "FollowupRequest",
    "Goal",
    "Introspection",
    "RunDepsFn",
    "RunTrigger",
    "SURFACE_NOTE",
    "Scheduling",
    "WorkspaceSwitch",
    "chat_project",
    "create_app",
    "default_app",
    "generate_followups",
    "generate_token",
    "is_loopback",
    "keep_ui_data",
    "put_ui_data",
    "require_token",
    "serve",
    "show_chart",
    "show_html",
    "show_table",
    "ui_result",
    "validate_chart_option",
]
