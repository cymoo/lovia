"""Installable extensions (``lovia/web/extensions.py``): loading from a
hand-built ``site/`` directory, the guard on their routes, ``customize``
chaining, ``ctx.api`` against a listening server, and the installer."""

from __future__ import annotations

import json
import shutil
import socket
import sys
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia.exceptions import UserError  # noqa: E402
from lovia.web import __main__ as cli  # noqa: E402
from lovia.web import extensions as ext  # noqa: E402
from lovia.web.config import models as models_module  # noqa: E402
from lovia.web.errors import WebError  # noqa: E402
from lovia.workspace import WorkspacePolicy  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402

EXAMPLE = Path(__file__).parents[2] / "examples" / "extensions" / "reading-list"

PAGE = """
from pathlib import Path
from fastapi import APIRouter
from lovia import tool
from lovia.web.extensions import Extension

def extension(ctx):
    router = APIRouter()

    @router.get("/hello")
    async def hello() -> dict[str, str]:
        return {"data": ctx.data.name}

    @router.post("/echo")
    async def echo(body: dict) -> dict:
        return body

    @tool
    def {tool}() -> str:
        "A tool."
        return "ok"

    static = Path(__file__).parent / "static"
    static.mkdir(exist_ok=True)
    (static / "view.js").write_text("// page")
    return Extension(
        static=static,
        scripts=["view.js"],
        router=router,
        customize=lambda agent: agent.clone(tools=[*agent.tools, {tool}]),
    )
"""


@pytest.fixture(autouse=True)
def _own_imports() -> Iterator[None]:
    """An extension's ``site/`` joins ``sys.path`` for good: not past a test."""
    path, modules = list(sys.path), set(sys.modules)
    yield
    sys.path[:] = path
    for name in set(sys.modules) - modules:
        del sys.modules[name]


def _place(home: Path, name: str, code: str, version: str = "0.1.0") -> Path:
    """Install ``code`` as the extension ``name`` by hand: what ``pip install
    --target`` leaves, without the network."""
    module = "ext_" + name.replace("-", "_")
    site = home / "extensions" / name / "site"
    (site / module).mkdir(parents=True)
    (site / module / "__init__.py").write_text(code, "utf-8")
    info = site / f"{module}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {module}\nVersion: {version}\n"
        f"Summary: {name} for lovia web\n",
        "utf-8",
    )
    (info / "entry_points.txt").write_text(
        f"[{ext.GROUP}]\n{name} = {module}:extension\n", "utf-8"
    )
    return site.parent


@pytest.fixture
def serve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> Callable[..., Any]:
    """The app ``lovia web --home <tmp>/home ARGS`` would listen with; its
    ``listen`` holds what ``_listen`` was given, ``script`` the model's turns."""
    home = tmp_path / "home"
    write_config(home=home)
    monkeypatch.chdir(tmp_path)
    turns: list[Any] = []
    monkeypatch.setattr(
        models_module, "provider_from_string", lambda *a, **k: ScriptedProvider(turns)
    )

    def _serve(*argv: str) -> Any:
        served: dict[str, Any] = {}
        monkeypatch.setattr(
            cli, "_listen", lambda app, **kw: served.update(app=app, **kw)
        )
        assert cli.main(["--home", str(home), *argv]) == 0
        served["app"].state.listen = served
        return served["app"]

    _serve.home = home  # type: ignore[attr-defined]
    _serve.script = turns  # type: ignore[attr-defined]
    return _serve


def _client(app: Any) -> TestClient:
    return TestClient(app, base_url="http://localhost")


def _rows(client: TestClient, **headers: str) -> dict[str, dict[str, Any]]:
    res = client.get("/api/extensions", headers=headers)
    assert res.status_code == 200, res.text
    return {row["id"]: row for row in res.json()}


# ----------------------------------------------------------------- loading -


