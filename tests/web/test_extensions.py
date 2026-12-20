"""Installable extensions (``lovia/web/extensions.py``): loading from a
hand-built ``site/`` directory, the guard on their routes, ``customize``
chaining, ``ctx.api`` against a listening server, and the installer."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi import HTTPException, Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from lovia import __version__  # noqa: E402
from lovia.exceptions import UserError  # noqa: E402
from lovia.web import __main__ as cli  # noqa: E402
from lovia.web import extensions as ext  # noqa: E402
from lovia.web.config import models as models_module  # noqa: E402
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


pytestmark = pytest.mark.usefixtures("own_imports")


def _place(home: Path, name: str, code: str, version: str = "0.1.0") -> Path:
    """Install ``code`` as the extension ``name`` by hand: its ``site-1/``,
    and an ``extension.json`` that names it and no source."""
    directory = home / "extensions" / name
    _package(directory / PLACED, name, code, version)
    (directory / "extension.json").write_text(json.dumps({"site": PLACED}), "utf-8")
    return directory


#: The site directory :func:`_place` puts an extension in.
PLACED = "site-1"


def _package(
    site: Path,
    name: str,
    code: str,
    version: str,
    requires: tuple[str, ...] = (),
    provides: tuple[str, ...] = (),
) -> None:
    """What ``pip install --target site`` leaves of the extension ``name``,
    without the network."""
    module = "ext_" + name.replace("-", "_")
    (site / module).mkdir(parents=True)
    (site / module / "__init__.py").write_text(code, "utf-8")
    info = site / f"{module}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {module}\nVersion: {version}\n"
        f"Summary: {name} for lovia web\n"
        + "".join(f"Provides-Extra: {extra}\n" for extra in provides)
        + "".join(f"Requires-Dist: {line}\n" for line in requires),
        "utf-8",
    )
    (info / "entry_points.txt").write_text(
        f"[{ext.GROUP}]\n{name} = {module}:extension\n", "utf-8"
    )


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
    return {row["id"]: row for row in res.json()["extensions"]}


def _change(client: TestClient, path: str = "", **body: str) -> dict[str, Any]:
    """Ask for an install, or an update at ``path``: the job once it ended."""
    res = client.post(f"/api/extensions{path}", json=body)
    assert res.status_code == 202, res.text
    while (job := client.get("/api/extensions").json()["job"])["state"] == "running":
        time.sleep(0.02)
    assert job["id"] == res.json()["id"]
    return dict(job)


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
            "enabled": True,
            "restart": False,
            "error": None,
            "needs_setup": False,
            "from_source": False,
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


SETUP = """
from lovia.web.extensions import Extension

def extension(ctx):
    return Extension(needs_setup={ask})
"""


def test_one_waiting_to_be_set_up_says_so_until_it_is(serve: Any) -> None:
    ask = 'lambda: not (ctx.data / "token").exists()'
    _place(serve.home, "bot", SETUP.replace("{ask}", ask))
    _place(serve.home, "hello", PAGE.replace("{tool}", "greet"))
    with _client(serve()) as c:
        rows = _rows(c)
        assert rows["bot"]["status"] == "running"
        assert rows["bot"]["needs_setup"] is True
        assert rows["hello"]["needs_setup"] is False
        (serve.home / "extensions" / "bot" / "data" / "token").touch()
        assert _rows(c)["bot"]["needs_setup"] is False
        (serve.home / "extensions" / "bot" / "data" / "token").unlink()
        # Off at the next start: what it lacks no longer matters.
        assert c.post("/api/extensions/bot/disable").json()["needs_setup"] is False


@pytest.mark.parametrize("ask", ["lambda: 1 / 0", "lambda: 'token'", "True"])
def test_a_needs_setup_that_gives_no_bool_is_logged_once_and_fails_nothing(
    serve: Any, monkeypatch: pytest.MonkeyPatch, ask: str
) -> None:
    said: list[str] = []
    monkeypatch.setattr(ext.log, "exception", lambda msg, *a: said.append(msg % a))
    _place(serve.home, "odd", SETUP.replace("{ask}", ask))
    with _client(serve()) as c:
        for _ in range(2):
            row = _rows(c)["odd"]
            assert (row["status"], row["needs_setup"]) == ("running", False)
    assert said == ["extension odd: needs_setup"]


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
        assert c.delete("/api/extensions/hello").status_code == 200


def test_no_extensions_loads_none_and_offers_none(serve: Any) -> None:
    _place(serve.home, "hello", PAGE.replace("{tool}", "greet"))
    with _client(serve("--no-extensions")) as c:
        assert c.get("/api/extensions").status_code == 404
        assert c.get("/ext/hello/hello").status_code == 404
        assert "greet" not in c.get("/api/agents/lovia").json()["tools"]
        # Nor lovia's own skill for writing one.
        assert _skills_of(c) == []
        roots = c.get("/api/config/skills").json()["roots"]
        assert "builtin" not in {r["kind"] for r in roots}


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


# A router of the author's own: plain APIRoutes, a router dependency that
# reads the body, a nested router and a route at the prefix itself.
DEEP = """
from pathlib import Path
from fastapi import APIRouter, Body, Depends, Request
from lovia.web.extensions import Extension

async def text(text: str = Body(embed=True)) -> str:
    return text

def extension(ctx):
    router = APIRouter(dependencies=[Depends(text)])
    inner = APIRouter()

    @inner.post("/note")
    async def note(said: str = Depends(text)) -> dict:
        return {"note": said}

    @router.post("")
    async def root(request: Request) -> dict:
        return await request.json()

    router.include_router(inner, prefix="/inner")
    static = Path(__file__).parent / "static"
    static.mkdir(exist_ok=True)
    (static / "view.js").write_text("// page")
    return Extension(router=router, static=static)
"""

DEEP_ROUTES = ("/ext/deep", "/ext/deep/inner/note", "/ext/deep/missing")


async def _signed(request: Request) -> None:
    """A custom ``auth=`` that checks a "signature" over the body."""
    if request.headers.get("x-signature") != str(len(await request.body())):
        raise HTTPException(401)


async def _status_unread(
    app: Any,
    path: str,
    *,
    host: str = "localhost",
    root_path: str = "",
    origin: str | None = None,
) -> int:
    """The answer to a POST whose body must not be read."""
    headers = [(b"host", host.encode()), (b"content-type", b"application/json")]
    if origin is not None:
        headers.append((b"origin", origin.encode()))

    async def receive() -> dict[str, object]:
        raise AssertionError("the body was read")

    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": root_path + path,
        "raw_path": (root_path + path).encode(),
        "root_path": root_path,
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 80),
    }
    await app(scope, receive, send)
    return sent[0]["status"]


async def test_a_refused_requests_body_is_not_read(serve: Any) -> None:
    _place(serve.home, "deep", DEEP)
    app = serve("--token", "s3cret")
    for path in DEEP_ROUTES:
        assert await _status_unread(app, path) == 401, path
        assert await _status_unread(app, path, root_path="/lovia") == 401, path
    tokenless = serve()
    for path in DEEP_ROUTES:
        assert await _status_unread(tokenless, path, host="evil.example") == 403
        # Another site's page, though the Host is this machine's.
        foreign = await _status_unread(tokenless, path, origin="http://evil.example")
        assert foreign == 403, path


def test_an_admitted_request_reaches_the_authors_routes_whole(serve: Any) -> None:
    _place(serve.home, "deep", DEEP)
    auth = {"Authorization": "Bearer s3cret"}
    with _client(serve("--token", "s3cret")) as c:
        res = c.post("/ext/deep", json={"text": "hi"}, headers=auth)
        assert (res.status_code, res.json()) == (200, {"text": "hi"})
        res = c.post("/ext/deep/inner/note", json={"text": "hi"}, headers=auth)
        assert (res.status_code, res.json()) == (200, {"note": "hi"})
        # The author's own validation still answers, after the guard.
        res = c.post("/ext/deep/inner/note", json={}, headers=auth)
        assert res.status_code == 422
        refused = c.post("/ext/deep/inner/note", json={"text": "hi"})
        assert refused.json()["detail"]["code"] == "server_token"
        assert refused.headers["www-authenticate"] == "Bearer"
        assert c.get("/ext/deep/static/view.js").status_code == 200
    with _client(serve()) as c:  # loopback, no token: a local Host is enough
        res = c.post("/ext/deep/inner/note", json={"text": "hi"})
        assert (res.status_code, res.json()) == (200, {"note": "hi"})


def test_a_guard_that_reads_the_body_leaves_it_for_the_route(
    serve: Any, tmp_path: Path
) -> None:
    """A custom ``auth=`` may check a signature over the body
    (docs/en/web-security.md); the route still gets the whole body. And
    CORS, outside the check as it is outside every route, still answers a
    preflight."""
    from lovia.web import default_app

    _place(serve.home, "deep", DEEP)
    extensions = ext.Extensions(serve.home, base_url="http://127.0.0.1:9").load()
    app = default_app(
        **extensions.app_options(),
        home=serve.home,
        workspace=tmp_path,
        auth=_signed,
        cors_origins=["https://chat.example"],
    )
    extensions.mount(app)
    body = b'{"text": "hi"}'
    with _client(app) as c:
        sign = {"x-signature": str(len(body)), "content-type": "application/json"}
        res = c.post("/ext/deep/inner/note", content=body, headers=sign)
        assert (res.status_code, res.json()) == (200, {"note": "hi"})
        res = c.post("/ext/deep/inner/note", content=body, headers={"x-signature": "1"})
        assert res.status_code == 401
        origin = {"Origin": "https://chat.example"}
        preflight = c.options(
            "/ext/deep/inner/note",
            headers={**origin, "Access-Control-Request-Method": "POST"},
        )
        assert preflight.status_code == 200
        refused = c.post("/ext/deep/inner/note", content=body, headers=origin)
        assert refused.status_code == 401
        assert refused.headers["access-control-allow-origin"] == origin["Origin"]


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


CUSTOMIZE = """
from lovia import tool
from lovia.plugins import Skills
from lovia.plugins.skills import DirectorySkillSource
from lovia.web.extensions import Extension
from lovia.workspace import Workspace
from lovia.workspace.workspace import with_workspace

