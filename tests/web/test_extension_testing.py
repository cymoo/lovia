"""``lovia.web.testing.serve_extension``: an extension, from its project's
source, on a real loopback ``lovia web`` with a scripted model."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

from lovia.exceptions import UserError  # noqa: E402
from lovia.testing import ScriptedProvider, call, text  # noqa: E402
from lovia.transcript import ToolResultEntry  # noqa: E402
from lovia.web.extensions import Extensions, _read_project  # noqa: E402
from lovia.web.testing import serve_extension  # noqa: E402

pytestmark = pytest.mark.usefixtures("own_imports")

PROJECTS = Path(__file__).parent / "extension_projects"
NOTES = PROJECTS / "notes"
FLAT = PROJECTS / "flat"


def _frames(body: str) -> list[tuple[str, Any]]:
    frames = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if ": " in line
        )
        if "event" in fields:
            frames.append((fields["event"], json.loads(fields.get("data", "null"))))
    return frames


async def _until(check: Callable[[], Any]) -> None:
    for _ in range(300):
        if await check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out")


def _fail_at(stage: str) -> Callable[[Path], None]:
    return lambda data: (data / "fail").write_text(stage, "utf-8")


# --- docs: web-writing-extensions.md's "Testing one" shows this test ---------

PROJECT = NOTES


async def test_a_note_is_kept(tmp_path: Path) -> None:
    model = ScriptedProvider(
        [call("notes_add_note", {"text": "buy milk"}), text("Noted.")]
    )
    async with serve_extension(PROJECT, model=model, root=tmp_path) as web:
        res = await web.client.post("/api/chat", json={"message": "Note: buy milk"})
        assert res.json()["output"] == "Noted."
        notes = await web.client.get("/ext/notes/notes")
        assert notes.json() == ["buy milk"]


# --- end of the docs' code ---------------------------------------------------


@pytest.mark.parametrize(
    ("page", "heading"),
    [
        ("en/web-writing-extensions.md", "## Testing one"),
        ("zh/web-writing-extensions.md", "## 测试扩展"),
    ],
)
def test_the_docs_show_this_code(page: str, heading: str) -> None:
    md = (Path(__file__).parents[2] / "docs" / page).read_text(encoding="utf-8")
    section = re.split(r"\n##+ ", md[md.index(heading) :], maxsplit=1)[0]
    [block] = re.findall(r"```python\n(.*?)```", section, re.S)
    here = Path(__file__).read_text(encoding="utf-8")
    # The test itself, past the imports and where the project is.
    assert block.split("\n\n\n", 1)[1] in here


async def test_a_chat_calls_the_extensions_tool_and_its_route_reads_it(
    tmp_path: Path,
) -> None:
    model = ScriptedProvider(
        [call("notes_add_note", {"text": "buy milk"}), text("Noted.")]
    )
    async with serve_extension(NOTES, model=model, root=tmp_path) as web:
        res = await web.client.post("/api/chat", json={"message": "note milk"})
        assert res.status_code == 200, res.text
        assert res.json()["output"] == "Noted."

        notes = await web.client.get("/ext/notes/notes")
        assert notes.json() == ["buy milk"]
        assert json.loads((web.data / "notes.json").read_text("utf-8")) == ["buy milk"]
        assert web.data == tmp_path / "home" / "dev-extensions" / "notes"
        assert web.workspace == tmp_path / "workspace"
        script = await web.client.get("/ext/notes/static/notes.js")
        assert script.status_code == 200
    # No title was asked for: both calls are the chat's, the second with the
    # tool's result as the provider received it.
    assert len(model.entries) == 2
    [result] = [e for e in model.entries[1] if isinstance(e, ToolResultEntry)]
    assert result.output == "noted"


async def test_a_streamed_chat_reads_as_it_arrives(tmp_path: Path) -> None:
    model = ScriptedProvider([text("Hello there.")])
    async with serve_extension(NOTES, model=model, root=tmp_path) as web:
        async with web.client.stream(
            "POST", "/api/chat/stream", json={"message": "hi"}
        ) as res:
            assert res.status_code == 200
            body = "".join([chunk async for chunk in res.aiter_text()])
        frames = _frames(body)
        assert "".join(d["delta"] for e, d in frames if e == "text_delta") == (
            "Hello there."
        )
        assert frames[-1][0] == "run_completed"


async def test_the_client_is_signed_in_and_others_are_not(tmp_path: Path) -> None:
    import httpx

    async with serve_extension(NOTES, root=tmp_path, token="tok-123") as web:
        assert (await web.client.get("/ext/notes/notes")).status_code == 200
        assert "tok-123" not in web.url
        async with httpx.AsyncClient(base_url=web.url, trust_env=False) as anyone:
            assert (await anyone.get("/ext/notes/notes")).status_code == 401
            assert (await anyone.get("/api/sessions")).status_code == 401
            signed = {"Authorization": "Bearer tok-123"}
            assert (
                await anyone.get("/api/sessions", headers=signed)
            ).status_code == 200


async def test_the_lifespan_sees_the_first_runs_events(tmp_path: Path) -> None:
    # The lifespan connects to /api/events before uvicorn serves: the port
    # already takes it, so a chat sent at once is one it hears of.
    model = ScriptedProvider([text("ok")])
    async with serve_extension(NOTES, model=model, root=tmp_path) as web:
        assert (web.data / "accepting").read_text("utf-8") == "yes"
        await web.client.post("/api/chat", json={"message": "a"})

        async def finished() -> bool:
            seen = (await web.client.get("/ext/notes/seen")).json()
            return "run_finished" in seen

        await _until(finished)


async def test_one_server_at_a_time(tmp_path: Path) -> None:
    async with serve_extension(NOTES, root=tmp_path / "a") as web:
        with pytest.raises(UserError, match="already running"):
            async with serve_extension(NOTES, root=tmp_path / "b"):
                pass
        # The refusal left the first one serving.
        assert (await web.client.get("/ext/notes/notes")).status_code == 200
    async with serve_extension(NOTES, root=tmp_path / "b") as web:
        assert (await web.client.get("/ext/notes/notes")).status_code == 200


async def test_entering_the_same_root_again_is_a_restart(tmp_path: Path) -> None:
    first = ScriptedProvider([call("notes_add_note", {"text": "one"}), text("ok")])
    async with serve_extension(NOTES, model=first, root=tmp_path) as web:
        res = await web.client.post("/api/chat", json={"message": "a"})
        session = res.json()["session_id"]

        async def finished() -> bool:
            seen = (await web.client.get("/ext/notes/seen")).json()
            return "run_finished" in seen

        await _until(finished)

    second = ScriptedProvider([text("still here")])
    async with serve_extension(NOTES, model=second, root=tmp_path) as web:
        assert (await web.client.get("/ext/notes/notes")).json() == ["one"]
        assert (web.data / "starts").read_text("utf-8") == "2"
        # The chat is kept, and continues on this start's model.
        res = await web.client.post(
            "/api/chat", json={"message": "b", "session_id": session}
        )
        assert res.json()["output"] == "still here"

        # The extension's event stream works on the second server too: the
        # first one's stop did not end it.
        async def finished() -> bool:
            seen = (await web.client.get("/ext/notes/seen")).json()
            return "run_finished" in seen

        await _until(finished)


async def test_a_stream_still_open_ends_with_the_server(tmp_path: Path) -> None:
    import httpx

    async with httpx.AsyncClient(trust_env=False, timeout=None) as page:

        async def watch(url: str, token: str) -> None:
            headers = {"Authorization": f"Bearer {token}"}
            # Ended either way: sse-starlette before 3.8 (Python 3.10) drops
            # the stream at exit without its closing chunk.
            with contextlib.suppress(httpx.RemoteProtocolError):
                async with page.stream(
                    "GET", f"{url}/api/events", headers=headers
                ) as res:
                    async for _ in res.aiter_lines():
                        pass

        async def served() -> asyncio.Task[None]:
            async with serve_extension(NOTES, root=tmp_path, token="t") as web:
                watching = asyncio.create_task(watch(web.url, "t"))
                await asyncio.sleep(0.2)
                assert not watching.done()
            return watching

        # A browser's event stream, left open, does not hold the exit (nor
        # wait out the 10 seconds after which uvicorn cuts it).
        watching = await asyncio.wait_for(served(), 8)
        await asyncio.wait_for(watching, 5)
        # Nor does the stop end the next server's streams at once.
        async with serve_extension(NOTES, root=tmp_path, token="t") as web:
            again = asyncio.create_task(watch(web.url, "t"))
            await asyncio.sleep(0.8)
            assert not again.done()
        await asyncio.wait_for(again, 5)


async def test_without_a_model_a_run_fails_and_routes_still_answer(
    tmp_path: Path,
) -> None:
    async with serve_extension(NOTES) as web:
        assert (await web.client.get("/ext/notes/notes")).json() == []
        res = await web.client.post("/api/chat", json={"message": "hi"})
        assert res.status_code >= 400
        root = web.workspace.parent
    assert not root.exists()  # a root of its own is removed


async def test_ctx_model_is_the_scripted_model(tmp_path: Path) -> None:
    model = ScriptedProvider([text("Two notes.")])
    async with serve_extension(NOTES, model=model, root=tmp_path) as web:
        res = await web.client.post("/ext/notes/summary")
        assert res.status_code == 200, res.text
        assert res.json() == {"summary": "Two notes."}


async def test_a_flat_project_loads(tmp_path: Path) -> None:
    async with serve_extension(FLAT, root=tmp_path) as web:
        res = await web.client.get("/ext/flat/ping")
        assert res.json() == {"pong": "flat"}
        listed = (await web.client.get("/api/extensions")).json()["extensions"]
        assert [(e["id"], e["version"], e["status"]) for e in listed] == [
            ("flat", "0.2.0", "running")
        ]


async def test_a_settings_save_builds_no_real_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lovia.web import builder
    from lovia.web.config import models

    def real(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a real provider was built")

    monkeypatch.setattr(models, "provider_from_string", real)
    monkeypatch.setattr(builder, "provider_from_string", real)
    retired: list[object] = []
    monkeypatch.setattr(
        models.ModelRuntime, "_retire", lambda _self, p: retired.append(p)
    )
    model = ScriptedProvider([text("from the other")])
    async with serve_extension(NOTES, model=model, root=tmp_path) as web:
        res = await web.client.post(
            "/api/config/models",
            json={"id": "other", "model": "openai:gpt-other", "api_key": "sk-x"},
        )
        assert res.status_code == 201, res.text
        res = await web.client.put(
            "/api/config/roles", json={"vision": "other", "aux": "other"}
        )
        assert res.status_code == 200, res.text
        res = await web.client.post(
            "/api/chat", json={"message": "hi", "model": "other"}
        )
        assert res.status_code == 200, res.text
        assert res.json()["output"] == "from the other"
        # The chat's own model is the served one: the next save keeps it.
        res = await web.client.put("/api/config/roles", json={"aux": None})
        assert res.status_code == 200, res.text
    assert model not in retired


async def test_nothing_goes_past_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    resolve = socket.getaddrinfo

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        asked.append(str(host))
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    model = ScriptedProvider([call("notes_add_note", {"text": "x"}), text("ok")])
    async with serve_extension(NOTES, model=model, root=tmp_path) as web:
        await web.client.post("/api/chat", json={"message": "hi"})
        assert (await web.client.get("/api/extensions/official")).json() == []
        assert (await web.client.get("/api/extensions/updates")).json() == {}
        assert (await web.client.get("/api/config")).status_code == 200
        assert (await web.client.get("/api/config/skills")).status_code == 200
    assert set(asked) <= {"127.0.0.1", "localhost"}, asked


@pytest.mark.parametrize(
    ("stage", "said"),
    [
        ("factory", "load: RuntimeError: the factory broke"),
        ("customize", "customize: ValueError: customize broke"),
        ("mount", "mount:"),
        ("lifespan", "lifespan: RuntimeError: the lifespan broke"),
    ],
)
async def test_a_failing_extension_raises_on_entry(
    tmp_path: Path, stage: str, said: str
) -> None:
    path = list(sys.path)
    with pytest.raises(UserError) as caught:
        async with serve_extension(NOTES, root=tmp_path, prepare=_fail_at(stage)):
            raise AssertionError("served")
    assert "'notes'" in str(caught.value)
    assert said in str(caught.value)
    assert caught.value.hint
    assert caught.value.__cause__ is not None
    assert sys.path == path
    # What failed shut down: the same root serves again once it is fixed.
    (tmp_path / "home" / "dev-extensions" / "notes" / "fail").unlink()
    async with serve_extension(NOTES, root=tmp_path) as web:
        assert (await web.client.get("/ext/notes/notes")).status_code == 200


async def test_prepare_runs_before_the_factory(tmp_path: Path) -> None:
    def prepare(data: Path) -> None:
        (data / "notes.json").write_text('["from prepare"]', "utf-8")

    async with serve_extension(NOTES, root=tmp_path, prepare=prepare) as web:
        assert (await web.client.get("/ext/notes/notes")).json() == ["from prepare"]


async def test_a_lovia_home_is_refused_as_root(tmp_path: Path, fake_home: Path) -> None:
    for root in (fake_home / ".lovia", fake_home):
        with pytest.raises(UserError, match="lovia home"):
            async with serve_extension(NOTES, root=root):
                pass
    custom = tmp_path / "custom"
    custom.mkdir()
    (custom / "config.json").write_text("{}", "utf-8")
    with pytest.raises(UserError, match="lovia home"):
        async with serve_extension(NOTES, root=custom):
            pass


# ------------------------------------------------------------ the project -


def _project(root: Path, pyproject: str, package: str | None = None) -> Path:
    root.mkdir(parents=True)
    (root / "pyproject.toml").write_text(pyproject, "utf-8")
    if package is not None:
        (root / "src" / package).mkdir(parents=True)
        (root / "src" / package / "__init__.py").write_text(
            "def extension(ctx):\n    raise RuntimeError('imported')\n", "utf-8"
        )
    return root


_ENTRY = '[project.entry-points."lovia.web.extensions"]\n'


def test_a_project_is_read_without_importing_it(tmp_path: Path) -> None:
    project = _read_project(NOTES)
    assert (project.id, project.version, project.package) == (
        "notes",
        "0.1.0",
        "lovia_test_notes",
    )
    assert project.source == (NOTES / "src").resolve()
    assert _read_project(FLAT).source == FLAT.resolve()


@pytest.mark.parametrize(
    ("pyproject", "said"),
    [
        ('[project]\nname = "x"\ndynamic = ["version"]\n', "static"),
        ('[project]\nname = "x"\nversion = "1"\n', "declares none"),
        (
            f'[project]\nname = "x"\nversion = "1"\n{_ENTRY}a = "p:f"\nb = "p:g"\n',
            "declares several",
        ),
        (f'[project]\nname = "x"\nversion = "1"\n{_ENTRY}lovia-x = "p:f"\n', "id"),
        (f'[project]\nname = "x"\nversion = "1"\n{_ENTRY}x = "nowhere:f"\n', "src/"),
        (f'[project]\nname = "x"\nversion = "1"\n{_ENTRY}x = "lovia x"\n', "entry"),
        (f'[project]\nname = "x"\nversion = "1"\n{_ENTRY}x = ""\n', "entry"),
        (f'[project]\nname = "x"\nversion = "1"\n{_ENTRY}x = "pkg"\n', "entry"),
        ("not toml [", "cannot read"),
    ],
)
def test_a_project_that_cannot_be_read_is_refused(
    tmp_path: Path, pyproject: str, said: str
) -> None:
    root = _project(tmp_path / "p", pyproject)
    with pytest.raises(UserError, match=said) as caught:
        _read_project(root)
    assert caught.value.hint or said == "cannot read"


def test_no_pyproject_is_refused(tmp_path: Path) -> None:
    with pytest.raises(UserError, match="no pyproject.toml") as caught:
        _read_project(tmp_path)
    assert caught.value.hint


async def test_another_copy_of_the_package_is_refused_before_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pyproject = (
        f'[project]\nname = "x"\nversion = "1"\n{_ENTRY}twin = "lovia_twin:extension"\n'
    )
    project = _project(tmp_path / "project", pyproject, "lovia_twin")
    other = tmp_path / "installed" / "lovia_twin"
    other.mkdir(parents=True)
    (other / "__init__.py").write_text("raise RuntimeError('imported')\n", "utf-8")
    monkeypatch.syspath_prepend(str(tmp_path / "installed"))
    with pytest.raises(UserError, match="would be imported from") as caught:
        async with serve_extension(project, root=tmp_path / "root"):
            pass
    assert str(other) in str(caught.value)
    assert "lovia_twin" not in sys.modules
    # Refused, the project's source is not left on sys.path.
    path = list(sys.path)
    extensions = Extensions(tmp_path / "home", base_url="http://127.0.0.1:9")
    with pytest.raises(UserError, match="would be imported from"):
        extensions.load_project(project)
    assert sys.path == path


def _skilled(root: Path, package: str, returns: str) -> Path:
    """A project whose package ships ``skills/report`` and whose factory
    returns ``Extension(<returns>)``."""
    entry = f'skilled = "{package}:extension"\n'
    project = _project(root, f'[project]\nname = "x"\nversion = "1"\n{_ENTRY}{entry}')
    source = project / "src" / package
    (source / "skills" / "report").mkdir(parents=True)
    (source / "skills" / "report" / "SKILL.md").write_text(
        "---\nname: report\ndescription: monthly report\n---\nbody\n", "utf-8"
    )
    (source / "static").mkdir()
    (source / "__init__.py").write_text(
        "from lovia.web.extensions import Extension\n\n"
        f"def extension(ctx):\n    return Extension({returns})\n",
        "utf-8",
    )
    return project


async def test_a_project_from_source_ships_its_skills(tmp_path: Path) -> None:
    project = _skilled(tmp_path / "project", "lovia_test_skilled", "skills='skills'")
    async with serve_extension(project, root=tmp_path / "root") as web:
        res = await web.client.get("/api/skills", params={"agent": "lovia"})
        assert [(s["name"], s["description"]) for s in res.json()] == [
            ("report", "monthly report")
        ]
        res = await web.client.get("/api/config/skills")
        last = res.json()["roots"][-1]
        assert (last["kind"], last["extension_id"]) == ("extension", "skilled")
        assert last["path"] == str(
            (project / "src" / "lovia_test_skilled" / "skills").resolve()
        )


@pytest.mark.parametrize(
    ("package", "returns", "said"),
    [
        ("lovia_test_skilled_out", "skills='..'", "is outside the package"),
        (
            "lovia_test_skilled_js",
            "static=__path__[0] + '/static', scripts=['view.js']",
            "which is no file in static",
        ),
        (
            "lovia_test_skilled_prompt",
            "customize=lambda agent: agent.clone(instructions='mine')",
            "customize replaced the agent's instructions",
        ),
    ],
)
async def test_a_project_from_source_gets_the_installs_checks(
    tmp_path: Path, package: str, returns: str, said: str
) -> None:
    project = _skilled(tmp_path / "project", package, returns)
    with pytest.raises(UserError, match="failed to start") as caught:
        async with serve_extension(project, root=tmp_path / "root"):
            raise AssertionError("served")
    assert said in str(caught.value)
    assert caught.value.hint