def test_an_extension_adds_its_page_routes_and_tool(serve: Any) -> None:
    _place(serve.home, "hello", PAGE.replace("{tool}", "greet"))
    with _client(serve()) as c:
        assert _rows(c)["hello"] == {
            "id": "hello",
            "version": "0.1.0",
            "description": "hello for lovia web",
            "source": "",
            "status": "running",
            "error": None,
        }
        assert c.get("/ext/hello/hello").json() == {"data": "data"}
        script = c.get("/ext/hello/static/view.js")
        assert script.text == "// page"
        assert script.headers["cache-control"] == "no-cache"
        # The page imports it before it starts.
        assert "/ext/hello/static/view.js" in c.get("/").text
        assert "greet" in c.get("/api/agents/lovia").json()["tools"]
    assert (serve.home / "extensions" / "hello" / "data").is_dir()


STYLED = """
from pathlib import Path
from lovia.web.extensions import Extension

def extension(ctx):
    static = Path(__file__).parent / "static"
    static.mkdir(exist_ok=True)
    (static / "view.css").write_text("{css}")
    return Extension(static=static, styles=["view.css"])
"""


def test_styles_load_in_the_head_after_lovias_own_by_id(serve: Any) -> None:
    _place(serve.home, "zebra", STYLED.replace("{css}", ".z {}"))
    _place(serve.home, "apple", STYLED.replace("{css}", ".a {}"))
    with _client(serve()) as c:
        page = c.get("/").text
        head = page[: page.index("</head>")]
        own = head.index("styles.css")
        apple = head.index('href="/ext/apple/static/view.css"')
        zebra = head.index('href="/ext/zebra/static/view.css"')
        assert own < apple < zebra
        assert c.get("/ext/apple/static/view.css").text == ".a {}"


def test_styles_without_static_fail_to_load(serve: Any) -> None:
    code = (
        "from lovia.web.extensions import Extension\n"
        "def extension(ctx):\n"
        "    return Extension(styles=['view.css'])\n"
    )
    _place(serve.home, "bare", code)
    with _client(serve()) as c:
        row = _rows(c)["bare"]
        assert row["status"] == "error"
        assert "styles are files in static" in row["error"]


def test_one_that_fails_to_load_is_skipped_and_said(serve: Any) -> None:
    _place(serve.home, "broken", "raise RuntimeError('boom')")
    _place(serve.home, "odd", "def extension(ctx):\n    return 'nothing'\n")
    _place(serve.home, "hello", PAGE.replace("{tool}", "greet"))
    # No entry point by its directory's name.
    shutil.copytree(
        serve.home / "extensions" / "odd", serve.home / "extensions" / "renamed"
    )
    app = serve()
    banner = app.state.listen["banner"]
    assert "extensions failed to load: broken, odd, renamed" in banner
    with _client(app) as c:
        rows = _rows(c)
        assert rows["hello"]["status"] == "running"
        assert rows["broken"]["status"] == "error"
        assert "RuntimeError: boom" in rows["broken"]["error"]
        assert "not an Extension" in rows["odd"]["error"]
        assert "entry point named 'renamed'" in rows["renamed"]["error"]
        assert c.get("/ext/hello/hello").status_code == 200


def test_a_lifespan_that_fails_stops_no_other(serve: Any, tmp_path: Path) -> None:
    lifespan = """
from contextlib import asynccontextmanager
from pathlib import Path
from lovia.web.extensions import Extension

def extension(ctx):
    @asynccontextmanager
    async def lifespan(app):
        {enter}
        yield
        (ctx.data / "left").touch()
        {leave}

    return Extension(lifespan=lifespan)
"""
    _place(
        serve.home,
        "a-fails",
        lifespan.replace("{enter}", "raise RuntimeError('no start')").replace(
            "{leave}", "pass"
        ),
    )
    _place(
        serve.home,
        "b-leaves-badly",
        lifespan.replace("{enter}", "pass").replace("{leave}", "raise RuntimeError"),
    )
    _place(
        serve.home,
        "c-fine",
        lifespan.replace("{enter}", "pass").replace("{leave}", "pass"),
    )
    with _client(serve()) as c:
        rows = _rows(c)
        assert "lifespan: RuntimeError: no start" in rows["a-fails"]["error"]
        assert rows["c-fine"]["status"] == "running"
    for name, left in (("a-fails", False), ("b-leaves-badly", True), ("c-fine", True)):
        assert (serve.home / "extensions" / name / "data" / "left").exists() is left