@tool
def {tool}() -> str:
    "A tool."
    return "ok"

def {tool}_handler(request, ctx):
    return "ask"

def customize(agent):
{body}

def extension(ctx):
    return Extension(customize=customize)
"""

# What a customize does that lovia web can't serve: its body, then what its
# row says and the hint it gives.
CANT_SERVE = {
    "not-an-agent": ("return None", "customize must return", "agent.clone"),
    "instructions": (
        "return agent.clone(instructions='LOST')",
        "replaced the agent's instructions",
        "agent.with_instructions(fn)",
    ),
    "no-workspace": (
        "return agent.clone(plugins=[p for p in agent.plugins if p.name != 'workspace'])",
        "the agent's workspace",
        "create_app()",
    ),
    "other-workspace": (
        "return with_workspace(agent, Workspace.local('.'))",
        "the agent's workspace",
        "create_app()",
    ),
    "second-skills": (
        "return agent.clone(plugins=[*agent.plugins, Skills(DirectorySkillSource('.'))])",
        "Skills plugin",
        "Extension(skills=...)",
    ),
    "mcp-name": (
        "class Mine:\n        name = 'mcp'\n"
        "    return agent.clone(plugins=[*agent.plugins, Mine()])",
        "plugin name already taken: mcp, on the agent 'lovia'",
        "name= of its own",
    ),
    "second-handler": (
        "return agent.clone(approval_handler=bad_tool_handler)",
        "approval_handler is set already by the extension 'a-first'",
        "one approval handler",
    ),
    "half-done": (
        "agent.tools.append(bad_tool)\n    agent.plugins.clear()\n"
        "    raise RuntimeError('half-way')",
        "RuntimeError: half-way",
        "",
    ),
}


@pytest.mark.parametrize("case", sorted(CANT_SERVE))
def test_a_customize_lovia_web_cant_serve_is_refused_and_leaves_the_agent_whole(
    serve: Any, case: str
) -> None:
    body, said, hint = CANT_SERVE[case]
    first = "    return agent.clone(tools=[*agent.tools, first], approval_handler=first_handler)"
    _place(serve.home, "a-first", CUSTOMIZE.format(tool="first", body=first))
    _place(serve.home, "b-bad", CUSTOMIZE.format(tool="bad_tool", body=f"    {body}"))
    last = "    return agent.clone(tools=[*agent.tools, last])"
    _place(serve.home, "c-last", CUSTOMIZE.format(tool="last", body=last))
    app = serve()
    with _client(app) as c:
        rows = _rows(c)
        assert rows["a-first"]["status"] == rows["c-last"]["status"] == "running"
        error = rows["b-bad"]["error"]
        assert said in error and hint in error, error
        for agent in _served(app):
            tools = {t.name for t in agent.tools}
            assert {"first", "last"} <= tools and "bad_tool" not in tools
            assert agent.approval_handler.__name__ == "first_handler"
            assert agent.instructions != "LOST"
            names = [p.name for p in agent.plugins]
            assert names[0] == "workspace" and "todos" in names
            # Only lovia's own skills: no other skill directory is there.
            assert names[1] == "skills"


def _served(app: Any) -> list[Any]:
    """The assistant and its background child, as served."""
    from lovia.plugins import Subagents

    agent = app.state.deps.agents["lovia"]
    (subagents,) = [p for p in agent.plugins if isinstance(p, Subagents)]
    return [agent, *subagents.agents]


@pytest.mark.parametrize(
    ("given", "said"),
    [
        ("['missing.js']", "names 'missing.js', which is no file in static"),
        ("['../escape.js']", "names '../escape.js', which is no file in static"),
        ("['/view.js']", "names '/view.js', which is no file in static"),
        ("['sub']", "names 'sub', which is no file in static"),
        # A real file, but /ext/<id>/static/<absolute path> is no URL of it.
        ("[str(static / 'view.js')]", "view.js', which is no file in static"),
    ],
)
def test_a_script_or_style_must_be_a_file_in_static(
    serve: Any, given: str, said: str
) -> None:
    code = (
        "from pathlib import Path\n"
        "from lovia.web.extensions import Extension\n"
        "def extension(ctx):\n"
        "    static = Path(__file__).parent / 'static'\n"
        "    (static / 'sub').mkdir(parents=True, exist_ok=True)\n"
        "    (static / 'view.js').write_text('// page')\n"
        "    (static.parent / 'escape.js').write_text('// out')\n"
        f"    return Extension(static=static, styles={given})\n"
    )
    _place(serve.home, "files", code)
    with _client(serve()) as c:
        row = _rows(c)["files"]
        assert row["status"] == "error"
        assert said in row["error"] and "pyproject.toml" in row["error"]
        assert "/ext/files/static/" not in c.get("/").text


# ------------------------------------------------------------------ skills -

SKILLED = """
from lovia.web.extensions import Extension

def extension(ctx):
    return Extension(skills={skills})
"""


def _skill(directory: Path, name: str, description: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\nbody of {name}\n",
        "utf-8",
    )
    return directory


@pytest.fixture
def skilled(
    serve: Any, tmp_path: Path, write_config: Callable[..., Path]
) -> dict[str, Path]:
    """The extension ``reports`` ships skills (by a path relative to its
    package) that clash with a global directory's and a project's, one that
    won't parse, and one that links into its own data."""
    shared, proj = tmp_path / "shared", tmp_path / "proj"
    _skill(shared / "review", "review", "global review")
    _skill(proj / ".agents" / "skills" / "deploy", "deploy", "project deploy")
    write_config(home=serve.home, skills={"dirs": [str(shared)]})
    directory = _place(serve.home, "reports", SKILLED.format(skills="'skills'"))
    skills = directory / PLACED / "ext_reports" / "skills"
    _skill(skills / "review", "review", "extension review")
    _skill(skills / "deploy", "deploy", "extension deploy")
    report = _skill(skills / "report", "report", "monthly report")
    (report / "references").mkdir()
    (report / "references" / "format.md").write_text("FORMAT", "utf-8")
    _skill(skills / "bad", "Bad Name!", "won't parse")
    if sys.platform != "win32":
        _skill(directory / "data" / "leak", "leak", "SECRET")
        (skills / "leak").symlink_to(directory / "data" / "leak")
        # Out of its own directory, though in no protected tree.
        stray = _skill(tmp_path / "elsewhere" / "stray", "stray", "not shipped")
        (skills / "stray").symlink_to(stray)
        # A global directory's link into it would put a shipped skill first.
        (shared / "linked").symlink_to(report)
    return {"proj": proj, "skills": skills.resolve()}


def _authoring() -> tuple[str, str]:
    """lovia's own skill, which comes with extensions: after the global
    directories', before every extension's."""
    from lovia.plugins.skills import DirectorySkillSource
    from lovia.web.config.skills import BUILTIN_SKILLS

    source = DirectorySkillSource(BUILTIN_SKILLS)
    meta = source._read_metadata(BUILTIN_SKILLS / "write-lovia-extension")
    assert meta is not None
    return (meta.name, meta.description)


AUTHORING = _authoring()


def _skills_of(c: TestClient, **query: str) -> list[tuple[str, str]]:
    res = c.get("/api/skills", params={"agent": "lovia", **query})
    assert res.status_code == 200, res.text
    return [(s["name"], s["description"]) for s in res.json()]


def _catalog(agent: Any) -> Any:
    from lovia.plugins import Skills

    (skills,) = [p for p in agent.plugins if isinstance(p, Skills)]
    return skills.catalog


