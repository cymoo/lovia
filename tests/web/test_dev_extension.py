"""``lovia web --dev-extension DIR``: an extension served from its project's
source, beside the home's config and models but apart from its chats and
its installed extensions."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

from fastapi.testclient import TestClient  # noqa: E402

from lovia.web import __main__ as cli  # noqa: E402
from lovia.web.config import models as models_module  # noqa: E402
from lovia.web.store import ChatStore, RunRow  # noqa: E402

from ..scripted_provider import ScriptedProvider  # noqa: E402

PROJECTS = Path(__file__).parent / "extension_projects"
NOTES = PROJECTS / "notes"  # src/ layout
FLAT = PROJECTS / "flat"


pytestmark = pytest.mark.usefixtures("own_imports")


def _free_port() -> int:
    # ctx.api's address: no other server's, whatever runs on this machine.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def serve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> Callable[..., Any]:
    """``lovia web --home <tmp>/home --dev-extension …``: the app ``_listen``
    would serve, with what it was given in ``app.state.listen``."""
    home = tmp_path / "home"
    write_config(home=home)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOVIA_APP", raising=False)
    monkeypatch.setattr(
        models_module, "provider_from_string", lambda *a, **k: ScriptedProvider([])
    )
    port = str(_free_port())

    def _serve(*argv: str, code: int = 0) -> Any:
        served: dict[str, Any] = {}
        monkeypatch.setattr(
            cli, "_listen", lambda app, **kw: served.update(app=app, **kw)
        )
        argv = ("--home", str(home), "--port", port, *argv)
        assert cli.main(list(argv)) == code
        if code:
            return None
        served["app"].state.listen = served
        return served["app"]

    _serve.home = home  # type: ignore[attr-defined]
    return _serve


def _client(app: Any) -> TestClient:
    """A client of ``app`` with the credential ``ctx.api`` carries: the
    server pairs browsers."""
    token = app.state.lovia_serving.pairing.extension_token
    return TestClient(
        app, base_url="http://localhost", headers={"Authorization": f"Bearer {token}"}
    )


def _rows(client: TestClient) -> list[dict[str, Any]]:
    res = client.get("/api/extensions")
    assert res.status_code == 200, res.text
    return list(res.json())


def _project(tmp_path: Path, package: str, code: str, name: str = "proj") -> Path:
    """A project of its own: ``src/<package>/__init__.py`` holding ``code``."""
    root = tmp_path / name
    (root / "src" / package).mkdir(parents=True)
    (root / "src" / package / "__init__.py").write_text(code, "utf-8")
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "{package}"\nversion = "0.3.0"\n'
        f'[project.entry-points."lovia.web.extensions"]\n'
        f'{package.replace("_", "-")} = "{package}:extension"\n',
        "utf-8",
    )
    return root


def test_a_src_layout_project_is_served_and_nothing_installed_is(
    serve: Any,
) -> None:
    installed = serve.home / "extensions"
    # What a normal start would load, and what it would clear away.
    (installed / "other" / "site-1").mkdir(parents=True)
    (installed / "other" / "extension.json").write_text('{"site": "site-1"}')
    (installed / ".staging-abc").mkdir()
    (installed / "gone").mkdir()
    (installed / "gone" / ".removed").touch()

    app = serve("--dev-extension", str(NOTES))
    with _client(app) as c:
        assert _rows(c) == [
            {
                "id": "notes",
                "version": "0.1.0",
                "description": (
                    "A test extension: notes the assistant takes, a page and a route."
                ),
                "source": str(NOTES.resolve()),
                "status": "running",
                "error": None,
                "from_source": True,
            }
        ]
        assert c.get("/ext/notes/notes").json() == []
        assert "/ext/notes/static/notes.js" in c.get("/").text
        assert c.get("/api/extensions/official").json() == []  # offline
    data = serve.home / "dev-extensions" / "notes"
    assert (data / "starts").read_text("utf-8") == "1"  # its lifespan ran
    # The install tree as it was: nothing cleared, nothing loaded.
    assert sorted(p.name for p in installed.iterdir()) == [
        ".staging-abc",
        "gone",
        "other",
    ]
    assert "other" not in str(app.state.listen["banner"])
    banner = app.state.listen["banner"]
    assert f"extension notes 0.1.0, from source: {NOTES.resolve()}" in banner
    assert "dev-extensions/_chats/lovia.db" in banner.replace(os.sep, "/")
    assert "config.json" in banner


def test_a_flat_project_is_served(serve: Any) -> None:
    with _client(serve("--dev-extension", str(FLAT))) as c:
        # ctx.data is <home>/dev-extensions/<id>/.
        assert c.get("/ext/flat/ping").json() == {"pong": "flat"}
        [row] = _rows(c)
        assert row["id"] == "flat" and row["from_source"] is True
    assert (serve.home / "dev-extensions" / "flat").is_dir()


def test_settings_manages_no_extension(serve: Any) -> None:
    app = serve("--dev-extension", str(FLAT))
    with _client(app) as c:
        for method, path in (
            ("POST", "/api/extensions"),
            ("POST", "/api/extensions/flat/update"),
            ("DELETE", "/api/extensions/flat"),
        ):
            res = c.request(method, path, json={"source": "lovia-telegram"})
            assert res.status_code == 403, (method, path)
            assert res.json()["detail"]["code"] == "extensions_from_source"
            assert "--dev-extension" in res.json()["detail"]["hint"]
        # No "Restart now": not a server that starts itself again.
        assert c.post("/api/extensions/restart").status_code in (404, 405)
        assert c.get("/api/info").json()["features"]["restart"] is False
    assert not (serve.home / "extensions").exists()


def test_its_chats_are_kept_apart_from_the_homes(
    serve: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start settles the runs a history says are running: those of the
    normal server, which may well be running, must not be its to settle."""
    import asyncio

    normal = serve.home / "lovia.db"

    async def running() -> None:
        row = RunRow(
            id="live",
            session_id="s1",
            agent="lovia",
            source="user",
            status="running",
            error=None,
            started_at=100.0,
            finished_at=None,
            usage=None,
        )
        await ChatStore.sqlite(normal).start_run(row)

    asyncio.run(running())
    monkeypatch.setenv("LOVIA_DB", str(normal))  # the normal server's, not this one's
    with _client(serve("--dev-extension", str(FLAT))) as c:
        assert c.get("/health").status_code == 200

    async def status() -> str:
        [row] = await ChatStore.sqlite(normal).list_runs()
        return row.status

    assert asyncio.run(status()) == "running"
    dev = serve.home / "dev-extensions"
    # Its history, and what a store keeps beside it, under a name no
    # extension id can be: never in an extension's ctx.data.
    assert (dev / "_chats" / "lovia.db").is_file()
    assert sorted(p.name for p in dev.iterdir()) == ["_chats", "flat"]