@pytest.mark.parametrize("flag", ["--readonly", "--no-workspace"])
def test_a_locked_server_installs_and_updates_none(
    serve: Any, tmp_path: Path, flag: str
) -> None:
    _place(serve.home, "hello", PAGE.replace("{tool}", "greet"))
    with _client(serve(flag)) as c:
        for res in (
            c.post("/api/extensions", json={"source": str(tmp_path)}),
            c.post("/api/extensions/hello/update"),
        ):
            detail = res.json()["detail"]
            assert (res.status_code, detail["code"], detail["hint"]) == (
                403,
                "workspace_locked",
                f"started with {flag}",
            )
        # Removing one is still the operator's to do.
        assert c.delete("/api/extensions/hello").status_code == 204


def test_no_extensions_loads_none_and_offers_none(serve: Any) -> None:
    _place(serve.home, "hello", PAGE.replace("{tool}", "greet"))
    with _client(serve("--no-extensions")) as c:
        assert c.get("/api/extensions").status_code == 404
        assert c.get("/ext/hello/hello").status_code == 404
        assert "greet" not in c.get("/api/agents/lovia").json()["tools"]


# ------------------------------------------------------------------- guard -


def test_routes_sit_behind_the_token_and_static_does_not(serve: Any) -> None:
    _place(serve.home, "hello", PAGE.replace("{tool}", "greet"))
    auth = {"Authorization": "Bearer s3cret"}
    with _client(serve("--token", "s3cret")) as c:
        for method, path in (
            ("GET", "/ext/hello/hello"),
            ("POST", "/ext/hello/echo"),
            ("GET", "/api/extensions"),
            ("POST", "/api/extensions"),
            ("POST", "/api/extensions/resolve"),
            ("POST", "/api/extensions/hello/update"),
            ("DELETE", "/api/extensions/hello"),
        ):
            assert c.request(method, path, json={"source": "x"}).status_code == 401
        assert c.get("/ext/hello/hello", headers=auth).status_code == 200
        assert _rows(c, **auth)["hello"]["status"] == "running"
        assert c.get("/ext/hello/static/view.js").status_code == 200


def test_without_a_token_only_a_local_host_is_answered(serve: Any) -> None:
    _place(serve.home, "hello", PAGE.replace("{tool}", "greet"))
    with _client(serve()) as c:
        foreign = {"Host": "evil.example"}
        assert c.get("/ext/hello/hello", headers=foreign).status_code == 403
        res = c.post("/api/extensions", json={"source": "x"}, headers=foreign)
        assert res.json()["detail"]["code"] == "local_origin_required"


# --------------------------------------------------------------- customize -


def test_customize_chains_in_load_order_and_a_bad_one_is_skipped(serve: Any) -> None:
    _place(serve.home, "a-first", PAGE.replace("{tool}", "first"))
    # The same tool name again: an agent no run could start on.
    _place(serve.home, "b-clash", PAGE.replace("{tool}", "first"))
    _place(
        serve.home,
        "c-raises",
        "from lovia.web.extensions import Extension\n"
        "def boom(agent):\n    raise RuntimeError('no')\n"
        "def extension(ctx):\n    return Extension(customize=boom)\n",
    )
    _place(serve.home, "d-last", PAGE.replace("{tool}", "last"))
    with _client(serve()) as c:

        def check() -> None:
            tools = c.get("/api/agents/lovia").json()["tools"]
            assert tools.count("first") == 1 and "last" in tools
            assert tools.index("first") < tools.index("last")
            rows = _rows(c)
            assert rows["a-first"]["status"] == rows["d-last"]["status"] == "running"
            assert "tool name already taken: first" in rows["b-clash"]["error"]
            assert "customize: RuntimeError: no" in rows["c-raises"]["error"]
            # Skipped as a customizer only: its page still answers.
            assert c.get("/ext/b-clash/hello").status_code == 200

        check()
        # A save in Settings rebuilds the agent through the same chain, and
        # is not refused for an extension's sake.
        res = c.put("/api/config/assistant", json={"search": False})
        assert res.status_code == 200, res.text
        assert "web_search" not in c.get("/api/agents/lovia").json()["tools"]
        check()