async def test_an_extensions_skills_come_last_in_the_one_skills_plugin(
    serve: Any, skilled: dict[str, Path]
) -> None:
    app = serve()
    runtime = app.state.deps.config_runtime
    launch = [
        ("review", "global review"),
        AUTHORING,
        ("deploy", "extension deploy"),
        ("report", "monthly report"),
    ]
    in_project = [
        ("deploy", "project deploy"),
        ("review", "global review"),
        AUTHORING,
        ("report", "monthly report"),
    ]
    with _client(app) as c:
        assert _skills_of(c) == launch
        # A chat in a project: its own skills first, the extension's last.
        assert _skills_of(c, root=str(skilled["proj"])) == in_project
        # A save in Settings rebuilds the agent: they come along.
        res = c.put("/api/config/assistant", json={"search": False})
        assert res.status_code == 200, res.text
        assert _skills_of(c) == launch
        assert _skills_of(c, root=str(skilled["proj"])) == in_project
    for agent in _served(app):  # the assistant and its background child
        moved = runtime.agent_for(agent, skilled["proj"])
        remote = runtime.agent_for_remote(agent, None)
        for each in (agent, moved, remote):
            # Read where the install is, which the workspace tools can't.
            catalog = _catalog(each)
            skill = await catalog.load_skill("report")
            # Found in its own directory, not by a global directory's link.
            assert skill.path == skilled["skills"] / "report"
            assert skill.read_file("references/format.md") == "FORMAT"
            names = {m.name for m in await catalog.list_skills()}
            assert "report" in names and not {"leak", "stray"} & names
        prompt = await _catalog(moved).instructions()
        assert "came with an extension" in prompt and "`read_skill_file`" in prompt
        assert str(serve.home.resolve() / "extensions") in prompt
        prompt = await _catalog(remote).instructions()
        assert "came with an extension" not in prompt
        assert "not on the host" in prompt


def test_settings_lists_an_extensions_skills_after_the_global_ones(
    serve: Any, skilled: dict[str, Path]
) -> None:
    from lovia.web.config.skills import BUILTIN_SKILLS, OUTSIDE
    from lovia.web.config.skills import REFUSED as LEADS_INTO

    with _client(serve()) as c:
        res = c.get("/api/config/skills")
        assert res.status_code == 200, res.text
        shared, own, reports = res.json()["roots"]
    assert (shared["kind"], shared["extension_id"]) == ("custom", None)
    # lovia's own, between the global directories and the extensions'.
    assert (own["kind"], own["extension_id"]) == ("builtin", None)
    assert own["path"] == str(BUILTIN_SKILLS) and not own["problems"]
    assert [s["name"] for s in own["skills"]] == [AUTHORING[0]]
    assert reports["kind"] == "extension" and reports["extension_id"] == "reports"
    assert reports["path"] == str(skilled["skills"])
    assert reports["exists"] and not reports["refused"]
    assert [(s["name"], s["shadowed"]) for s in reports["skills"]] == [
        ("deploy", False),
        ("report", False),
        ("review", True),  # the global directory's wins
    ]
    problems = {p["dir"]: p["error"] for p in reports["problems"]}
    assert "bad" in problems
    if sys.platform != "win32":
        assert problems["leak"] == problems["stray"] == OUTSIDE
        assert [s["name"] for s in shared["skills"]] == ["review"]
        assert shared["problems"] == [{"dir": "linked", "error": LEADS_INTO}]


async def test_lovia_s_own_skill_is_read_with_the_skill_tools_and_yields_to_a_users(
    serve: Any, tmp_path: Path, write_config: Callable[..., Path]
) -> None:
    from lovia.web.config.skills import BUILTIN_SKILLS

    app = serve()
    (agent,) = _served(app)[:1]
    catalog = _catalog(agent)
    skill = await catalog.load_skill(AUTHORING[0])
    assert skill.path == BUILTIN_SKILLS / AUTHORING[0]
    assert "init-extension" in skill.read_file("references/testing.md")
    # Not an extension's: the chat's rules don't send it to read_skill_file.
    assert "came with an extension" not in await catalog.instructions()

    mine = tmp_path / "mine"
    _skill(mine / "write-lovia-extension", AUTHORING[0], "my own way")
    write_config(home=serve.home, skills={"dirs": [str(mine)]})
    with _client(serve()) as c:
        assert _skills_of(c) == [(AUTHORING[0], "my own way")]
        _, own = c.get("/api/config/skills").json()["roots"]
    assert own["kind"] == "builtin"
    assert [(s["name"], s["shadowed"]) for s in own["skills"]] == [(AUTHORING[0], True)]


def test_a_single_module_extension_has_no_package_to_ship_skills_in(
    serve: Any,
) -> None:
    # Its directory is the site's, its dependencies beside it.
    directory = serve.home / "extensions" / "lone"
    site = directory / PLACED
    site.mkdir(parents=True)
    (directory / "extension.json").write_text(json.dumps({"site": PLACED}), "utf-8")
    _skill(site / "dependency" / "skills" / "borrowed", "borrowed", "not its own")
    (site / "ext_lone.py").write_text(
        SKILLED.format(skills="'dependency/skills'"), "utf-8"
    )
    info = site / "ext_lone-0.1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: ext_lone\nVersion: 0.1.0\n", "utf-8"
    )
    (info / "entry_points.txt").write_text(
        f"[{ext.GROUP}]\nlone = ext_lone:extension\n", "utf-8"
    )
    with _client(serve()) as c:
        row = _rows(c)["lone"]
        assert row["status"] == "error"
        assert "'ext_lone' is a single module" in row["error"]
        assert "make ext_lone a package" in row["error"]
        assert _skills_of(c) == [AUTHORING]


@pytest.mark.parametrize(
    ("given", "said"),
    [
        ("ctx.data", "is outside the package"),
        ("Path(__file__).parents[2]", "is outside the package"),
        ("'missing'", "skills is not a directory: missing"),
    ],
)
def test_skills_outside_the_package_fail_to_load(
    serve: Any, given: str, said: str
) -> None:
    code = "from pathlib import Path\n" + SKILLED.format(skills=given)
    directory = _place(serve.home, "outside", code)
    _skill(directory / "data" / "leak", "leak", "SECRET")
    _place(serve.home, "hello", PAGE.replace("{tool}", "greet"))
    with _client(serve()) as c:
        rows = _rows(c)
        assert rows["outside"]["status"] == "error"
        assert said in rows["outside"]["error"]
        assert rows["hello"]["status"] == "running"
        assert _skills_of(c) == [AUTHORING]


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
    # A path may have spaces; a name or a URL can't.
    spaced = tmp_path / "my extensions" / "notes"
    spaced.mkdir(parents=True)
    assert ext.resolve_source(f" {spaced} ") == str(spaced.resolve())
    for bad in (
        "",
        "-r requirements.txt",
        "--index-url=x",
        "a b",
        "https://example.com/a b.zip",
        "./nowhere",
        "./no where",
        "x.zip",
    ):
        with pytest.raises(UserError):
            ext.resolve_source(bad)


def test_the_install_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target, pins = tmp_path / "site", tmp_path / "c.txt"
    tail = ["--target", str(target), "--constraint", str(pins), "--", "pkg"]
    for name in ("UV_DEFAULT_INDEX", "UV_INDEX", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL"):
        monkeypatch.delenv(name, raising=False)
    for name in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL"):
        monkeypatch.delenv(name, raising=False)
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
    # A mirror set up for pip reaches uv, unless uv has an index of its own.
    monkeypatch.setenv("PIP_INDEX_URL", "https://mirror/simple")
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "https://a/simple https://b/simple")
    head = ["/bin/uv", "pip", "install", "--python", sys.executable]
    assert ext.install_command(target, pins, "pkg") == [
        *head,
        *["--default-index", "https://mirror/simple"],
        *["--index", "https://a/simple", "--index", "https://b/simple"],
        *tail,
    ]
    monkeypatch.setenv("UV_DEFAULT_INDEX", "https://uv/simple")
    assert ext.install_command(target, pins, "pkg") == [*head, *tail]
    monkeypatch.setattr(ext.shutil, "which", lambda name: None)
    with pytest.raises(UserError, match="neither pip nor uv") as err:
        ext.install_command(target, pins, "pkg")
    assert "ensurepip" in (err.value.hint or "")


def test_constraints_pin_the_environment_not_other_extensions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "extensions"
    site = _place(tmp_path, "hello", "") / PLACED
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


def test_a_bare_directory_name_with_spaces_is_a_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "my notes").mkdir()
    monkeypatch.chdir(tmp_path)
    assert ext.resolve_source("my notes") == str((tmp_path / "my notes").resolve())
    with pytest.raises(UserError, match="not an extension source"):
        ext.resolve_source("my other notes")  # no such directory: a bad name