def test_the_homes_own_history_is_refused(
    serve: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(serve.home)
    for db in (str(serve.home / "lovia.db"), "lovia.db", "./sub/../lovia.db"):
        serve("--dev-extension", str(FLAT), "--db", db, code=2)
        err = capsys.readouterr().err
        assert "can't keep its chats in" in err and "hint:" in err
    # Nothing of the extension ran.
    assert not (serve.home / "dev-extensions").exists()
    assert not (serve.home / "lovia.db").exists()
    # Nor the history LOVIA_DB names: the normal server's.
    monkeypatch.setenv("LOVIA_DB", str(serve.home.parent / "normal.db"))
    serve("--dev-extension", str(FLAT), "--db", "../normal.db", code=2)
    assert "can't keep its chats in" in capsys.readouterr().err
    # Another file is the caller's choice.
    with _client(serve("--dev-extension", str(FLAT), "--db", "other.db")) as c:
        assert c.get("/health").status_code == 200
    assert (serve.home / "other.db").is_file()
    assert not (serve.home.parent / "normal.db").exists()


def test_it_listens_on_loopback_alone(
    serve: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve("--dev-extension", str(FLAT), "--host", "0.0.0.0", code=2)
    err = capsys.readouterr().err
    assert "listens on this machine alone" in err and "hint:" in err
    monkeypatch.setenv("LOVIA_HOST", "192.168.1.5")
    serve("--dev-extension", str(FLAT), code=2)
    assert "not on 192.168.1.5" in capsys.readouterr().err
    assert not (serve.home / "dev-extensions").exists()
    monkeypatch.setenv("LOVIA_HOST", "localhost")
    with _client(serve("--dev-extension", str(FLAT))) as c:
        assert c.get("/health").status_code == 200


def test_another_copy_of_its_package_stops_it_before_any_code_runs(
    serve: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ran = tmp_path / "ran"
    code = f"open({str(ran)!r}, 'a').write('x')\n"
    project = _project(tmp_path, "devext_twin", code + "def extension(ctx): ...\n")
    # An earlier install of it, first on the path.
    other = tmp_path / "site"
    (other / "devext_twin").mkdir(parents=True)
    (other / "devext_twin" / "__init__.py").write_text(code, "utf-8")
    monkeypatch.syspath_prepend(str(other))
    serve("--dev-extension", str(project), code=2)
    err = capsys.readouterr().err
    assert "devext_twin would be imported from" in err and str(other) in err
    assert "hint:" in err
    assert not ran.exists()
    assert "devext_twin" not in sys.modules


def test_a_missing_dependency_is_named_with_how_to_install_it(
    serve: Any, tmp_path: Path
) -> None:
    project = _project(
        tmp_path,
        "devext_needs",
        "import devext_no_such_dependency\n\ndef extension(ctx): ...\n",
    )
    app = serve("--dev-extension", str(project))
    with _client(app) as c:
        [row] = _rows(c)
    assert row["status"] == "error"
    assert "imports 'devext_no_such_dependency', which is not installed" in row["error"]
    assert f"{sys.executable} -m pip install devext_no_such_dependency" in row["error"]
    assert "devext-needs 0.3.0" in app.state.listen["banner"]
    assert "it failed to load" in app.state.listen["banner"]


def test_a_missing_module_of_an_installed_package_is_said_as_it_is(
    serve: Any, tmp_path: Path
) -> None:
    # json is there: its missing submodule is no dependency to install.
    project = _project(
        tmp_path,
        "devext_sub",
        "import json.devext_nowhere\n\ndef extension(ctx): ...\n",
    )
    with _client(serve("--dev-extension", str(project))) as c:
        [row] = _rows(c)
    assert row["status"] == "error"
    assert "No module named 'json.devext_nowhere'" in row["error"]
    assert "pip install" not in row["error"]


def test_a_project_that_is_no_extension_stops_the_start(
    serve: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    serve("--dev-extension", str(tmp_path / "nowhere"), code=2)
    assert "no pyproject.toml" in capsys.readouterr().err


def test_it_serves_alone(
    serve: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve("--dev-extension", str(FLAT), "--app", "mod:agent", code=2)
    err = capsys.readouterr().err
    assert "--dev-extension" in err and "--app" in err
    monkeypatch.setenv("LOVIA_APP", "mod:agent")
    serve("--dev-extension", str(FLAT), code=2)
    assert "unset LOVIA_APP" in capsys.readouterr().err
    monkeypatch.delenv("LOVIA_APP")
    serve("--dev-extension", str(FLAT), "--no-extensions", code=2)
    assert "--no-extensions" in capsys.readouterr().err
    assert not (serve.home / "dev-extensions").exists()


def test_reload_watches_the_project_and_keeps_its_data(
    serve: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import uvicorn

    from lovia.web import _uvicorn

    project = tmp_path / "notes"
    shutil.copytree(NOTES, project)
    run: list[uvicorn.Config] = []
    monkeypatch.setattr(_uvicorn, "run", run.append)
    monkeypatch.setenv(cli._RELOAD_ENV, "")  # restored after the test
    argv = ["--home", str(serve.home), "--port", str(_free_port())]
    argv += ["--dev-extension", "notes", "--reload"]
    assert cli.main(argv) == 0
    [config] = run
    assert config.should_reload and config.reload_dirs == [project.resolve()]
    assert "pyproject.toml" in config.reload_includes
    out = capsys.readouterr().out
    assert "--reload runs each change saved there" in out
    data = serve.home / "dev-extensions" / "notes"
    # The parent built it once, to check and announce: no lifespan there.
    assert not (data / "starts").exists()
    handoff = os.environ[cli._RELOAD_ENV]
    assert json.loads(handoff)["app"] is None

    for start in ("1", "2"):  # a worker, then the one a change restarted
        monkeypatch.setenv(cli._RELOAD_ENV, handoff)
        with _client(cli._reload_app()) as c:
            [row] = _rows(c)
            assert row["from_source"] and row["status"] == "running"
        assert (data / "starts").read_text("utf-8") == start

    # A worker pairs browsers, and on a terminal prints a link of its own: the
    # codes it redeems live in its memory, not the parent's.
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv(cli._RELOAD_ENV, handoff)
    worker = TestClient(cli._reload_app(), base_url="http://localhost")
    found = re.search(r"/#pair=(\S+)", capsys.readouterr().out)
    assert found
    assert worker.get("/api/extensions").status_code == 401
    pair = {"json": {"code": found.group(1)}, "headers": {"Origin": "http://localhost"}}
    assert worker.post("/auth/pair", **pair).status_code == 200


def test_reload_still_needs_something_to_reload(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("LOVIA_APP", raising=False)
    assert cli.main(["--reload"]) == 2
    assert "--dev-extension DIR" in capsys.readouterr().err
