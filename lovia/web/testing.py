"""Test an installable extension on a real ``lovia web`` (beta, as
extensions are)::

    from lovia.testing import ScriptedProvider, call, text
    from lovia.web.testing import serve_extension

    model = ScriptedProvider([call("notes_add", {"text": "milk"}), text("Noted.")])
    async with serve_extension(project_dir, model=model, root=tmp_path) as web:
        res = await web.client.post("/api/chat", json={"message": "note milk"})
        assert res.json()["output"] == "Noted."

The server is the one ``lovia web`` builds — Settings, the assistant, the
extension's routes, pages and lifespan — listening on loopback, with the
extension loaded from its project's source and ``model`` behind every model
it would call. Nothing of the machine's own lovia is read (its home, its
extensions, its global skills, its models) and nothing goes online.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import socket
import sys
import tempfile
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx

from ..exceptions import UserError
from ..providers import Provider
from ..testing import ScriptedProvider

try:
    import uvicorn

    from . import _uvicorn
except ImportError as exc:  # pragma: no cover - depends on optional env
    from ._deps import raise_missing_web_extra

    raise_missing_web_extra(exc)

from . import config as webconfig
from .config.runtime import _TRUST_ENV, models_from
from .default import default_app
from .extensions import Extensions, _Loaded

# Whether a server is running: sse-starlette's exit flag, which stopping one
# sets, is the whole process's.
_serving = False


def _done() -> None:
    global _serving
    _serving = False


_HINTS = {
    "load": "its module or factory raised, or returned no Extension",
    "customize": "customize must return agent.clone(...) under the name it was given",
    "mount": "its router or static directory could not be mounted",
    "lifespan": "its lifespan raised before it yielded",
}


@dataclass(frozen=True)
class ServedExtension:
    """A test server :func:`serve_extension` runs."""

    client: httpx.AsyncClient
    """Signed in to the server; streams (``/api/chat/stream``,
    ``/api/events``) read as they arrive."""
    url: str
    """Where the server listens, without credentials: for a browser."""
    workspace: Path
    """The directory the assistant works in."""
    data: Path
    """The extension's ``ctx.data``."""