@pytest.mark.parametrize("spaced", [False, True])
async def test_the_installer_runs_from_the_launch_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spaced: bool
) -> None:
    """Where a uv.toml or a project's index is found from. Only a home with
    spaces moves it beside the constraints, which uv would split."""
    seen: list[tuple[list[str], Path | None]] = []

    async def fake_run(command: list[str], *, cwd: Path | None = None) -> None:
        seen.append((command, cwd))
        site = Path(command[command.index("--target") + 1])
        if cwd is not None:
            site = cwd / site
        _package(site, "hello", BARE, "1.0")

    monkeypatch.setattr(ext, "_run", fake_run)
    home = tmp_path / ("a home" if spaced else "home")
    assert await ext.Extensions(home, base_url="http://x").install("hello") == "hello"
    [(command, cwd)] = seen
    pins = command[command.index("--constraint") + 1]
    if spaced:
        assert pins == "constraints.txt"
        assert cwd is not None and cwd.parent == home / "extensions"
    else:
        assert cwd is None and Path(pins).is_absolute()
        assert Path(pins).name == "constraints.txt"


async def test_a_local_path_with_spaces_installs(tmp_path: Path) -> None:
    _installer()
    spaced = tmp_path / "my downloads"
    spaced.mkdir()
    wheel = _wheel(spaced)
    home = tmp_path / "a home"
    assert await ext.Extensions(home, base_url="http://x").install(str(wheel)) == (
        "reading-list"
    )
    [row] = ext.Extensions(home, base_url="http://x").load().list()
    assert (row.id, row.status, row.source) == (
        "reading-list",
        "running",
        str(wheel.resolve()),
    )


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
        assert _change(c, **res.json()) == {
            "id": 1,
            "action": "install",
            "target": str(wheel.resolve()),
            "state": "done",
            "code": None,
            "message": "",
        }
        assert _rows(c)["reading-list"] == {
            "id": "reading-list",
            "version": "0.1.0",
            "description": "",  # its METADATA has no Summary
            "source": str(wheel.resolve()),
            "status": "pending",
            "enabled": True,
            "restart": True,
            "error": None,
            "needs_setup": False,
            "from_source": False,
        }
        # On disk only: this process serves nothing of it yet.
        assert c.get("/ext/reading-list/links").status_code == 404
        again = _change(c, source=str(wheel))
        assert (again["id"], again["state"], again["code"]) == (
            2,
            "failed",
            "installed",
        )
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

        assert _change(c, "/reading-list/update")["state"] == "done"
        assert _rows(c)["reading-list"]["status"] == "pending"
        # The new site directory waits beside the one this process imports
        # from.
        sites = list(home.glob("site-*"))
        assert len(sites) == 2
        assert all((site / "lovia_reading_list").is_dir() for site in sites)
        assert c.get("/ext/reading-list/links").json() == [link]

    # A start is a new process: nothing of the old site directory is on its
    # path or imported.
    sys.path[:] = [p for p in sys.path if not Path(p).is_relative_to(home)]
    for module in [m for m in sys.modules if m.startswith("lovia_reading_list")]:
        del sys.modules[module]
    with _client(serve()) as c:
        # The next start loaded the new one and deleted the old; data/ stayed.
        assert _rows(c)["reading-list"]["status"] == "running"
        assert [site.name for site in home.glob("site*")] == [
            json.loads((home / "extension.json").read_text("utf-8"))["site"]
        ]
        assert c.get("/ext/reading-list/links").json() == [link]
        removed = c.delete("/ext/reading-list/links", params={"url": link["url"]})
        assert removed.json() == []

        row = c.delete("/api/extensions/reading-list").json()
        assert (row["status"], row["restart"]) == ("removed", True)
        # Marked, not deleted: this process still runs its code, and the
        # mark can be taken off.
        assert (next(home.glob("site-*")) / "lovia_reading_list").is_dir()
        assert _rows(c)["reading-list"] == row
        row = c.post("/api/extensions/reading-list/restore").json()
        assert (row["status"], row["restart"]) == ("running", False)
        assert c.post("/api/extensions/reading-list/restore").status_code == 404
        assert c.delete("/api/extensions/reading-list").status_code == 200
        again = _change(c, source=str(wheel))
        assert again["state"] == "failed" and "restart" in again["message"]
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
        job = _change(c, source=str(archive))
        if job["state"] == "failed" and "setuptools" in job["message"]:
            pytest.skip("no build backend without the network")
        assert job["state"] == "done", job
    with _client(serve()) as c:
        assert _rows(c)["reading-list"]["status"] == "running"