# --------------------------------------------------------------- ctx.model -

ASK = """
from fastapi import APIRouter
from lovia import Agent
from lovia.exceptions import UserError
from lovia.web.extensions import Extension

def extension(ctx):
    router = APIRouter()
    early = ""
    try:
        ctx.model()
    except UserError as exc:
        early = str(exc)

    @router.post("/ask")
    async def ask(body: dict) -> dict:
        try:
            model = ctx.model(*body.get("role", []))
        except UserError as exc:
            return {"error": str(exc)}
        agent = Agent(name="ask", instructions="Answer in a word.", model=model)
        return {"output": (await agent.run(body["text"])).output, "early": early}

    return Extension(router=router)
"""

TWO_MODELS = [
    {"id": "big", "model": "openai:gpt-big", "api_key": "sk-abcdefghijkl9876"},
    {"id": "small", "model": "openai:gpt-small", "api_key": "sk-abcdefghijkl9876"},
]


@pytest.fixture
def ask(
    serve: Any, monkeypatch: pytest.MonkeyPatch, write_config: Callable[..., Path]
) -> Callable[..., Any]:
    """``serve`` with the ASK extension, on models that answer with their
    own name; ``ask(client, *role)`` is what the extension's agent said."""
    from lovia.web import builder

    def provider(spec: str, **_: Any) -> ScriptedProvider:
        return ScriptedProvider([text(spec)] * 20)

    monkeypatch.setattr(models_module, "provider_from_string", provider)
    monkeypatch.setattr(builder, "provider_from_string", provider)
    _place(serve.home, "ask", ASK)

    def _ask(c: TestClient, *role: str) -> dict[str, Any]:
        res = c.post("/ext/ask/ask", json={"text": "hi", "role": list(role)})
        assert res.status_code == 200, res.text
        return res.json()

    _ask.write = lambda **kw: write_config(home=serve.home, **kw)  # type: ignore[attr-defined]
    _ask.serve = serve  # type: ignore[attr-defined]
    return _ask


def test_ctx_model_is_the_aux_model_and_chat_on_request(ask: Any) -> None:
    ask.write(models=TWO_MODELS, roles={"chat": "big", "aux": "small"})
    with _client(ask.serve()) as c:
        said = ask(c)
        assert said["output"] == "openai:gpt-small"
        # Asked for in build(), before the server serves: said, not served.
        assert "before the server" in said["early"]
        assert ask(c, "chat")["output"] == "openai:gpt-big"


@pytest.mark.parametrize("aux", [None, False])
def test_ctx_model_without_an_aux_model_is_the_chat_model(ask: Any, aux: Any) -> None:
    ask.write(models=TWO_MODELS, roles={"chat": "big", "aux": aux})
    with _client(ask.serve()) as c:
        assert ask(c)["output"] == ask(c, "chat")["output"] == "openai:gpt-big"


def test_ctx_model_follows_a_save_in_settings(ask: Any) -> None:
    ask.write(models=TWO_MODELS, roles={"chat": "big"})
    with _client(ask.serve()) as c:
        assert ask(c)["output"] == "openai:gpt-big"
        assert c.put("/api/config/roles", json={"aux": "small"}).status_code == 200
        assert ask(c)["output"] == "openai:gpt-small"
        assert c.put("/api/config/roles", json={"chat": "small"}).status_code == 200
        assert ask(c, "chat")["output"] == "openai:gpt-small"


def test_ctx_model_with_no_model_configured_says_where_to_add_one(ask: Any) -> None:
    ask.write(models=[])
    with _client(ask.serve()) as c:
        error = ask(c)["error"]
        assert "no model is configured" in error
        assert "Settings → Models" in error


# ----------------------------------------------------------------- ctx.api -