@asynccontextmanager
async def serve_extension(
    project: str | Path,
    *,
    model: Provider | None = None,
    root: str | Path | None = None,
    token: str | None = None,
    prepare: Callable[[Path], None] | None = None,
) -> AsyncIterator[ServedExtension]:
    """Serve the extension of the project directory ``project`` — the one
    with its ``pyproject.toml`` — on ``127.0.0.1``, until the block ends.

    ``model`` answers every model call the server makes (the assistant, a
    chat's own pick, ``ctx.model()``); ``None`` is a
    :class:`~lovia.testing.ScriptedProvider` with no turns, so a call fails
    the run. Chats get no generated title.

    ``root`` holds the server's home and workspace: a temporary directory
    removed at the end by default. Give one to keep them — entering again
    with the same ``root`` is a restart. ``token`` is the API's (a random one
    by default; the client already sends it). ``prepare`` is handed
    ``ctx.data`` before the extension's factory runs.

    An extension that fails to load, mount, customize the assistant or
    enter its lifespan raises :class:`~lovia.exceptions.UserError` here,
    with the failure chained. One server per process at a time: a second
    one entered while the first runs raises.
    """
    global _serving
    if _serving:
        raise UserError(
            "a serve_extension() server is already running in this process",
            hint="leave the first block before entering another; run tests "
            "that need two at once in separate processes",
        )
    _serving = True
    async with AsyncExitStack() as stack:
        stack.callback(_done)
        base = _root(root, stack)
        home, workspace = base / "home", base / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        if not webconfig.config_path(home).exists():
            webconfig.save_config(_config(), webconfig.config_path(home))
        stack.enter_context(_restored())
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        stack.callback(sock.close)
        # Bound before anything is built: ctx.api knows the address, and no
        # other process can take the port meanwhile. Listening too, so what
        # the lifespan connects before uvicorn serves waits in the backlog
        # instead of being refused (and missing the first events).
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        token = token or secrets.token_urlsafe(24)
        extensions = Extensions(home, base_url=url, token=token, online=False)
        item = extensions.load_project(Path(project), prepare=prepare)
        # The lifespan closes ctx.api; this, where it never ran.
        if item.api is not None:
            stack.push_async_callback(item.api.aclose)
        _check(item)
        scripted = model if model is not None else ScriptedProvider([])
        options = extensions.app_options()
        # The extension's skills alone, not lovia's own (how to write one).
        options["extension_skills"] = [
            s for s in options["extension_skills"] if s.kind == "extension"
        ]
        reset = models_from.set(lambda _profile: scripted)
        try:
            app = default_app(
                **options,
                home=home,
                workspace=workspace,
                token=token,
            )
        finally:
            models_from.reset(reset)
        _check(item)
        extensions.mount(app)
        _check(item)
        # Entered here, not by uvicorn, so what fails raises as itself.
        await stack.enter_async_context(app.router.lifespan_context(app))
        _check(item)
        server = _Server(
            uvicorn.Config(
                app,
                lifespan="off",
                ws="none",  # lovia serves no websocket
                log_config=None,
                log_level="warning",
                access_log=False,
                # A connection no stream end reaches (a browser's): cut.
                timeout_graceful_shutdown=10,
            )
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        stack.push_async_callback(_stop, server, task)
        while not server.started:
            if task.done():
                task.result()
                raise UserError("the test server did not start")
            await asyncio.sleep(0.01)
        client = httpx.AsyncClient(
            base_url=url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(30.0),
            trust_env=False,
        )
        stack.push_async_callback(client.aclose)
        assert item.data is not None
        yield ServedExtension(
            client=client, url=url, workspace=workspace, data=item.data
        )


def _root(root: str | Path | None, stack: AsyncExitStack) -> Path:
    if root is None:
        made = Path(tempfile.mkdtemp(prefix="lovia-extension-test-"))
        stack.callback(shutil.rmtree, made, ignore_errors=True)
        return made
    path = Path(root).expanduser().absolute()
    real = webconfig.DEFAULT_HOME.expanduser().absolute()
    if (
        path.is_relative_to(real)
        or real.is_relative_to(path)
        or webconfig.config_path(path).exists()
        or (path / "lovia.db").exists()
    ):
        raise UserError(
            f"{path} is, or holds, a lovia home: not a test root",
            hint="give a directory of the test's own, such as pytest's tmp_path",
        )
    return path


def _config() -> webconfig.WebConfig:
    """A home's first ``config.json``: one model, which the test's answers,
    and nothing that reaches past the machine — no titles (a title call
    would take a scripted turn), no web search, no global skills."""
    return webconfig.WebConfig(
        models=[
            webconfig.ModelProfile(
                id="scripted",
                name="Scripted",
                model="scripted",
                # Never asked: every profile's provider is the test's model.
                base_url="http://127.0.0.1:9",
            )
        ],
        roles=webconfig.Roles(aux=False),
        search=webconfig.SearchConfig(provider="off"),
        skills=webconfig.SkillsConfig(dirs=[]),
    )


@contextmanager
def _restored() -> Iterator[None]:
    """``sys.path`` and the System proxy variable as they were."""
    path = list(sys.path)
    switch = os.environ.get(_TRUST_ENV)
    try:
        yield
    finally:
        sys.path[:] = path
        if switch is None:
            os.environ.pop(_TRUST_ENV, None)
        else:
            os.environ[_TRUST_ENV] = switch


def _check(item: _Loaded) -> None:
    problem = item.problem()
    if problem is None:
        return
    stage = problem.split(":", 1)[0]
    raise UserError(
        f"extension {item.id!r} failed to start — {problem}",
        hint=getattr(item.cause, "hint", None) or _HINTS.get(stage),
    ) from item.cause


class _Server(_uvicorn.Server):
    """A server inside someone else's event loop: the signals stay theirs."""

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield

    def install_signal_handlers(self) -> None:  # uvicorn before 0.29
        pass


async def _stop(server: uvicorn.Server, task: asyncio.Task[None]) -> None:
    """Stop ``server`` as its signal handler would. sse-starlette ends the
    streams still open only once it sees ``AppStatus.should_exit``, which no
    signal sets here; left set, it would end every later server's at once."""
    from sse_starlette import sse

    sse.AppStatus.should_exit = True
    event = getattr(sse.AppStatus, "should_exit_event", None)  # sse-starlette 2
    if event is not None:
        event.set()
    server.should_exit = True
    try:
        await task
    finally:
        # sse-starlette 3 polls the flag: let its watcher see it and end.
        state = getattr(sse, "_get_shutdown_state", None)
        for _ in range(40):
            if state is None or not state().watcher_started:
                break
            await asyncio.sleep(0.05)
        sse.AppStatus.should_exit = False
        if hasattr(sse.AppStatus, "should_exit_event"):
            # Bound to this event loop: the next server makes its own.
            # (setattr: sse-starlette 3 has no such attribute to type.)
            setattr(sse.AppStatus, "should_exit_event", None)


__all__ = ["ServedExtension", "serve_extension"]