def test_what_is_not_an_extension_is_not_kept(
    serve: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []

    async def fake_run(command: list[str], **_: Any) -> None:
        commands.append(command)
        site = Path(command[command.index("--target") + 1])
        (site / "plain-1.0.dist-info").mkdir(parents=True)
        (site / "plain-1.0.dist-info" / "METADATA").write_text(
            "Name: plain\nVersion: 1.0\n"
        )

    monkeypatch.setattr(ext, "_run", fake_run)
    with _client(serve()) as c:
        job = _change(c, source="plain")
        assert (job["state"], job["code"]) == ("failed", "not_extension")
        assert "lovia.web.extensions" in job["message"]
        assert commands[0][-2:] == ["--", "plain"]
        assert list((serve.home / "extensions").iterdir()) == []
        job = _change(c, source="--upgrade pip")
        assert job["state"] == "failed" and len(commands) == 1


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
        job = _change(c, source="pkg")
        assert (job["state"], job["code"]) == ("failed", "failed")
        message = job["message"]
        assert message.endswith("line 19") and "line 12" in message
        assert "line 11" not in message
    assert list((serve.home / "extensions").iterdir()) == []


@pytest.mark.parametrize(
    ("said", "code"),
    [
        # uv, which wraps its lines
        ("Because lovia-x was not found in the package\n      │ registry", "not_found"),
        ("HTTP status client error (404 Not Found) for url (…)", "not_found"),
        ("Caused by: error sending request for url (…)", "network"),
        # pip: retries over a dead network end in "no matching distribution"
        ("connection broken by 'X'\nERROR: No matching distribution", "network"),
        ("ERROR: No matching distribution found for lovia-x", "not_found"),
        # git, http and ssh
        ("fatal: could not read Username for 'http://h': disabled", "auth"),
        ("unable to access 'u': The requested URL returned error: 403", "auth"),
        ("unable to access 'u': Failed to connect to h port 443", "network"),
        ("git@h: Permission denied (publickey).", "auth"),
        ("SyntaxError: invalid syntax", "failed"),
    ],
)
def test_why_an_install_failed(said: str, code: str) -> None:
    assert ext._why(said) == code


# A git that never hears back, in an installer that waits for it.
STUCK = """
import pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
child.wait()
"""


def _running(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True
        )
        return str(pid) in out.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _until(what: Callable[[], Any]) -> None:
    deadline = time.monotonic() + 20
    while not what():
        assert time.monotonic() < deadline
        time.sleep(0.02)


@pytest.mark.parametrize("by", ["cancel", "stop"])
def test_a_stuck_install_ends_with_all_it_started(
    serve: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    pidfile = tmp_path / "pid"
    monkeypatch.setattr(
        ext,
        "install_command",
        lambda *a: [sys.executable, "-c", STUCK, str(pidfile)],
    )
    with _client(serve()) as c:
        assert c.post("/api/extensions", json={"source": "pkg"}).status_code == 202
        _until(lambda: pidfile.exists() and pidfile.read_text())
        for path in ("", "/restart"):
            res = c.post(f"/api/extensions{path}", json={"source": "other"})
            assert res.status_code == 409
            assert res.json()["detail"]["code"] == "extension_busy"
        if by == "cancel":
            job = c.get("/api/extensions").json()["job"]
            cancel = "/api/extensions/cancel?job="
            # One that has ended, as a page behind the times may ask: not this.
            assert c.post(f"{cancel}{job['id'] - 1}").status_code == 204
            assert c.get("/api/extensions").json()["job"]["state"] == "running"
            assert c.post(f"{cancel}{job['id']}").status_code == 204
            assert c.get("/api/extensions").json()["job"]["state"] == "cancelled"
            assert c.post("/api/extensions/restart").status_code == 202
            assert c.post(f"{cancel}{job['id']}").status_code == 204  # nothing to
    # Cancelled, or the server stopped: the installer's child is gone too.
    _until(lambda: not _running(int(pidfile.read_text())))
    assert list((serve.home / "extensions").iterdir()) == []


def test_turned_off_it_stays_installed_and_is_not_loaded(serve: Any) -> None:
    _place(serve.home, "hello", PAGE.replace("{tool}", "greet"))

    def state(row: dict[str, Any]) -> tuple[str, bool, bool]:
        return row["status"], row["enabled"], row["restart"]

    with _client(serve()) as c:
        off = c.post("/api/extensions/hello/disable").json()
        assert state(off) == ("pending", False, True)
        # Back on before any restart: nothing has changed.
        on = c.post("/api/extensions/hello/enable").json()
        assert state(on) == ("running", True, False)
        c.post("/api/extensions/hello/disable")
        assert c.get("/ext/hello/hello").status_code == 200  # until the restart
    with _client(serve()) as c:
        row = _rows(c)["hello"]
        assert state(row) == ("disabled", False, False)
        assert c.get("/ext/hello/hello").status_code == 404
        assert "/ext/hello/" not in c.get("/").text
        # Removed without ever having been loaded: nothing to restart for.
        assert state(c.delete("/api/extensions/hello").json()) == (
            "removed",
            False,
            False,
        )
        assert state(c.post("/api/extensions/hello/restore").json()) == state(row)
        on = c.post("/api/extensions/hello/enable").json()
        assert state(on) == ("pending", True, True)
        assert c.post("/api/extensions/nope/disable").status_code == 404
    with _client(serve()) as c:
        assert state(_rows(c)["hello"]) == ("running", True, False)
        assert c.get("/ext/hello/hello").json() == {"data": "data"}


BARE = """
from lovia.web.extensions import Extension


def extension(ctx):
    return Extension()
"""


@pytest.fixture
def release(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The installer, stood in for: it installs the extension ``hello`` at
    ``release["version"]``."""
    release = {"version": "1.0"}

    async def fake_run(command: list[str], **_: Any) -> None:
        site = Path(command[command.index("--target") + 1])
        _package(site, "hello", BARE, release["version"])

    monkeypatch.setattr(ext, "_run", fake_run)
    return release


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> set[Path]:
    """Files no delete gets rid of, as on Windows while a process has them
    open: ``shutil.rmtree`` deletes what it can around them."""
    held: set[Path] = set()
    real = shutil.rmtree

    def rmtree(path: Any, ignore_errors: bool = False, **kwargs: Any) -> None:
        if not any(Path(path) in file.parents for file in held):
            return real(path, ignore_errors=ignore_errors, **kwargs)
        for entry in sorted(Path(path).rglob("*"), reverse=True):  # children first
            if entry in held or any(entry in file.parents for file in held):
                continue
            entry.rmdir() if entry.is_dir() else entry.unlink()
        if not ignore_errors:
            raise PermissionError(13, "in use", str(path))

    monkeypatch.setattr(shutil, "rmtree", rmtree)
    return held


def _started(home: Path) -> ext.Extensions:
    return ext.Extensions(home, base_url="http://127.0.0.1:9").load()


def _row(extensions: ext.Extensions) -> tuple[str, str]:
    (row,) = extensions.list()
    return row.status, row.version


def _on_disk(directory: Path) -> tuple[str, list[str]]:
    """The site directory ``extension.json`` names, and those there are."""
    meta = json.loads((directory / "extension.json").read_text("utf-8"))
    return meta["site"], sorted(d.name for d in directory.glob("site*"))


async def test_an_update_is_a_new_site_directory_and_the_old_one_goes_at_the_start(
    tmp_path: Path, release: dict[str, str]
) -> None:
    home = tmp_path / "extensions" / "hello"
    first = _started(tmp_path)
    assert await first.install("hello") == "hello"
    one, sites = _on_disk(home)
    assert one.startswith("site-") and sites == [one]
    assert _row(first) == ("pending", "1.0")

    second = _started(tmp_path)
    assert _row(second) == ("running", "1.0")
    release["version"] = "2.0"
    await second.update("hello")
    two, sites = _on_disk(home)
    # Beside the one this process loaded, which nothing touched.
    assert two != one and sites == sorted([one, two])
    assert (home / one / "ext_hello-1.0.dist-info" / "METADATA").is_file()
    assert _row(second) == ("pending", "2.0")
    # Updated again before a restart: the row says what the next start loads.
    release["version"] = "3.0"
    await second.update("hello")
    three, sites = _on_disk(home)
    assert len(sites) == 3 and _row(second) == ("pending", "3.0")

    third = _started(tmp_path)
    assert _row(third) == ("running", "3.0")
    assert third.loaded["hello"].error is None
    assert _on_disk(home) == (three, [three])
    assert (home / "data").is_dir()


async def test_a_replaced_site_directory_still_in_use_is_left_for_a_later_start(
    tmp_path: Path, release: dict[str, str], held: set[Path]
) -> None:
    home = tmp_path / "extensions" / "hello"
    first = _started(tmp_path)
    await first.install("hello")
    one, _ = _on_disk(home)
    release["version"] = "2.0"
    await _started(tmp_path).update("hello")
    two, _ = _on_disk(home)

    native = home / one / "ext_hello" / "__init__.py"
    held.add(native)
    started = _started(tmp_path)
    assert _row(started) == ("running", "2.0")
    # Deleted in part: nothing reads it again.
    assert native.is_file() and not (home / one / "ext_hello-1.0.dist-info").exists()
    assert _on_disk(home) == (two, sorted([one, two]))

    held.clear()
    assert _row(_started(tmp_path)) == ("running", "2.0")
    assert _on_disk(home) == (two, [two])


def _before_named_sites(home: Path) -> Path:
    """``hello`` 0.9 as lovia before 0.9.465 installed it: a bare ``site/``,
    an ``extension.json`` naming none, its data beside them."""
    directory = home / "extensions" / "hello"
    _package(directory / "site", "hello", BARE, "0.9")
    (directory / "extension.json").write_text(
        json.dumps({"source": "hello", "installed_at": 1.0}), "utf-8"
    )
    (directory / "data").mkdir()
    (directory / "data" / "kept.json").write_text("{}", "utf-8")
    return directory


async def test_an_extension_installed_before_site_directories_had_names_loads(
    tmp_path: Path, release: dict[str, str]
) -> None:
    home = _before_named_sites(tmp_path)
    started = _started(tmp_path)
    assert _row(started) == ("running", "0.9")
    # Its site/ is named once, in place: nothing else moves or goes.
    meta = json.loads((home / "extension.json").read_text("utf-8"))
    assert meta == {"source": "hello", "installed_at": 1.0, "site": "site"}
    assert sorted(d.name for d in home.iterdir()) == ["data", "extension.json", "site"]
    assert _row(_started(tmp_path)) == ("running", "0.9")

    # Updated, it is a site directory of its own; its data stays.
    await started.update("hello")
    assert _row(started) == ("pending", "1.0")
    assert _row(_started(tmp_path)) == ("running", "1.0")
    named, sites = _on_disk(home)
    assert named.startswith("site-") and sites == [named]
    assert (home / "data" / "kept.json").is_file()


def test_a_bare_site_loads_when_its_extension_json_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _before_named_sites(tmp_path)

    def refused(*_: object, **__: object) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(os, "replace", refused)
    assert _row(_started(tmp_path)) == ("running", "0.9")
    assert "site" not in json.loads((home / "extension.json").read_text("utf-8"))
    assert not (home / "extension.json.tmp").exists()


@pytest.mark.parametrize(
    ("meta", "hint"),
    [
        ({"source": "hello"}, "update it in Settings"),
        (
            {},
            "remove it and install it again",
        ),  # placed by hand: nowhere to update from
    ],
)
def test_an_extension_with_no_site_directory_says_how_to_get_it_back(
    tmp_path: Path, meta: dict[str, str], hint: str
) -> None:
    home = tmp_path / "extensions" / "hello"
    (home / "data").mkdir(parents=True)
    (home / "extension.json").write_text(json.dumps(meta), "utf-8")
    item = _started(tmp_path).loaded["hello"]
    assert item.extension is None and "holds no site directory" in str(item.error)
    assert hint in str(item.error)
    assert (home / "data").is_dir()


async def test_a_removed_extension_still_in_use_stays_removed_until_it_can_go(
    tmp_path: Path, release: dict[str, str], held: set[Path]
) -> None:
    home = tmp_path / "extensions" / "hello"
    await _started(tmp_path).install("hello")
    running = _started(tmp_path)
    running.remove("hello")
    assert _row(running) == ("removed", "1.0")
    site, _ = _on_disk(home)

    native = home / site / "ext_hello" / "__init__.py"
    held.add(native)
    for _ in range(2):
        started = _started(tmp_path)
        assert started.list() == [] and started.loaded == {}
        assert sorted(entry.name for entry in home.iterdir()) == [".removed", site]
        assert native.is_file()

    held.clear()
    assert _started(tmp_path).list() == []
    assert not home.exists()


async def test_one_removed_before_it_was_ever_loaded_can_come_back(
    tmp_path: Path, release: dict[str, str]
) -> None:
    home = tmp_path / "extensions" / "hello"
    extensions = _started(tmp_path)
    await extensions.install("hello")
    row = extensions.remove("hello")
    assert (row.status, row.restart) == ("removed", False)
    # Installed again instead of put back: a fresh one, at once.
    first, _ = _on_disk(home)
    await extensions.install("hello")
    assert _row(extensions) == ("pending", "1.0")
    assert _on_disk(home)[0] != first
    # Left removed: the next start deletes it.
    extensions.remove("hello")
    assert _started(tmp_path).list() == []
    assert not home.exists()


# --------------------------------------------- the lovia it runs on (host) -

HOST = 'extra == "host"'


def _hand_wheel(
    to: Path,
    name: str,
    version: str,
    requires: tuple[str, ...] = (),
    module: str = "lovia_hello",
    code: str = BARE,
) -> None:
    """A wheel of ``name`` built by hand into the directory ``to``: the
    extension ``hello`` (unless ``module`` holds no extension, as a stand-in
    lovia's doesn't)."""
    dist = name.replace("-", "_")
    info = f"{dist}-{version}.dist-info"
    with zipfile.ZipFile(to / f"{dist}-{version}-py3-none-any.whl", "w") as wheel:
        wheel.writestr(f"{module}/__init__.py", code)
        wheel.writestr(
            f"{info}/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            + "".join(f"Requires-Dist: {line}\n" for line in requires),
        )
        wheel.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\n"
            "Tag: py3-none-any\n",
        )
        if code is BARE:
            wheel.writestr(
                f"{info}/entry_points.txt",
                f"[{ext.GROUP}]\nhello = {module}:extension\n",
            )
        wheel.writestr(f"{info}/RECORD", "")


@pytest.fixture(params=["pip", "uv"])
def wheels(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Path:
    """A directory of wheels, the only packages the real installer named by
    the parameter can have: pip where the environment has it (or the one
    ``ensurepip`` bundles), uv as in an environment without pip."""
    found = tmp_path / "wheels"
    found.mkdir()
    real = importlib.util.find_spec
    for name in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "UV_INDEX_URL", "UV_INDEX"):
        monkeypatch.delenv(name, raising=False)
    if request.param == "pip":
        if real("pip") is None:
            ensurepip = real("ensurepip")
            where = Path(ensurepip.origin or "").parent if ensurepip else tmp_path
            bundled = sorted(where.glob("_bundled/pip-*.whl"))
            if not bundled:
                pytest.skip("no pip here")
            paths = [str(bundled[-1]), os.environ.get("PYTHONPATH", "")]
            monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, paths)))
            monkeypatch.setattr(
                importlib.util,
                "find_spec",
                lambda name, *a: object() if name == "pip" else real(name, *a),
            )
        monkeypatch.setenv("PIP_NO_INDEX", "1")
        monkeypatch.setenv("PIP_FIND_LINKS", str(found))
        monkeypatch.setenv("PIP_NO_CACHE_DIR", "1")
    else:
        if shutil.which("uv") is None:
            pytest.skip("no uv here")
        monkeypatch.setattr(
            importlib.util,
            "find_spec",
            lambda name, *a: None if name == "pip" else real(name, *a),
        )
        monkeypatch.setenv("UV_OFFLINE", "1")
        monkeypatch.setenv("UV_FIND_LINKS", str(found))
        monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    head = ext.install_command(Path("t"), Path("c"), "x")[:3]
    assert ("-m" in head) == (request.param == "pip")
    return found


async def test_an_install_for_another_lovia_is_refused_and_not_kept(
    tmp_path: Path, wheels: Path
) -> None:
    _hand_wheel(wheels, "lovia-hello", "1.0", (f"lovia[web]>=99; {HOST}",))
    extensions = _started(tmp_path)
    with pytest.raises(UserError) as refused:
        await extensions.install("lovia-hello")
    assert f"lovia-hello 1.0 needs lovia>=99; this is lovia {__version__}" in str(
        refused.value
    )
    assert "a release of the extension made for" in (refused.value.hint or "")
    assert list((tmp_path / "extensions").iterdir()) == []


async def test_an_install_in_range_is_kept_and_its_host_extra_never_installed(
    tmp_path: Path, wheels: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A prerelease host is in a range it falls in, as pip judges an
    # installed one. A requirement of another marker is no declaration.
    monkeypatch.setattr(ext, "_lovia_version", "1.0.0rc1")
    requires = (
        f"lovia[web]>=0.9.478; {HOST}",
        f'lovia>=99; {HOST} and python_version >= "3"',
        'lovia>=99; extra == "other"',
    )
    _hand_wheel(wheels, "lovia-hello", "1.0", requires)
    assert await _started(tmp_path).install("lovia-hello") == "hello"
    home = tmp_path / "extensions" / "hello"
    site, _ = _on_disk(home)
    installed = {d.name for d in ext.distributions(path=[str(home / site)])}
    assert installed == {"lovia-hello"}
    assert _row(_started(tmp_path)) == ("running", "1.0")


async def test_an_install_that_brings_its_own_lovia_is_refused(
    tmp_path: Path, wheels: Path
) -> None:
    pins = ext._constraints(tmp_path / "extensions").splitlines()
    pin = next(
        (p.split("==")[1] for p in pins if p.lower().startswith("lovia==")), "0.1"
    )
    _hand_wheel(wheels, "lovia", pin, module="lovia_stand_in", code="")
    _hand_wheel(wheels, "lovia-hello", "1.0", ("lovia",))
    with pytest.raises(UserError, match="brings a lovia of its own") as refused:
        await _started(tmp_path).install("lovia-hello")
    assert "host extra" in (refused.value.hint or "")
    assert list((tmp_path / "extensions").iterdir()) == []


async def test_an_update_for_another_lovia_keeps_the_old_site_and_data(
    tmp_path: Path, wheels: Path
) -> None:
    _hand_wheel(wheels, "lovia-hello", "1.0", (f"lovia>=0.1; {HOST}",))
    extensions = _started(tmp_path)
    await extensions.install("lovia-hello")
    home = tmp_path / "extensions" / "hello"
    (home / "data" / "kept.txt").write_text("mine")
    before = (home / "extension.json").read_text("utf-8"), _on_disk(home)

    _hand_wheel(wheels, "lovia-hello", "2.0", (f"lovia>=99; {HOST}",))
    with pytest.raises(UserError, match="lovia-hello 2.0 needs lovia>=99"):
        await extensions.update("hello")
    assert ((home / "extension.json").read_text("utf-8"), _on_disk(home)) == before
    assert (home / "data" / "kept.txt").read_text() == "mine"
    assert sorted(e.name for e in (tmp_path / "extensions").iterdir()) == ["hello"]
    assert _row(_started(tmp_path)) == ("running", "1.0")


def test_a_start_checks_the_lovia_an_installed_one_needs_before_its_code(
    tmp_path: Path,
) -> None:
    home = tmp_path / "extensions" / "hello"
    site = home / "site-1"
    raising = "raise RuntimeError('imported')\n"
    _package(site, "hello", raising, "1.0", (f"lovia[web]>=99; {HOST}",))
    (home / "extension.json").write_text(json.dumps({"site": "site-1"}), "utf-8")
    (row,) = _started(tmp_path).list()
    assert row.status == "error" and row.error is not None
    assert f"needs lovia>=99; this is lovia {__version__}" in row.error
    assert "imported" not in row.error and "ext_hello" not in sys.modules


def test_a_project_checks_the_lovia_it_needs_before_its_code(tmp_path: Path) -> None:
    project = tmp_path / "hello"
    (project / "src" / "lovia_hello").mkdir(parents=True)
    (project / "src" / "lovia_hello" / "__init__.py").write_text("raise RuntimeError")
    (project / "pyproject.toml").write_text(
        '[project]\nname = "lovia-hello"\nversion = "0.1.0"\n'
        '[project.optional-dependencies]\nhost = ["lovia[web]>=99"]\n'
        '[project.entry-points."lovia.web.extensions"]\n'
        'hello = "lovia_hello:extension"\n',
        "utf-8",
    )
    extensions = ext.Extensions(tmp_path / "home", base_url="http://127.0.0.1:9")
    with pytest.raises(UserError, match="lovia-hello 0.1.0 needs lovia>=99"):
        extensions.load_project(project)
    assert "lovia_hello" not in sys.modules and extensions.loaded == {}


@pytest.mark.parametrize(
    ("running", "requires", "ok"),
    [
        ("0.9.491", f"lovia[web]>=0.9.478; {HOST}", True),
        ("0.9.477", f"lovia[web]>=0.9.478; {HOST}", False),
        ("0.9.478rc1", f"lovia>=0.9.478; {HOST}", False),  # before the release
        ("1.0.0rc1", f"lovia>=0.9.478; {HOST}", True),
        ("1.0.0", f"lovia>=0.9.478,<1; {HOST}", False),  # an upper bound the author set
        ("0.9.491", f"LOVIA[web] >= 0.9.478 ; {HOST}", True),  # as normalized
        ("0.9.491", "lovia>=0.9.478; extra == 'host'", True),  # as hatchling quotes
        ("0.9.491", f"lovia[WEB]>=0.9.478; {HOST}", True),  # extras as normalized
    ],
)
def test_a_declared_range_holds_the_running_lovia(
    monkeypatch: pytest.MonkeyPatch, running: str, requires: str, ok: bool
) -> None:
    monkeypatch.setattr(ext, "_lovia_version", running)
    if ok:
        ext._check_host("x 1", [requires], built=True, present=True)
    else:
        with pytest.raises(UserError, match=f"this is lovia {running}"):
            ext._check_host("x 1", [requires], built=True, present=True)


@pytest.mark.parametrize(
    "requires",
    [
        [],  # the extra, empty
        [f'lovia>=0.1; {HOST} and python_version >= "3"'],  # nothing in its shape
        [f"lovia>=0.1; {HOST}", f"lovia<99; {HOST}"],  # two
        [f"lovia>=0.1; {HOST}", f"requests; {HOST}"],  # something else besides
        [f"requests>=1; {HOST}"],
        [f"lovia; {HOST}"],  # no range
        [f"lovia @ https://example.com/lovia.whl ; {HOST}"],
        [f"lovia[mcp]>=0.1; {HOST}"],
    ],
)
def test_a_host_extra_is_one_lovia_range(requires: list[str]) -> None:
    with pytest.raises(UserError, match="not one lovia version range") as refused:
        ext._check_host("x 1", requires, built=True, present=True)
    assert 'host = ["lovia[web]>=X.Y.Z"]' in (refused.value.hint or "")


def test_only_the_host_extra_declares_the_lovia() -> None:
    # No host extra, so not checked: any other marker, or none in a wheel.
    for requires in (
        [],
        ["lovia>=99"],
        [f'lovia>=99; {HOST} and python_version >= "3"'],
        ['lovia>=99; "host" == extra'],
        ["not a requirement ("],  # the installer took it: not judged here
    ):
        ext._check_host("x 1", requires, built=True, present=False)
    # A pyproject's host extra is its entries, unmarked; present, even empty,
    # it holds one range.
    ext._check_host("x 1", [], built=False, present=False)
    for empty in ([], ['lovia>=0.1; python_version >= "3"']):
        with pytest.raises(UserError, match="not one lovia version range"):
            ext._check_host("x 1", empty, built=False, present=True)
    with pytest.raises(UserError, match="needs lovia>=99"):
        ext._check_host("x 1", ["lovia>=99"], built=False, present=True)
    with pytest.raises(UserError, match="not a requirement"):
        ext._check_host("x 1", ["lovia >>> 1"], built=False, present=True)


def test_an_empty_host_extra_is_refused_in_a_project_and_an_installed_one(
    tmp_path: Path,
) -> None:
    project = tmp_path / "hello"
    (project / "lovia_hello").mkdir(parents=True)
    (project / "lovia_hello" / "__init__.py").write_text(BARE)
    (project / "pyproject.toml").write_text(
        '[project]\nname = "lovia-hello"\nversion = "0.1.0"\n'
        "[project.optional-dependencies]\nhost = []\n"
        '[project.entry-points."lovia.web.extensions"]\n'
        'hello = "lovia_hello:extension"\n',
        "utf-8",
    )
    with pytest.raises(UserError, match="host extra is not one lovia version range"):
        ext._read_project(project)

    # A wheel that provides the extra and declares nothing in it.
    home = tmp_path / "extensions" / "hello"
    _package(home / "site-1", "hello", BARE, "1.0", provides=("host",))
    (home / "extension.json").write_text(json.dumps({"site": "site-1"}), "utf-8")
    (row,) = _started(tmp_path).list()
    assert row.status == "error" and "it is empty" in (row.error or "")


async def test_a_scaffolded_project_installs_with_its_host_extra_and_loads(
    tmp_path: Path,
) -> None:
    """``init-extension``'s project, built by its own backend: the host extra
    its wheel declares is read, and no lovia comes with it. Building fetches
    setuptools: skipped where that cannot be had."""
    from lovia.web.scaffold import init_extension

    _installer()
    project = tmp_path / "notes"
    init_extension(project)
    try:
        assert await _started(tmp_path).install(str(project)) == "notes"
    except UserError as exc:
        if "setuptools" in str(exc):
            pytest.skip("no build backend without the network")
        raise
    home = tmp_path / "extensions" / "notes"
    site, _ = _on_disk(home)
    (dist,) = ext.distributions(path=[str(home / site)])
    assert dist.requires == [f'lovia[web]>={__version__}; extra == "host"']
    started = _started(tmp_path)
    assert _row(started) == ("running", "0.1.0")
    assert started.loaded["notes"].extension is not None


# Read before the suite points ``~`` elsewhere: uv's cache is under the real one.
_HOME = os.path.expanduser("~")


def _uv_wheel(project: Path, to: Path) -> Path:
    """``project``'s wheel, by ``uv build``; skips without uv, or where it
    can reach neither its cache nor the index for the build backend."""
    import subprocess

    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    try:
        done = subprocess.run(
            [uv, "build", "--wheel", "--quiet", "-o", str(to), str(project)],
            capture_output=True,
            text=True,
            timeout=300,
            env={**os.environ, "HOME": _HOME},
        )
    except subprocess.TimeoutExpired:
        pytest.skip("uv build timed out")
    if done.returncode != 0:
        pytest.skip(f"uv could not build the wheel: {done.stderr[-500:]}")
    (wheel,) = to.glob("*.whl")
    return wheel


def test_a_scaffolded_extension_goes_from_wheel_to_a_restart_with_its_data(
    serve: Any, tmp_path: Path
) -> None:
    """The author's path end to end (design §14): ``init-extension``, a
    wheel, installed as Settings installs it, then each start loads it — its
    page served, its tool on the assistant, its data kept across a restart."""
    from lovia.web.scaffold import init_extension

    _installer()
    project = tmp_path / "jotter"
    init_extension(project)
    wheel = _uv_wheel(project, tmp_path / "dist")
    with _client(serve()) as c:
        assert _change(c, source=str(wheel))["state"] == "done"
        assert _rows(c)["jotter"]["status"] == "pending"

    serve.script.extend([call("jotter_add_note", {"text": "buy milk"}), text("Noted.")])
    for start in ("first", "restart"):
        # A start is a new process: nothing of the last one's import stays.
        for module in [m for m in sys.modules if m.startswith("lovia_jotter")]:
            del sys.modules[module]
        app = serve()
        with _client(app) as c:
            assert _rows(c)["jotter"]["status"] == "running"
            page = c.get("/").text
            for name in ("view.js", "view.css"):
                assert f"/ext/jotter/static/{name}" in page
                assert c.get(f"/ext/jotter/static/{name}").status_code == 200
            assert "registerView" in c.get("/ext/jotter/static/view.js").text
            for agent in _served(app):  # the assistant and its background child
                assert "jotter_add_note" in {t.name for t in agent.tools}
            if start == "first":
                res = c.post("/api/chat", json={"message": "Note: buy milk"})
                assert res.json()["output"] == "Noted.", res.text
            assert c.get("/ext/jotter/notes").json() == ["buy milk"]
    data = serve.home / "extensions" / "jotter" / "data"
    assert (data / "notes.db").is_file()


# ------------------------------------------------------------- restart -


def test_restart_is_accepted_and_stops_the_server(serve: Any) -> None:
    app = serve()
    restart = app.state.listen["restart"]
    assert restart.server is None and not restart.asked  # _listen attaches it
    assert _client(app).get("/api/info").json()["features"]["restart"] is True
    assert _client(app).post("/api/extensions/restart").status_code == 202
    assert restart.asked

    # Not offered where no extension is loaded, nor by an Extensions that
    # was given no way to restart (one built in code).
    assert (
        _client(serve("--no-extensions")).post("/api/extensions/restart").status_code
        == 404
    )
    bare = ext.Extensions(serve.home, base_url="http://127.0.0.1:9")._router()
    assert "/api/extensions/restart" not in [r.path for r in bare.routes]  # type: ignore[attr-defined]


def test_an_app_built_in_code_loads_them_as_lovia_web_does(
    serve: Any, tmp_path: Path
) -> None:
    # The recipe in docs/en/web-writing-extensions.md#in-an-app-of-your-own.
    from lovia.web import default_app

    _place(serve.home, "hello", PAGE.replace("{tool}", "greet"))
    extensions = ext.Extensions(serve.home, base_url="http://127.0.0.1:9").load()
    app = default_app(
        **extensions.app_options(), home=serve.home, workspace=tmp_path, readonly=True
    )
    extensions.mount(app)
    with _client(app) as c:
        assert _rows(c)["hello"]["status"] == "running"
        assert c.get("/ext/hello/hello").json() == {"data": "data"}
        # No way to start it again: the page offers no Restart now.
        assert c.get("/api/info").json()["features"]["restart"] is False
        assert c.post("/api/extensions/restart").status_code != 202
        # mount() took the deployment's lock: readonly installs none.
        res = c.post("/api/extensions", json={"source": str(tmp_path)})
        assert (res.status_code, res.json()["detail"]["code"]) == (
            403,
            "workspace_locked",
        )


class _Exec(Exception):
    """``os.execve``, had it been real: nothing after it runs."""


@pytest.fixture
def restarting(
    serve: Any, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., dict[str, Any]]:
    """``lovia web ARGS`` whose server is asked to restart as soon as it
    listens (or ``during`` raises there); what happened, by name."""

    def run(*argv: str, during: BaseException | None = None) -> dict[str, Any]:
        seen: dict[str, Any] = {}

        def listen(app: Any, **kw: Any) -> None:
            seen["token"] = app.state.lovia_serving.token
            seen["banner"] = kw["banner"]
            kw["restart"]()
            if during is not None:
                raise during

        def execve(path: str, args: list[str], env: dict[str, str]) -> None:
            seen["exec"] = (path, args, env)
            raise _Exec

        monkeypatch.setattr(cli, "_listen", listen)
        monkeypatch.setattr(cli.os, "execve", execve)
        try:
            seen["code"] = cli.main(["--home", str(serve.home), *argv])
        except _Exec:
            pass
        return seen

    return run


def test_a_restart_runs_the_same_command_line_in_the_launch_environment(
    restarting: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LOVIA_WEB_TOKEN", raising=False)
    monkeypatch.setenv("LOVIA_PROVIDER_TIMEOUT", "7")
    monkeypatch.setattr(cli, "_WINDOWS", False)
    seen = restarting("--host", "0.0.0.0", "--provider-timeout", "5")
    path, args, env = seen["exec"]
    assert path == sys.executable
    assert args == [sys.executable, *sys.orig_argv[1:]]
    # As launched, not as main() left it.
    assert cli.os.environ["LOVIA_PROVIDER_TIMEOUT"] == "5.0"
    assert env["LOVIA_PROVIDER_TIMEOUT"] == "7"
    # The generated token goes along: the pages hold it.
    assert seen["token"] and json.loads(env["LOVIA_WEB_RESTART"]) == {
        "token": seen["token"]
    }

    # ... and the restarted process takes it, out of what commands inherit.
    monkeypatch.setenv("LOVIA_WEB_RESTART", json.dumps({"token": "kept"}))
    again = restarting("--host", "0.0.0.0")
    assert again["token"] == "kept"
    assert "token generated for this run" in again["banner"]
    assert "LOVIA_WEB_RESTART" not in cli.os.environ
    assert json.loads(again["exec"][2]["LOVIA_WEB_RESTART"]) == {"token": "kept"}


def test_a_stop_or_a_failure_while_restarting_restarts_nothing(
    restarting: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_WINDOWS", False)
    stopped = restarting(during=KeyboardInterrupt())
    assert stopped["code"] == 130 and "exec" not in stopped
    failed = restarting(during=cli.CliError("port 1 is in use"))
    assert failed["code"] == 2 and "exec" not in failed


def test_on_windows_the_first_process_waits_on_each_restarted_one(
    restarting: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_WINDOWS", True)
    ignored: list[Any] = []
    monkeypatch.setattr(cli.signal, "signal", lambda sig, how: ignored.append(how))
    codes = [cli._AGAIN, cli._AGAIN, 0]
    calls: list[tuple[list[str], dict[str, str]]] = []

    def call(argv: list[str], env: dict[str, str]) -> int:
        calls.append((argv, env))
        return codes[len(calls) - 1]

    monkeypatch.setattr(cli.subprocess, "call", call)
    seen = restarting()
    assert seen["code"] == 0 and "exec" not in seen
    assert [argv for argv, _ in calls] == [[sys.executable, *sys.orig_argv[1:]]] * 3
    assert json.loads(calls[0][1]["LOVIA_WEB_RESTART"]) == {
        "token": None,
        "child": True,
    }
    # Ctrl+C is the child's to handle: the wait must outlive it.
    assert ignored and set(ignored) == {cli.signal.SIG_IGN}

    # The child asked to restart leaves that to the process waiting on it.
    monkeypatch.setenv("LOVIA_WEB_RESTART", json.dumps({"child": True}))
    child = restarting()
    assert child["code"] == cli._AGAIN and len(calls) == 3


def test_leftovers_are_cleared_at_the_next_start(serve: Any) -> None:
    root = serve.home / "extensions"
    (root / ".staging-abc" / "site").mkdir(parents=True)
    gone = _place(serve.home, "gone", PAGE.replace("{tool}", "greet"))
    (gone / ".removed").touch()
    with _client(serve()) as c:
        assert _rows(c) == {}
    assert list(root.iterdir()) == []


# ---------------------------------------------------------------- baseline -


def test_the_assistant_can_neither_read_nor_write_installed_extensions() -> None:
    # The baseline, for any workspace: the code and the data beside it.
    # Custom homes and the web's own readers: tests/web/test_extension_trees.py.
    home = Path("~").expanduser().as_posix()
    policies = (
        WorkspacePolicy.readonly(),
        WorkspacePolicy.coding(),
        WorkspacePolicy.trusted(),
    )
    for policy in policies:
        for tree in ("extensions", "dev-extensions"):
            for name in ("site/mod.py", "data/account.json"):
                target = f"{home}/.lovia/{tree}/x/{name}"
                for op in ("read", "write"):
                    verdict = policy.decide_path(rel=None, abs_posix=target, op=op)
                    assert verdict.action == "deny", (policy, target, op)
                    assert "extensions" in verdict.reason


# ---------------------------------------------------------------- updates -


async def test_updates_name_the_newer_release_of_what_came_from_pypi(
    tmp_path: Path, release: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lovia.web import update

    answers: list[str | None] = [None, "1.1", "9.9"]
    asked: list[str] = []

    async def latest(package: str) -> str | None:
        asked.append(package)
        return answers.pop(0)

    monkeypatch.setattr(update, "fetch_latest", latest)
    monkeypatch.delenv(update.OPT_OUT_ENV, raising=False)
    extensions = _started(tmp_path)
    assert await extensions.updates() == {}  # nothing installed: PyPI not asked
    await extensions.install("hello")  # by name: from PyPI
    # No answer: nothing said, and asked again next time.
    assert await extensions.updates() == {}
    assert await extensions.updates() == {"hello": "1.1"}
    assert await extensions.updates() == {"hello": "1.1"}  # kept: not asked
    assert asked == ["hello", "hello"]
    # Updated to it: nothing newer, until PyPI is asked again.
    release["version"] = "1.1"
    await extensions.update("hello")
    assert await extensions.updates() == {}
    monkeypatch.setenv(update.OPT_OUT_ENV, "0")
    monkeypatch.setattr(update, "CHECK_EVERY", 0.0)
    assert await extensions.updates() == {} and len(asked) == 2  # opted out
    monkeypatch.delenv(update.OPT_OUT_ENV)
    assert await extensions.updates() == {"hello": "9.9"}
    # One from a URL or a file has no release to ask about.
    meta = tmp_path / "extensions" / "hello" / "extension.json"
    meta.write_text(
        json.dumps({**json.loads(meta.read_text("utf-8")), "source": "/tmp/x.whl"}),
        "utf-8",
    )
    assert await extensions.updates() == {} and len(asked) == 3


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
                    "name": {"zh": "待办"},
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
            "name": {"zh": "待办"},
            "description": {"en": "To-dos", "zh": "待办"},
            "homepage": {},
        }
        assert c.get("/api/extensions/official").json() == [todos]
        assert c.get("/api/extensions/official").json() == [todos]  # not asked
        assert len(answers) == 1
        monkeypatch.setattr(ext, "CATALOG_EVERY", 0.0)  # a day on
        # A day on, a failed ask keeps the last list.
        assert c.get("/api/extensions/official").json() == [todos]
        assert answers == []


def test_a_catalog_source_is_an_https_url_or_a_pypi_name() -> None:
    sources = [
        "lovia-todos",
        "Lovia_Snake.x",
        "https://github.com/cymoo/lovia-extensions/tree/main/todos",
        "-r",
        "../todos",
        "lovia-todos ",
        "lovia-todos==0.1",
        "file:///etc",
    ]
    offered = ext._catalog(
        {"extensions": [{"id": f"x{i}", "source": s} for i, s in enumerate(sources)]}
    )
    assert [o.source for o in offered] == sources[:3]


def test_a_catalog_homepage_is_an_https_address_or_left_out() -> None:
    given: list[Any] = [
        {"en": "https://h/a", "zh": "javascript:alert(1)", "fr": "http://h/a"},
        {"en": None},
        "https://h/a",
        None,
    ]
    offered = ext._catalog(
        {
            "extensions": [
                {"id": f"x{i}", "source": "lovia-x", "homepage": h}
                for i, h in enumerate(given)
            ]
        }
    )
    # The entry itself stays, whatever its link.
    assert [o.homepage for o in offered] == [{"en": "https://h/a"}, {}, {}, {}]


def test_a_catalog_of_another_shape_offers_nothing() -> None:
    assert ext._catalog([]) == []
    assert ext._catalog({"extensions": "todos"}) == []
    assert ext._catalog({}) == []