LISTENER = """
import asyncio, json
from contextlib import asynccontextmanager, suppress
from lovia.web.extensions import Extension

def extension(ctx):
    seen = []

    def note(*step):
        seen.append(list(step))
        (ctx.data / "seen.json").write_text(json.dumps(seen))

    async def listen():
        try:
            # Sent while the lifespan is still starting: nothing listens yet.
            info = await ctx.api.get("/api/info")
            note("info", info.status_code)
            async with ctx.api.stream("GET", "/api/events") as events:
                note("events", events.status_code)
                turn = asyncio.create_task(ctx.api.post("/api/chat", json={"message": "hi"}))
                async for line in events.aiter_lines():
                    if line.startswith("event:") and "run_finished" in line:
                        break
                # Read off a stream that is still open.
                note("finished", (await turn).json()["output"])
            async with ctx.api.stream(
                "POST", "/api/chat/stream", json={"message": "again"}
            ) as chat:
                frames = [line async for line in chat.aiter_lines() if line.startswith("event:")]
                note("stream", len(frames) > 1)
        except Exception as exc:
            note("failed", repr(exc))
        note("end")

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(listen())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return Extension(lifespan=lifespan)
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.parametrize(
    "argv",
    [
        (),
        ("--token", "s3cret", "--root-path", "/lovia"),
        # A wildcard bind is reached over loopback, with the generated token.
        ("--host", "0.0.0.0", "--readonly"),
    ],
    ids=["loopback", "token+root-path", "wildcard"],
)
def test_ctx_api_streams_from_the_listening_server(
    serve: Any, argv: tuple[str, ...]
) -> None:
    import uvicorn

    directory = _place(serve.home, "listener", LISTENER)
    serve.script.extend([text("hello"), text("hello again")])
    app = serve("--port", str(_free_port()), *argv)
    listen = app.state.listen
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=listen["host"],
            port=listen["port"],
            root_path=listen["root_path"],
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    seen = directory / "data" / "seen.json"
    steps: list[Any] = []
    try:
        deadline = time.monotonic() + 30
        while ["end"] not in steps and time.monotonic() < deadline:
            time.sleep(0.05)
            if seen.exists():
                steps = json.loads(seen.read_text() or "[]")
    finally:
        server.should_exit = True
        thread.join(10)
    assert steps == [
        ["info", 200],
        ["events", 200],
        ["finished", "hello"],
        ["stream", True],
        ["end"],
    ]


def test_api_base_url() -> None:
    assert ext.api_base_url("127.0.0.1", 5683) == "http://127.0.0.1:5683"
    assert ext.api_base_url("0.0.0.0", 80) == "http://127.0.0.1:80"
    assert ext.api_base_url("::", 80) == "http://[::1]:80"
    assert ext.api_base_url("192.168.1.5", 80) == "http://192.168.1.5:80"
    assert ext.api_base_url("localhost", 80) == "http://localhost:80"


# --------------------------------------------------------------- installer -


def test_a_source_is_resolved_to_what_the_installer_gets(tmp_path: Path) -> None:
    hub = "https://github.com/owner/repo"
    for given, resolved in {
        hub: f"{hub}/archive/HEAD.zip",
        f"{hub}/": f"{hub}/archive/HEAD.zip",
        f"{hub}.git": f"{hub}/archive/HEAD.zip",
        f"{hub}@v1.2": f"{hub}/archive/v1.2.zip",
        f"{hub}/tree/main": f"{hub}/archive/main.zip",
        # A folder's address, as the browser shows it.
        f"{hub}/tree/main/examples/reading-list": (
            f"{hub}/archive/main.zip#subdirectory=examples/reading-list"
        ),
        f"{hub}/tree/v2/ext/": f"{hub}/archive/v2.zip#subdirectory=ext",
        # Already resolved, or not GitHub's page: as given.
        f"{hub}/archive/HEAD.zip": f"{hub}/archive/HEAD.zip",
        "lovia-hello": "lovia-hello",
        "lovia-hello==1.0": "lovia-hello==1.0",
        "git+ssh://git@example.com/a/b.git": "git+ssh://git@example.com/a/b.git",
        f"  {EXAMPLE}  ": str(EXAMPLE.resolve()),
    }.items():
        assert ext.resolve_source(given) == resolved
    archive = tmp_path / "ext.zip"
    archive.touch()
    assert ext.resolve_source(str(archive)) == str(archive.resolve())
    for bad in (
        "",
        "-r requirements.txt",
        "--index-url=x",
        "a b",
        "./nowhere",
        "x.zip",
    ):
        with pytest.raises(UserError):
            ext.resolve_source(bad)


def test_the_install_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target, pins = tmp_path / "site", tmp_path / "c.txt"
    tail = ["--target", str(target), "--constraint", str(pins), "--", "pkg"]
    monkeypatch.setattr(ext.importlib.util, "find_spec", lambda name: object())
    assert ext.install_command(target, pins, "pkg") == [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--no-input",
        "--disable-pip-version-check",
        *tail,
    ]
    # A virtualenv uv made has no pip.
    monkeypatch.setattr(ext.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(ext.shutil, "which", lambda name: "/bin/uv")
    assert ext.install_command(target, pins, "pkg") == [
        "/bin/uv",
        "pip",
        "install",
        "--python",
        sys.executable,
        *tail,
    ]
    monkeypatch.setattr(ext.shutil, "which", lambda name: None)
    with pytest.raises(UserError, match="neither pip nor uv") as err:
        ext.install_command(target, pins, "pkg")
    assert "ensurepip" in (err.value.hint or "")


def test_constraints_pin_the_environment_not_other_extensions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "extensions"
    site = _place(tmp_path, "hello", "") / "site"
    monkeypatch.syspath_prepend(str(site))
    pins = ext._constraints(root).splitlines()
    assert any(pin.startswith("httpx==") for pin in pins)
    assert not any(pin.startswith("ext_hello") for pin in pins)


def _wheel(to: Path) -> Path:
    """The reading-list example as a wheel, built by hand: installing it
    needs no build backend, so no network."""
    path = to / "lovia_reading_list-0.1.0-py3-none-any.whl"
    info = "lovia_reading_list-0.1.0.dist-info"
    with zipfile.ZipFile(path, "w") as wheel:
        for file in sorted((EXAMPLE / "lovia_reading_list").rglob("*")):
            if file.is_file() and "__pycache__" not in file.parts:
                wheel.write(file, file.relative_to(EXAMPLE).as_posix())
        wheel.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\nName: lovia-reading-list\nVersion: 0.1.0\n",
        )
        wheel.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\n"
            "Tag: py3-none-any\n",
        )
        wheel.writestr(
            f"{info}/entry_points.txt",
            f"[{ext.GROUP}]\nreading-list = lovia_reading_list:extension\n",
        )
        wheel.writestr(f"{info}/RECORD", "")
    return path


def _installer() -> None:
    try:
        ext.install_command(Path("t"), Path("c"), "x")
    except UserError:
        pytest.skip("neither pip nor uv here")


def test_install_restart_use_update_remove(serve: Any, tmp_path: Path) -> None:
    """The reading-list example from a local wheel, through the routes
    Settings calls: installed, loaded by the next start, used, updated,
    removed."""
    _installer()
    wheel = _wheel(tmp_path)
    home = serve.home / "extensions" / "reading-list"
    with _client(serve()) as c:
        assert _rows(c) == {}
        res = c.post("/api/extensions/resolve", json={"source": f" {wheel} "})
        assert res.json() == {"source": str(wheel.resolve())}
        res = c.post("/api/extensions", json=res.json())
        assert res.status_code == 201, res.text
        assert res.json() == {
            "id": "reading-list",
            "version": "0.1.0",
            "description": "",  # its METADATA has no Summary
            "source": str(wheel.resolve()),
            "status": "pending",
            "error": None,
        }
        # On disk only: this process serves nothing of it yet.
        assert c.get("/ext/reading-list/links").status_code == 404
        again = c.post("/api/extensions", json={"source": str(wheel)})
        assert again.status_code == 400
        assert "already installed" in again.json()["detail"]["message"]
    assert not [d for d in home.parent.iterdir() if d.name.startswith(".")]

    serve.script.extend(
        [
            call("save_for_later", {"url": "https://example.com/a", "title": "A"}),
            text("Saved."),
        ]
    )
    with _client(serve()) as c:
        assert _rows(c)["reading-list"]["status"] == "running"
        assert "/ext/reading-list/static/view.js" in c.get("/").text
        assert "registerView" in c.get("/ext/reading-list/static/view.js").text
        assert (
            c.post("/api/chat", json={"message": "save it"}).json()["output"]
            == "Saved."
        )
        link = {"url": "https://example.com/a", "title": "A"}
        assert c.get("/ext/reading-list/links").json() == [link]

        res = c.post("/api/extensions/reading-list/update")
        assert res.status_code == 200, res.text
        assert res.json()["status"] == "pending"
        # The new site/ waits beside the one this process imports from.
        assert (home / ext._NEXT / "lovia_reading_list").is_dir()
        assert (home / "site" / "lovia_reading_list").is_dir()
        assert c.get("/ext/reading-list/links").json() == [link]

    with _client(serve()) as c:
        # The next start swapped it in; data/ stayed.
        assert _rows(c)["reading-list"]["status"] == "running"
        assert not (home / ext._NEXT).exists()
        assert c.get("/ext/reading-list/links").json() == [link]
        removed = c.delete("/ext/reading-list/links", params={"url": link["url"]})
        assert removed.json() == []

        assert c.delete("/api/extensions/reading-list").status_code == 204
        # Marked, not deleted: this process still runs its code.
        assert (home / ext._REMOVED).exists()
        assert (home / "site" / "lovia_reading_list").is_dir()
        assert _rows(c)["reading-list"]["status"] == "removed"
        again = c.post("/api/extensions", json={"source": str(wheel)})
        assert again.status_code == 400
        assert "restart" in again.json()["detail"]["hint"]
        gone = c.delete("/api/extensions/reading-list")
        assert gone.status_code == 404
        assert gone.json()["detail"]["code"] == "extension_not_found"
        assert c.post("/api/extensions/reading-list/update").status_code == 404
    with _client(serve()) as c:
        assert _rows(c) == {}
    assert not home.exists()


def test_a_repository_zip_installs(serve: Any, tmp_path: Path) -> None:
    """A source archive with one top-level folder, as GitHub's are. Building
    it fetches the build backend: skipped where that cannot be had."""
    _installer()
    archive = tmp_path / "reading-list-main.zip"
    with zipfile.ZipFile(archive, "w") as out:
        for file in sorted(EXAMPLE.rglob("*")):
            if file.is_file() and "__pycache__" not in file.parts:
                name = Path("reading-list-main") / file.relative_to(EXAMPLE)
                out.write(file, name.as_posix())
    with _client(serve()) as c:
        res = c.post("/api/extensions", json={"source": str(archive)})
        if res.status_code == 400 and "setuptools" in res.text:
            pytest.skip("no build backend without the network")
        assert res.status_code == 201, res.text
        assert res.json()["id"] == "reading-list"
    with _client(serve()) as c:
        assert _rows(c)["reading-list"]["status"] == "running"


def test_what_is_not_an_extension_is_not_kept(
    serve: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []

    async def fake_run(command: list[str]) -> None:
        commands.append(command)
        site = Path(command[command.index("--target") + 1])
        (site / "plain-1.0.dist-info").mkdir(parents=True)
        (site / "plain-1.0.dist-info" / "METADATA").write_text(
            "Name: plain\nVersion: 1.0\n"
        )

    monkeypatch.setattr(ext, "_run", fake_run)
    with _client(serve()) as c:
        res = c.post("/api/extensions", json={"source": "plain"})
        assert res.status_code == 400
        assert "not a lovia extension" in res.json()["detail"]["message"]
        assert "lovia.web.extensions" in res.json()["detail"]["hint"]
        assert commands[0][-2:] == ["--", "plain"]
        assert list((serve.home / "extensions").iterdir()) == []
        res = c.post("/api/extensions", json={"source": "--upgrade pip"})
        assert res.status_code == 400 and len(commands) == 1


def test_a_failed_install_says_the_installers_last_lines(
    serve: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = (
        "import sys; print('\\n'.join(f'line {i}' for i in range(20))); sys.exit(1)"
    )
    monkeypatch.setattr(
        ext, "install_command", lambda *a: [sys.executable, "-c", script]
    )
    with _client(serve()) as c:
        res = c.post("/api/extensions", json={"source": "pkg"})
        assert res.status_code == 400
        message = res.json()["detail"]["message"]
        assert message.endswith("line 19") and "line 12" in message
        assert "line 11" not in message
    assert list((serve.home / "extensions").iterdir()) == []


async def test_a_second_change_while_one_runs_is_refused(tmp_path: Path) -> None:
    extensions = ext.Extensions(tmp_path, base_url="http://127.0.0.1:9")

    async def change() -> str:
        return "done"

    async with extensions._busy:
        with pytest.raises(WebError) as refused:
            await extensions._changing(change())
    assert (refused.value.status_code, refused.value.code) == (409, "extension_busy")
    assert await extensions._changing(change()) == "done"


def test_leftovers_are_cleared_at_the_next_start(serve: Any) -> None:
    root = serve.home / "extensions"
    (root / ".staging-abc" / "site").mkdir(parents=True)
    gone = _place(serve.home, "gone", PAGE.replace("{tool}", "greet"))
    (gone / ".removed").touch()
    with _client(serve()) as c:
        assert _rows(c) == {}
    assert list(root.iterdir()) == []


# ---------------------------------------------------------------- baseline -


def test_the_assistant_cannot_write_into_installed_extensions() -> None:
    home = Path("~").expanduser().as_posix()
    for policy in (WorkspacePolicy.coding(), WorkspacePolicy.trusted()):
        target = f"{home}/.lovia/extensions/x/site/mod.py"
        write = policy.decide_path(rel=None, abs_posix=target, op="write")
        assert write.action == "deny" and "extensions" in write.reason
    read = WorkspacePolicy.trusted().decide_path(rel=None, abs_posix=target, op="read")
    assert read.action != "deny"


# ---------------------------------------------------------------- catalog -


def test_the_official_list_is_fetched_once_a_day_and_empty_offline(
    serve: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers: list[Any] = [
        OSError("offline"),
        {
            "extensions": [
                {
                    "id": "todos",
                    "source": "https://github.com/cymoo/lovia-extensions/tree/main/todos",
                    "description": {"en": "To-dos", "zh": "待办"},
                },
                {"id": "Bad Id", "source": "https://x"},  # skipped
                {"id": "plain", "source": "file:///etc"},  # skipped
                {"id": "no-source"},  # skipped
            ]
        },
        OSError("gone again"),
    ]

    async def fetch() -> list[ext.Official]:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return ext._catalog(answer)

    monkeypatch.setattr(ext, "fetch_catalog", fetch)
    with _client(serve()) as c:
        # Can't be reached: nothing offered, and asked again next time.
        assert c.get("/api/extensions/official").json() == []
        todos = {
            "id": "todos",
            "source": "https://github.com/cymoo/lovia-extensions/tree/main/todos",
            "description": {"en": "To-dos", "zh": "待办"},
        }
        assert c.get("/api/extensions/official").json() == [todos]
        assert c.get("/api/extensions/official").json() == [todos]  # not asked
        assert len(answers) == 1
        monkeypatch.setattr(ext, "CATALOG_EVERY", 0.0)  # a day on
        # A day on, a failed ask keeps the last list.
        assert c.get("/api/extensions/official").json() == [todos]
        assert answers == []


def test_a_catalog_of_another_shape_offers_nothing() -> None:
    assert ext._catalog([]) == []
    assert ext._catalog({"extensions": "todos"}) == []
    assert ext._catalog({}) == []
