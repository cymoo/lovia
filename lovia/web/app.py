"""FastAPI application factory + convenience launcher."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import inspect
import mimetypes
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

try:
    from fastapi import Depends, FastAPI, HTTPException, Request
    from fastapi.staticfiles import StaticFiles
    from starlette.datastructures import Headers
    from starlette.staticfiles import NotModifiedResponse
    from starlette.responses import FileResponse, Response
except ImportError as exc:  # pragma: no cover - depends on optional env
    from ._deps import raise_missing_web_extra

    raise_missing_web_extra(exc)

from pydantic import TypeAdapter

from .. import __version__
from ..agent import Agent
from ..exceptions import UserError
from ..context.policy import ContextPolicy
from ..providers import Provider
from ..reliability import DEFAULT_MAX_TURNS, RetryPolicy, RunBudget
from ..session import Session
from ..tracing import Tracer
from .api import RouterDeps, build_api_router
from ..tools.human import HumanChannel
from .questions import QuestionRegistry
from .auth import (
    generate_token,
    host_allowed,
    host_name,
    is_loopback,
    require_token,
)
from .errors import WebError
from .store import ChatStore
from .transcribe import TranscribeFn

if TYPE_CHECKING:
    from .config import ConfigRuntime
    from .config.models import ModelRuntime
    from .pairing import Pairing
from .run_deps import RunDepsFn
from .sse import CHAT_EVENTS, LIFECYCLE_EVENTS
from .workspaces import WorkspaceSwitch, workspace_config
from .ui import ASSETS_PATH, ChatUI, build_ui_router

_STATIC = Path(__file__).parent / "static"

# Long-cache directive for the versioned static mount. Safe *only* because the
# mount path carries a build-specific token (see `_asset_token`): the bytes at
# any given URL never change, so the browser may keep them forever and never
# revalidate — a new build simply serves from a new URL prefix.
_IMMUTABLE_CACHE = "public, max-age=31536000, immutable"


def _register_web_mimetypes() -> None:
    """Pin the content types of the shell assets we serve.

    ``StaticFiles`` types every file through ``mimetypes.guess_type``, which
    Python seeds from platform sources — ``/etc/*mime.types``, Homebrew's
    ``/usr/local/etc/mime.types``, and on **Windows** the registry
    (``HKEY_CLASSES_ROOT\\.js``). Those ``.js`` mappings vary by machine and are
    infamously ``text/plain`` on Windows, where the browser then refuses our
    ES-module entry point ("Expected a JavaScript-or-Wasm module script but the
    server responded with a MIME type of 'text/plain'") and the UI never boots.
    Registering these makes the served types deterministic on every platform.
    """
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/javascript", ".mjs")
    mimetypes.add_type("text/css", ".css")


# Run at import: `add_type` seeds `mimetypes` after its lazy `init()`, so our
# entries win over whatever the platform database resolved for these extensions.
_register_web_mimetypes()


_GZIP_TYPES = ("text/", "application/json", "image/svg+xml")
_GZIP_MIN = 1024


_CONDITIONALS = (b"if-none-match", b"if-modified-since")


def _accepts_gzip(header: str) -> bool:
    for part in header.lower().split(","):
        name, _, params = part.partition(";")
        if name.strip() == "gzip":
            params = params.strip()
            if not params:
                return True
            try:
                return float(params.removeprefix("q=")) > 0
            except ValueError:
                return False
    return False


class _ImmutableStaticFiles(StaticFiles):
    """``StaticFiles`` that marks successful responses immutable, and gzips text.

    Paired with the version-stamped mount path in :func:`create_app`, this gives
    the bundled UI proper cache-busting: assets cache forever, and an upgrade
    changes their URLs so the browser fetches the new module graph with no manual
    cache clear. 404/405 responses are left alone.

    The UI is ~150 unbundled modules plus vendored libraries, about 3x smaller
    gzipped. Each file is compressed once and kept in memory, keyed by its
    mtime and size so an edit during development is served fresh.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._gzipped: dict[str, tuple[tuple[int, int], bytes]] = {}

    async def get_response(self, path: str, scope: Any) -> Any:
        request = Headers(scope=scope)
        # The encoding is chosen first and a conditional request is answered
        # against that representation, so StaticFiles must not answer it for
        # the uncompressed file.
        plain = [(k, v) for k, v in scope["headers"] if k not in _CONDITIONALS]
        response = await super().get_response(path, {**scope, "headers": plain})
        if getattr(response, "status_code", None) != 200:
            return response
        response.headers["Cache-Control"] = _IMMUTABLE_CACHE
        response.headers["Vary"] = "Accept-Encoding"
        if (
            isinstance(response, FileResponse)
            and "range" not in request
            and _accepts_gzip(request.get("accept-encoding", ""))
        ):
            response = await self._gzip(response, head=scope["method"] == "HEAD")
        if self.is_not_modified(response.headers, request):
            return NotModifiedResponse(response.headers)
        return response

    async def _gzip(self, response: FileResponse, *, head: bool) -> Response:
        st = response.stat_result
        ctype = response.headers.get("content-type", "")
        if st is None or st.st_size < _GZIP_MIN or not ctype.startswith(_GZIP_TYPES):
            return response
        key, version = str(response.path), (st.st_mtime_ns, st.st_size)
        cached = self._gzipped.get(key)
        if cached is None or cached[0] != version:
            data = await asyncio.to_thread(Path(response.path).read_bytes)
            body = await asyncio.to_thread(gzip.compress, data, 6, mtime=0)
            self._gzipped[key] = cached = (version, body)
        body = cached[1]
        # Its own ETag (the file's names the uncompressed bytes), and no byte
        # ranges: those would count in the uncompressed file.
        drop = ("content-length", "etag", "accept-ranges")
        headers = {k: v for k, v in response.headers.items() if k not in drop}
        etag = response.headers.get("etag", "")
        if etag.endswith('"'):
            headers["etag"] = etag[:-1] + '-gzip"'
        headers |= {"content-encoding": "gzip", "content-length": str(len(body))}
        return Response(b"" if head else body, headers=headers)


class _AssetFiles(StaticFiles):
    """A deployer's ``ChatUI(assets=...)`` directory.

    Revalidated on every load (``no-cache`` plus the ETag ``StaticFiles``
    sends), so an edited file shows on the next reload without a restart.
    Templates (``*.html``) are Jinja's to render, and dotfiles are nobody's
    to download: both 404.
    """

    async def get_response(self, path: str, scope: Any) -> Any:
        # StaticFiles hands over an OS path: backslash-separated on Windows.
        parts = path.replace("\\", "/").split("/")
        if path.endswith(".html") or any(p.startswith(".") for p in parts):
            raise HTTPException(status_code=404)
        response = await super().get_response(path, scope)
        if getattr(response, "status_code", None) in (200, 304):
            response.headers["Cache-Control"] = "no-cache"
        return response


def _asset_token() -> str:
    """A short cache-busting token for the static mount, stable within a run.

    Hashes the package version plus each static file's ``(relpath, size, mtime)``
    so the token changes on every upgrade (``pip`` rewrites mtimes) and on any
    local edit across restarts — versioning the asset URL path so browsers pick
    up the new module graph without a manual cache clear. Falls back to the bare
    version if the tree can't be walked.
    """
    try:
        h = hashlib.sha256(__version__.encode())
        for p in sorted(_STATIC.rglob("*")):
            if p.is_file():
                st = p.stat()
                h.update(p.relative_to(_STATIC).as_posix().encode())
                h.update(f"\0{st.st_size}\0{st.st_mtime_ns}\0".encode())
        return h.hexdigest()[:12]
    except OSError:
        return "".join(c for c in __version__ if c.isalnum()) or "static"


def _normalise(
    agent_or_agents: "Agent[Any] | Mapping[str, Agent[Any]]",
) -> dict[str, Agent[Any]]:
    if isinstance(agent_or_agents, Mapping):
        return dict(agent_or_agents)
    return {agent_or_agents.name: agent_or_agents}


def _default_db_path(name: str) -> Path:
    """Default SQLite path under ``./.lovia``, derived from the agent's name."""
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
    return Path(".lovia") / f"{safe}.db"


def _clean_token(token: str | None) -> str | None:
    """Strip a caller-supplied token; reject one that is empty after stripping.

    ``token=""`` must fail fast, not silently disable auth (or, in ``serve``,
    silently skip the off-loopback auto-generation).
    """
    if token is None:
        return None
    cleaned = token.strip()
    if not cleaned:
        raise UserError(
            "token must be non-empty",
            hint="pass a real token, or leave token= out to serve without one",
        )
    return cleaned


Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[Any]]
"""FastAPI's ``lifespan`` shape: the app in, an async context manager out."""


def _around(outer: Lifespan, inner: Lifespan) -> Lifespan:
    """``outer`` entered first and exited last, yielding its state."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[Any]:
        async with outer(app) as state, inner(app):
            yield state

    return lifespan


_REF = "#/components/schemas/{model}"

#: Each SSE route, and the schema naming what its stream sends.
_STREAMS = {
    ("/api/chat/stream", "post"): "ChatStreamEvents",
    ("/api/chat/reconnect", "post"): "ChatStreamEvents",
    ("/api/events", "get"): "LifecycleEvents",
}


def _document_streams(app: FastAPI) -> None:
    """Put the SSE payload types in ``app``'s OpenAPI document.

    OpenAPI cannot say what an event stream carries, so each stream gets one
    object schema — a property per event name, whose schema is that event's
    data — which the stream routes answer with: what a client's generated
    types map event names to payloads by.
    """
    registries = {"ChatStreamEvents": CHAT_EVENTS, "LifecycleEvents": LIFECYCLE_EVENTS}
    base = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is not None:
            return app.openapi_schema
        doc = base()  # cached as app.openapi_schema: edited in place below
        payloads = dict.fromkeys(t for r in registries.values() for t in r.values())
        _, defs = TypeAdapter.json_schemas(
            [(t, "serialization", TypeAdapter(t)) for t in payloads],
            ref_template=_REF,
        )
        schemas = doc.setdefault("components", {}).setdefault("schemas", {})
        schemas.update(defs.get("$defs", {}))
        for name, registry in registries.items():
            schemas[name] = {
                "type": "object",
                "description": "Not a payload: each property is an event this "
                "stream sends, and its schema that event's data.",
                "properties": {
                    event: {"$ref": _REF.format(model=t.__name__)}
                    for event, t in registry.items()
                },
                "required": list(registry),
            }
        for (path, method), name in _STREAMS.items():
            doc["paths"][path][method]["responses"]["200"]["content"] = {
                "text/event-stream": {"schema": {"$ref": _REF.format(model=name)}}
            }
        return doc

    # FastAPI's documented seam for a custom document: replace the method.
    app.openapi = openapi  # type: ignore[method-assign]


def _settings_models(
    settings_dir: str | Path, templates: Mapping[str, Agent[Any]]
) -> tuple[ModelRuntime, dict[str, Agent[Any]], Provider | None]:
    """``create_app(settings_dir=)``: the runtime that serves ``templates``
    on the models the directory's ``config.json`` configures, what it serves
    now — nothing until one is configured — and the aux model. A save puts
    the templates on the new model: no user code runs again."""
    from .builder import on_model, resolve_aux_model, resolve_vision_tool
    from .config import WebConfig, load_active, protect_home
    from .config.models import ModelRuntime, chat_model, default_model

    for key, agent in templates.items():
        if agent.model is not None:
            raise UserError(
                f"agent {key!r} has a model of its own, but with settings_dir= "
                "its model comes from Settings → Models",
                hint="build it with model=None",
            )
    home = Path(settings_dir).expanduser().absolute()
    for key, agent in templates.items():
        local = workspace_config(agent)
        if local is not None and home.resolve().is_relative_to(
            Path(local.root).expanduser().resolve()
        ):
            raise UserError(
                f"settings_dir {home} is inside agent {key!r}'s workspace, "
                "where its tools could read the API keys",
                hint="put settings_dir outside every agent's workspace, e.g. ~/.my-app",
            )
    protect_home(home)
    # describe_image reads images from a local workspace. A chat's pick is
    # built once per model, not per agent: the tool goes on every agent or
    # none, so only when each has one.
    locals_ = [workspace_config(a) for a in templates.values()]
    workspace = locals_[0] if locals_ and all(locals_) else None

    def build(
        config: WebConfig,
    ) -> tuple[dict[str, Agent[Any]], Provider | None]:
        profile, provider = default_model(config)
        vision = resolve_vision_tool(provider, workspace, config.vision_profile())
        served = {
            key: on_model(agent, provider, profile, vision)
            for key, agent in templates.items()
        }
        return served, resolve_aux_model(config.aux_profile())

    runtime = ModelRuntime(
        load_active(home),
        build=build,
        chat_model=lambda profile: chat_model(
            profile, workspace, runtime.config.vision_profile()
        ),
    )
    if not runtime.configured:
        return runtime, {}, None
    # Eager, so a vendor-prefix typo surfaces now, not on the first chat.
    try:
        agents, aux = build(runtime.config)
    except ValueError as exc:
        raise UserError(
            str(exc), hint=f"fix the default model in {runtime.loaded.label}"
        ) from exc
    return runtime, agents, aux


DEFAULT_PORT = 5683  # serve()'s and ``lovia web``'s: "LOVE" on a phone keypad


def _display_host(host: str) -> str:
    """A browsable form of ``host`` for printed URLs — wildcards aren't one."""
    if host in {"0.0.0.0", "::"}:
        return "127.0.0.1"
    # An IPv6 literal needs brackets, or the port reads as part of the address.
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def create_app(
    agent_or_agents: "Agent[Any] | Mapping[str, Agent[Any]]",
    *,
    db_path: str | Path | None = None,
    session: Session | None = None,
    store: ChatStore | None = None,
    context_policy: ContextPolicy | None = None,
    title_model: str | Provider | None = None,
    titles: bool = True,
    followups: bool = False,
    transcribe: TranscribeFn | None = None,
    title: str = "lovia",
    max_turns: int | Mapping[str, int] = DEFAULT_MAX_TURNS,
    budget: RunBudget | None = None,
    retry: RetryPolicy | None = None,
    tracer: Tracer | None = None,
    max_background_runs: int = 8,
    suspend_after: float | None = None,
    question_channel: HumanChannel | None = None,
    scheduler_poll: float = 1.0,
    wire_subagents: bool = True,
    ui: bool | ChatUI = True,
    cors_origins: Sequence[str] | None = None,
    token: str | None = None,
    auth: Callable[..., Any] | None = None,
    desktop: bool | None = None,
    lifespan: Lifespan | None = None,
    config_runtime: ConfigRuntime | None = None,
    run_deps: RunDepsFn | None = None,
    workspaces: WorkspaceSwitch | None = None,
    settings_dir: str | Path | None = None,
) -> FastAPI:
    """Build a FastAPI app that exposes the given agent(s).

    Storage precedence (highest first):

    * ``store`` — fully-formed :class:`ChatStore`.
    * ``db_path`` — persist transcripts + metadata to a SQLite file.
    * ``session`` — bring-your-own :class:`Session`; metadata kept in-memory.
    * neither — default: SQLite file ``./.lovia/<agent_name>.db``.

    ``titles`` generates each new chat's title in the background (one model
    call per new chat); ``title_model`` overrides the model it uses, which
    defaults to the first agent's own ``model``.

    ``followups=True`` tells each chat's agent it may end an answer with up
    to three next questions as Markdown links to ``#ask``; the page draws
    them as chips that send their text (see :mod:`lovia.web.followups`).
    Task chats' agents are not told. Off by default.

    ``transcribe`` turns on voice input: the composer records a take and
    ``POST /api/transcribe`` hands it to this
    ``async def f(TranscriptionRequest) -> str``. For an OpenAI-compatible
    endpoint, pass :func:`lovia.web.transcribe.openai_transcriber`. ``None``
    (default): no microphone, and the route answers 404.

    ``context_policy`` is a server-level override applied to every served
    agent; ``None`` (default) lets each agent's own ``context_policy`` — or
    the standard :class:`Compaction` — apply. Pass ``NoopContextPolicy()``
    to disable compaction server-wide.

    Run limits apply to every chat turn the server drives: ``max_turns`` caps
    the agent loop per request — one number for every agent, or one per
    agent by registry key (an agent left out gets core's default, 200) — and
    ``budget`` (a :class:`RunBudget`) caps token
    spend, wall-clock, and tool calls. ``budget`` is a template — copied per run
    — so its clock and counters never carry across runs. A background
    subagent task runs on its ``Subagents`` plugin's own ``max_turns`` and
    ``budget`` where it sets them, on these where it doesn't. ``retry`` (a
    :class:`RetryPolicy`) overrides the agent's own provider-retry posture for
    server-driven turns; ``None`` inherits it.

    ``suspend_after`` suspends a run whose approval card is unanswered after
    that many seconds (default ``None``: wait live forever). The run stops at
    the call, keeps its checkpoint and frees its slot; the card stays, and
    answering it — whenever, even after a restart — resumes the run (a
    subagent task's, while this process lives). Set it when using scheduled runs
    with approval-gated tools — a clientless run parked on an approval
    otherwise occupies one of the ``max_background_runs`` slots until someone
    opens the chat and decides.

    ``question_channel`` wires an agent's ``ask_human`` tool into the UI: pass
    the same :class:`~lovia.tools.HumanChannel` the tool was built with, and
    pending questions render as interactive cards answered over
    ``POST /api/chat/answer``. ``suspend_after`` applies to them as to
    approval cards: an unanswered question suspends its run, and answering
    it later resumes the run.

    ``ui`` controls the bundled single-page chat UI: when ``True`` (default) the
    app also serves ``GET /`` and ``/static``; a :class:`~lovia.web.ChatUI`
    serves it customized (blank-state copy, starter prompts, ``login_url``);
    ``False`` makes a pure JSON + SSE server you drive from your own front-end,
    run as is or mounted into your own app. ``cors_origins`` lists the origins such
    a front-end is served from (e.g. ``["http://localhost:5173"]``) — omitted,
    no CORS headers are sent and cross-origin browsers are refused.

    ``token`` guards every ``/api/*`` route with bearer-token auth (see
    :mod:`lovia.web.auth`: ``Authorization: Bearer`` header or the UI's token
    cookie). ``auth`` replaces that check with your own FastAPI dependency
    (sessions, OAuth, …) — pass one or the other, not both; ``/healthz`` stays
    open under either. Neither is set by default: :func:`create_app` alone
    imposes no auth, while :func:`serve` refuses to run such an app on a
    non-loopback host.

    ``desktop`` serves Show in Finder / Open in editor, which act on the
    machine the server runs on. ``None`` (default) offers them on an app with
    neither ``token`` nor ``auth`` — a personal app on this machine, which
    :func:`serve` keeps on loopback; ``False`` never does. ``True`` asks for
    them, and is refused together with ``token`` or ``auth``: a guarded app
    may be served off this machine, where a signed-in caller would open
    windows on its screen.

    ``lifespan`` opens and closes your own resources (a database pool, a
    client) with the app — the same callable you would pass to
    ``FastAPI(lifespan=...)``. It wraps lovia's own lifespan, so the resources
    are up before the first run and close only after live runs wound down; a
    state mapping it yields reaches ``request.state`` as usual.

    ``run_deps`` builds each run's ``RunContext.deps`` — what tools,
    instructions and hooks see as ``ctx.deps`` — from a
    :class:`~lovia.web.RunTrigger`: the page's ``client`` context (UI state,
    via ``window.lovia.provideContext``) and the ``request`` that started the
    run, where your ``auth=`` dependency left the user's identity. Sync or
    async; called once per run, chat turns, resumes, schedules and subagent
    tasks alike. ``None`` (default) runs without deps, like the core
    ``Runner``.

    ``config_runtime`` is :func:`~lovia.web.default_app`'s
    runtime-reconfiguration surface (a
    :class:`lovia.web.config.ConfigRuntime`); passing one mounts the
    ``/api/config`` routes and allows an *empty* agents mapping — the
    not-yet-configured state whose first ``/api/config`` write brings the
    default agent up. Leave it ``None``: for the app Settings configures,
    call ``default_app``. A save in Settings replaces the served agents,
    and only what it changed besides: the title model when it changes the
    aux role, ``max_turns`` when the file's limit changed.
    Voice input is Settings' too, so ``transcribe`` can't go with it.

    ``workspaces`` (a :class:`~lovia.web.WorkspaceSwitch`) lets each chat
    pick its own permission mode — the composer offers the switch's modes,
    and each run rebuilds its agent's workspace for the chat's mode. ``None``
    (default) runs every chat on its agent's own workspace.

    ``settings_dir`` is a directory whose ``config.json`` keeps the model
    connections **Settings → Models** edits — the same file, in the same
    format, as ``lovia web``'s home. With it, build your agents with no
    model (``model=None``): every run is on a configured one — the chat's
    pick, else the default — and until one is configured the page shows the
    first-run setup. Settings shows Models only; the rest of your agent
    stays as you built it. The configured aux model makes the titles (Off
    there: none), so ``title_model`` can't go with it, and the directory may
    not lie inside an agent's local workspace, where its tools could read the
    API keys.
    """
    agents = _normalise(agent_or_agents)
    models = config_runtime.models if config_runtime is not None else None
    if not agents and config_runtime is None:
        # Without the reconfiguration API there is no way to ever add an
        # agent to this server — an empty mapping would serve nothing forever.
        raise UserError(
            "agent_or_agents is empty",
            hint="pass at least one agent, or call default_app() for a "
            "server that Settings configures",
        )

    token = _clean_token(token)
    if token is not None and auth is not None:
        raise UserError(
            "pass either token= or auth=, not both",
            hint="token= is a shared secret lovia checks; auth= is your own "
            "FastAPI dependency",
        )
    if desktop and (token is not None or auth is not None):
        raise UserError(
            "desktop=True needs an app with neither token= nor auth=",
            hint="the desktop actions act on the server's own screen, so they "
            "are for a personal app on loopback; drop desktop=, or the guard",
        )
    if transcribe is not None and config_runtime is not None:
        # The runtime's Settings → Voice decides; this one would never run.
        raise UserError(
            "pass either transcribe= or config_runtime=, not both",
            hint="with config_runtime=, Settings → Voice picks the transcriber",
        )
    templates = agents
    if settings_dir is not None:
        if config_runtime is not None:
            raise UserError(
                "pass either settings_dir= or config_runtime=, not both",
                hint="config_runtime= is default_app's; leave it out",
            )
        if title_model is not None:
            raise UserError(
                "title_model= can't go with settings_dir=",
                hint="assign the aux role in Settings → Models instead",
            )
        models, agents, title_model = _settings_models(settings_dir, templates)

    if store is not None:
        chat_store = store
    elif db_path is not None:
        chat_store = ChatStore.sqlite(db_path)
    elif session is not None:
        chat_store = ChatStore(session, meta_path=":memory:")
    else:
        chat_store = ChatStore.sqlite(_default_db_path(next(iter(templates), "lovia")))

    questions = (
        QuestionRegistry(question_channel, suspend_after=suspend_after)
        if question_channel is not None
        else None
    )

    if (
        workspaces is not None
        and templates
        and not any(workspace_config(a) is not None for a in templates.values())
    ):
        raise UserError(
            "workspaces= switches a local workspace's mode, but no served "
            "agent has one",
            hint="give an agent plugins=[Workspace.local(...)], or drop workspaces=",
        )

    deps = RouterDeps(
        agents=agents,
        store=chat_store,
        workspace_switch=workspaces,
        models=models,
        config_runtime=config_runtime,
        run_deps=run_deps,
        title=title,
        # ``None`` = no server-level override: each agent's own context_policy
        # (or the loop's default Compaction) applies per run.
        context_policy=context_policy,
        title_model=title_model,
        titles=titles,
        followups=followups,
        transcribe=transcribe,
        max_turns=max_turns,
        budget=budget,
        retry=retry,
        tracer=tracer,
        max_background_runs=max_background_runs,
        suspend_after=suspend_after,
        scheduler_poll=scheduler_poll,
        questions=questions,
    )

    if lifespan is not None:
        lifespan = _around(lifespan, deps.lifespan)
    app = FastAPI(
        title=title,
        lifespan=lifespan or deps.lifespan,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
    )
    _document_streams(app)
    if cors_origins:
        from fastapi.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(cors_origins),
            allow_methods=["*"],
            allow_headers=["*"],
        )
    # Adapt any served Subagents plugin still on core defaults to this app:
    # supervised child sessions + inject-or-start report delivery. Attaching
    # the plugin was the user's choice; this only fits it to the serving
    # context (like tool approvals route through the web channel).
    if wire_subagents:
        from .subagents import _wire

        _wire(deps)

    # Auth guards the API router only. The probe, the UI shell and the static
    # assets carry no data; serving the shell lets the UI collect the token.
    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    guard = auth if auth is not None else (require_token(token) if token else None)
    if models is not None:
        models.bind(deps)
        # Without an auth guard the config write endpoints fall back to a
        # loopback-Host check (the DNS-rebinding guard in api/config.py).
        models.require_local_host = guard is None
    deps.desktop = guard is None if desktop is None else desktop
    serving = _Serving(token=token, guarded=guard is not None)

    async def local_host(request: Request, response: Response) -> None:
        serving.check_host(request)
        if serving.pairing is not None:
            await serving.pairing.authenticate(request, response)

    serving.guard = guard if guard is not None else local_host
    app.include_router(build_api_router(deps), dependencies=[Depends(serving.guard)])
    if ui:
        chat_ui = ui if isinstance(ui, ChatUI) else ChatUI()
        app.include_router(build_ui_router(chat_ui, title=title))
        # Version-stamp the static URL prefix so `url_for('static', …)` (and the
        # relative ES-module imports resolved beneath it) change on every build —
        # the cache-busting seam. Assets under it are served immutable; the HTML
        # shell (ui.py) is no-cache so it always re-reads the current prefix.
        app.mount(
            f"/static/{_asset_token()}",
            _ImmutableStaticFiles(directory=str(_STATIC), check_dir=False),
            name="static",
        )
        if chat_ui.assets is not None:
            app.mount(
                ASSETS_PATH,
                _AssetFiles(directory=str(Path(chat_ui.assets).expanduser())),
                name="ui-assets",
            )

    # The app's served agents, store, and live runs, for introspection.
    app.state.deps = deps
    app.state.lovia_serving = serving
    return app


@dataclass
class _Serving:
    """What :func:`serve` needs to know about an app :func:`create_app` built.

    A private type, so a foreign app's ``app.state`` can never pass for one.
    """

    token: str | None
    guarded: bool
    # Set by serve() for an unguarded app on loopback: the API then answers a
    # local Host alone, plus these names (``allowed_hosts``). None: unchecked.
    # Only the one binding the socket knows it is loopback — an unguarded app
    # mounted or run elsewhere keeps its own front door.
    local_hosts: frozenset[str] | None = None
    # The dependency in front of the API: routes mounted beside it
    # (lovia/web/extensions.py) take the same one.
    guard: Callable[..., Any] | None = None
    # Set where serve()'s rules admit an unguarded app (Pairing.mount): the
    # unguarded API then also asks for a paired browser or ctx.api's token.
    pairing: Pairing | None = None

    def check_host(self, request: Request) -> None:
        """An unguarded app's Host check: no token tells this machine's
        browser from a foreign page whose domain was pointed at 127.0.0.1
        (DNS rebinding); the Host does."""
        hosts = self.local_hosts
        host = request.headers.get("host")
        if hosts is not None and not host_allowed(host, hosts):
            raise WebError(
                403,
                "local_origin_required",
                f"this server does not answer to {host_name(host) or 'that name'}",
                hint="behind a proxy that signs people in, name it: lovia web "
                "--allowed-host NAME (serve(allowed_hosts=[...])); or give the "
                "server a token",
            )


def _generated_token(host: str) -> str | None:
    """A fresh token for a non-loopback ``host``, printed; ``None`` on loopback."""
    if is_loopback(host):
        return None
    token = generate_token()
    # stdout on purpose: this must be visible at every log level — it is the
    # only copy of the credential.
    print(
        f"web API token (generated): {token}\n"
        "  fix it with create_app(token=...), --token, or LOVIA_WEB_TOKEN",
        flush=True,
    )
    return token


def serve(
    target: "FastAPI | Agent[Any] | Mapping[str, Agent[Any]]",
    *,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    allowed_hosts: Sequence[str] = (),
    **uvicorn_kwargs: Any,
) -> None:
    """Run a lovia app under uvicorn (blocking).

    ``target`` is an app from :func:`create_app` — every serving option is
    configured there — or an agent (or ``{name: agent}`` mapping) to serve
    with ``create_app``'s defaults. Remaining keyword arguments go to
    ``uvicorn.Config`` (e.g. ``log_level``, ``ssl_certfile``, or ``root_path``
    behind a proxy that serves the app under a path prefix). The app runs in
    this process: ``reload`` and ``workers`` need uvicorn and an import string.

    Safe by default off-loopback: agents get a generated token, printed with
    a ready ``/?token=...`` UI link, and an app built with neither ``token``
    nor ``auth`` is refused — the API is never exposed unauthenticated.

    On loopback an app with neither answers this machine's own address alone
    (the ``Host`` header; what keeps a page whose domain was pointed at
    127.0.0.1 out), and to paired browsers alone: the first start opens a
    one-time pairing link in this machine's browser (``LOVIA_WEB_NO_OPEN=1``
    prints it instead). ``allowed_hosts`` adds the names or addresses a
    reverse proxy forwards under. It is not authentication: the proxy signs
    people in.
    """
    try:
        import uvicorn

        from . import _uvicorn
    except ImportError as exc:  # pragma: no cover - depends on optional env
        from ._deps import raise_missing_web_extra

        raise_missing_web_extra(exc)

    misplaced = sorted(set(uvicorn_kwargs) & _CREATE_APP_OPTIONS)
    if misplaced:
        raise TypeError(
            f"serve() got create_app() options {misplaced}; build the app with "
            f"them: serve(create_app(agent, {misplaced[0]}=...), host=...)"
        )
    if uvicorn_kwargs.get("reload") or (uvicorn_kwargs.get("workers") or 1) > 1:
        raise TypeError(
            "serve() runs the app in this one process: for reload or workers, "
            "give uvicorn an import string (uvicorn.run('mod:app', workers=...))"
        )
    app = (
        target
        if isinstance(target, FastAPI)
        else create_app(target, token=_generated_token(host))
    )
    root_path = str(uvicorn_kwargs.get("root_path") or "")
    link = _admit(
        app, host=host, port=port, allowed_hosts=allowed_hosts, root_path=root_path
    )
    if link:
        print(f"web API auth enabled — UI: {link}", flush=True)
    notes: list[str] = []
    pairing_link, opener = _greet(
        app, host=host, port=port, root_path=root_path, notes=notes, may_open=True
    )
    if pairing_link or notes:
        print(
            f"lovia: {pairing_link or _page_origin(host, port, root_path)}", flush=True
        )
        for note in notes:
            print(f"  {note}", flush=True)
    _uvicorn.run(
        uvicorn.Config(app, host=host, port=port, **uvicorn_kwargs), on_start=opener
    )


def _admit(
    app: FastAPI,
    *,
    host: str,
    port: int,
    allowed_hosts: Sequence[str],
    root_path: str,
) -> str | None:
    """:func:`serve`'s rules for an app about to listen on ``host``: refuse
    one without auth off loopback, pin an unguarded one to local Host names
    and pair its browsers (their record in the app's lovia home, else
    ``~/.lovia``). Returns the page's link with its token, if it has one."""
    names = frozenset(filter(None, map(host_name, allowed_hosts)))
    # Only an app create_app built is judged; any other brings its own auth.
    serving = getattr(app.state, "lovia_serving", None)
    if not isinstance(serving, _Serving):
        return None
    if not serving.guarded and not is_loopback(host):
        raise UserError(
            f"refusing to serve an app without authentication on {host!r}",
            hint="build it with create_app(..., token=...) or auth=..., "
            "or bind to 127.0.0.1",
        )
    if not serving.guarded:
        serving.local_hosts = names
        models = app.state.deps.models
        if models is not None:
            models.allowed_hosts = names
        # Any local process — the agent's shell too — reaches a loopback
        # port: browsers pair first (lovia/web/pairing.py).
        if serving.pairing is None:
            from .config.storage import DEFAULT_HOME
            from .pairing import Pairing

            runtime = app.state.deps.config_runtime
            home = runtime.deployment.home if runtime is not None else DEFAULT_HOME
            Pairing(home.expanduser(), host=host, port=port, prefix=root_path).mount(
                app
            )
    if not serving.token:
        return None
    return f"{_page_origin(host, port, root_path)}/?token={serving.token}"


def _page_origin(host: str, port: int, root_path: str) -> str:
    """Where the page is, for a printed link. Under a root_path it is reachable
    only through the proxy that strips it, whose address this process doesn't
    know."""
    root = root_path.rstrip("/")
    return ("<your proxy>" if root else f"http://{_display_host(host)}:{port}") + root


def _greet(
    app: FastAPI,
    *,
    host: str,
    port: int,
    root_path: str,
    notes: list[str],
    may_open: bool,
) -> tuple[str | None, Callable[[], None] | None]:
    """How an admitted app invites its first browser, where it pairs: the
    link to print instead of the plain address (``None``: that one), and what
    to run once the port is bound. ``may_open``: this start may open this
    machine's browser (never behind a proxy)."""
    pairing: Pairing | None = getattr(
        getattr(app.state, "lovia_serving", None), "pairing", None
    )
    if pairing is None:
        return None, None
    from .pairing import may_open_browser

    return pairing.greet(
        _page_origin(host, port, root_path),
        notes,
        may_open=may_open and not root_path.strip("/") and may_open_browser(),
    )


_CREATE_APP_OPTIONS = frozenset(inspect.signature(create_app).parameters) - {
    "agent_or_agents"
}
