"""What an MCP server asks the user mid-call, in the web: the registry, the
frames, POST /api/chat/elicit and what a run says it waits on."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from lovia import Agent  # noqa: E402
from lovia.plugins.mcp import MCP, Elicitation, MCPServerStdio  # noqa: E402
from lovia.run_context import RunContext  # noqa: E402
from lovia.web import Elicitations  # noqa: E402
from lovia.web.builder import Deployment  # noqa: E402
from lovia.web.config import ConfigRuntime, LoadedConfig, WebConfig, storage  # noqa: E402
from lovia.web.config.schema import MCPServerConfig  # noqa: E402
from lovia.web.default import ELICITATION_TIMEOUT, default_app  # noqa: E402
from lovia.web.mcp import MCPBook, SettingsMCP  # noqa: E402
from lovia.web.run_deps import RUN_IN_TASK  # noqa: E402
from lovia.web.sse import ElicitationAsked, ElicitationResolved  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_supervisor import _client, _spawn, _wait_run  # noqa: E402
from .test_web import _app, _parse_sse  # noqa: E402

STUB = str(Path(__file__).parents[1] / "plugins" / "mcp_stub_server.py")
SCHEMA = {
    "type": "object",
    "properties": {"version": {"type": "string"}},
    "required": ["version"],
}
FORM = Elicitation(server="tests", message="Which version?", schema=SCHEMA)
SECRET = "v2.3.1-do-not-echo"


def _ctx(session_id: str | None = "s1") -> RunContext[Any]:
    return RunContext(deps=None, entries=[], agent=None, session_id=session_id)  # type: ignore[arg-type]


def _desk(**kw: Any) -> tuple[Elicitations, list[tuple[str, Any]]]:
    desk, frames = Elicitations(**kw), []
    desk.publish = lambda sid, frame: frames.append((sid, frame))
    return desk, frames


async def _asked(desk: Elicitations, request: Elicitation = FORM) -> asyncio.Task[Any]:
    task = asyncio.ensure_future(desk.ask(request, _ctx()))
    await asyncio.sleep(0)
    return task


# ------------------------------------------------------------ the registry -


async def test_a_request_is_shown_answered_and_closed_without_its_values() -> None:
    desk, frames = _desk(timeout=60)
    task = await _asked(desk)
    ((sid, asked),) = frames
    assert sid == "s1" and isinstance(asked, ElicitationAsked)
    assert (asked.server, asked.message, asked.schema) == (
        "tests",
        FORM.message,
        SCHEMA,
    )
    assert asked.timeout == 60 and asked.expires_at is not None
    assert [p.id for p in desk.pending("s1")] == [asked.id]
    assert desk.pending("other") == []

    assert desk.resolve("other", asked.id, "decline") is False  # another chat's
    assert desk.resolve("s1", asked.id, {"version": SECRET}) is True
    assert desk.resolve("s1", asked.id, "decline") is False  # the first one counts
    assert await task == {"version": SECRET}
    assert frames[-1][1] == ElicitationResolved(asked.id, "accept", "user")
    assert SECRET not in repr(frames)
    assert desk.pending("s1") == []


async def test_a_declined_request_says_so() -> None:
    desk, frames = _desk()
    task = await _asked(desk)
    assert frames[0][1].expires_at is None  # no timeout: waits as its call does
    desk.resolve("s1", frames[0][1].id, "decline")
    assert await task == "decline"
    assert (frames[-1][1].action, frames[-1][1].cause) == ("decline", "user")


async def test_nobody_answering_in_time_is_a_cancel() -> None:
    desk, frames = _desk(timeout=0.05)
    assert await desk.ask(FORM, _ctx()) == "cancel"
    assert (frames[-1][1].action, frames[-1][1].cause) == ("cancel", "timeout")
    assert desk.pending("s1") == []


async def test_a_call_that_ends_first_closes_its_card() -> None:
    # A stop: the MCP plugin cancels the handler as the call ends.
    desk, frames = _desk(timeout=60)
    task = await _asked(desk)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (frames[-1][1].action, frames[-1][1].cause) == ("cancel", "cancel")
    assert desk.pending("s1") == [] and desk._waiting == {}


async def test_an_app_that_shows_no_cards_answers_cancel(
    caplog: pytest.LogCaptureFixture,
) -> None:
    desk = Elicitations()
    with caplog.at_level(logging.WARNING, logger="lovia.web.elicitations"):
        assert await desk.ask(FORM, _ctx()) == "cancel"
    assert "elicitations= to create_app" in caplog.text
    wired, frames = _desk()
    assert await wired.ask(FORM, None) == "cancel"  # outside a run
    assert await wired.ask(FORM, _ctx(None)) == "cancel"  # a run outside a chat
    assert frames == []


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "file:///etc/passwd", "data:text/html,x", "x"]
)
async def test_a_link_that_is_not_http_gets_no_card(url: str) -> None:
    desk, frames = _desk()
    link = Elicitation(server="tests", message="Open this.", url=url)
    assert await desk.ask(link, _ctx()) == "cancel"
    assert frames == []


async def test_an_http_link_is_shown() -> None:
    desk, frames = _desk()
    link = Elicitation(server="tests", message="Sign in.", url="https://example.com/a")
    task = await _asked(desk, link)
    assert (frames[0][1].url, frames[0][1].schema) == ("https://example.com/a", None)
    desk.resolve("s1", frames[0][1].id, {})
    assert await task == {}


# ------------------------------------------------------- who gets a handler -


def _connects(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The handler each server of a run is connected with."""
    import lovia.web.mcp as web_mcp

    given: list[Any] = []
    connect = web_mcp.connect

    async def recording(
        cfg: Any, timeout: float, elicitation: Any = None, **kw: Any
    ) -> Any:
        given.append(elicitation)
        return await connect(cfg, timeout, elicitation, **kw)

    monkeypatch.setattr(web_mcp, "connect", recording)
    return given


async def test_a_task_chat_gets_no_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    given = _connects(monkeypatch)
    desk, _ = _desk()
    cfg = MCPServerConfig(name="stub", command=sys.executable, args=[STUB])
    plugin = SettingsMCP([cfg], MCPBook(elicitation=desk.ask))

    chat = await plugin.setup(_ctx())
    token = RUN_IN_TASK.set(True)
    try:
        task = await plugin.setup(_ctx("task-1"))
    finally:
        RUN_IN_TASK.reset(token)
    assert given == [desk.ask, None]
    # So the server hears nobody can answer, and falls back by itself.
    caps = next(t for t in task.tools if t.name == "stub__add")
    assert json.loads(str(await caps.invoke({"caps": True}, _ctx("task-1")))) is None
    caps = next(t for t in chat.tools if t.name == "stub__add")
    assert json.loads(str(await caps.invoke({"caps": True}, _ctx()))) is not None
    await chat.aclose()
    await task.aclose()


def test_the_settings_servers_ask_through_the_apps_registry(tmp_path: Path) -> None:
    desk = Elicitations()
    path = storage.config_path(tmp_path)
    loaded = LoadedConfig(WebConfig(), path, storage.display_path(path), exists=False)
    runtime = ConfigRuntime(
        deployment=Deployment(),
        loaded=loaded,
        store=ChatStore.in_memory(),
        elicitations=desk,
    )
    assert runtime.mcp.elicitation == desk.ask
    bare = ConfigRuntime(
        deployment=Deployment(), loaded=loaded, store=ChatStore.in_memory()
    )
    assert bare.mcp.elicitation is None


def test_lovia_web_waits_ten_minutes_for_an_answer(tmp_path: Path) -> None:
    app = default_app(home=tmp_path)
    desk = app.state.deps.elicitations
    assert desk.timeout == ELICITATION_TIMEOUT == 600
    assert app.state.deps.config_runtime.mcp.elicitation == desk.ask


# ------------------------------------------------------------ over the API -


def _served(desk: Elicitations, ask: dict[str, Any]) -> tuple[Any, ScriptedProvider]:
    provider = ScriptedProvider(
        [call("stub__add", {"a": 1, "b": 2, "elicit": ask}, call_id="c1"), text("ok")]
    )
    server = MCPServerStdio(
        name="stub", command=sys.executable, args=[STUB], elicitation=desk.ask
    )
    agent = Agent(name="bot", model=provider, plugins=[MCP(server)])
    return _app(agent, elicitations=desk), provider


async def _pending(desk: Elicitations, sid: str = "s1") -> str:
    for _ in range(500):
        if waiting := desk.pending(sid):
            return waiting[0].id
        await asyncio.sleep(0.02)
    raise AssertionError("nothing was asked")


def _result(provider: ScriptedProvider) -> dict[str, Any]:
    """What the server heard, as its tool then told the model."""
    (said,) = [m for m in provider.calls[-1] if m.role == "tool"]
    return json.loads(str(said.content))


ASK = {"mode": "form", "message": "Which version?", "requestedSchema": SCHEMA}


async def test_a_form_is_asked_in_the_chat_and_its_answer_reaches_the_server() -> None:
    desk = Elicitations(timeout=60)
    app, provider = _served(desk, ASK)
    deps = app.state.deps
    emitted: list[str] = []
    emit = deps.emit
    deps.emit = lambda event, data: (emitted.append(event), emit(event, data))
    async with app.router.lifespan_context(app), _client(app) as ac:
        task, lines = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        eid = await _pending(desk)
        (row,) = (await ac.get("/api/runs")).json()
        assert row["status"] == "running"
        assert row["waits_on"] == {
            "kind": "elicitation",
            "id": eid,
            "name": "stub",
            "arguments": None,
        }
        # Another tab opens the chat: it is shown the same card.
        other, other_lines = _spawn(
            ac, "/api/chat/reconnect", params={"session_id": "s1"}
        )

        wrong = await ac.post(
            "/api/chat/elicit",
            json={"session_id": "s1", "id": "nope", "action": "decline"},
        )
        assert wrong.status_code == 404
        assert wrong.json()["detail"]["code"] == "elicitation_not_found"
        ok = await ac.post(
            "/api/chat/elicit",
            json={
                "session_id": "s1",
                "id": eid,
                "action": "accept",
                "content": {"version": SECRET},
            },
        )
        assert ok.status_code == 200 and ok.json() == {"ok": True}
        await asyncio.wait_for(asyncio.gather(task, other), timeout=10)
        late = await ac.post(
            "/api/chat/elicit",
            json={"session_id": "s1", "id": eid, "action": "decline"},
        )
        assert late.status_code == 404
        assert (await ac.get("/api/runs")).json() == []

    assert _result(provider) == {"action": "accept", "content": {"version": SECRET}}
    for seen in (lines, other_lines):
        frames = _parse_sse("\n".join(seen))
        (asked,) = [d for e, d in frames if e == "elicitation"]
        assert asked["id"] == eid and asked["server"] == "stub"
        assert asked["message"] == "Which version?" and asked["schema"] == SCHEMA
        assert asked["url"] is None and asked["timeout"] == 60
        (closed,) = [d for e, d in frames if e == "elicitation_resolved"]
        assert closed == {"id": eid, "action": "accept", "cause": "user"}
        # The value went to the server and into the tool's result, which the
        # server chose to echo — not into the card's own frames.
        assert SECRET not in json.dumps([asked, closed])
    assert emitted.count("run_status") >= 2  # asked, then answered


async def test_declining_reaches_the_server_as_a_decline() -> None:
    desk = Elicitations()
    app, provider = _served(desk, ASK)
    async with app.router.lifespan_context(app), _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        eid = await _pending(desk)
        res = await ac.post(
            "/api/chat/elicit",
            json={"session_id": "s1", "id": eid, "action": "decline"},
        )
        assert res.json() == {"ok": True}
        await asyncio.wait_for(task, timeout=10)
    assert _result(provider) == {"action": "decline"}


async def test_a_stop_closes_the_card_and_leaves_nothing_waiting() -> None:
    desk = Elicitations(timeout=60)
    app, _ = _served(desk, ASK)
    async with app.router.lifespan_context(app), _client(app) as ac:
        said: list[Any] = []
        publish = desk.publish
        assert publish is not None
        desk.publish = lambda sid, frame: (said.append(frame), publish(sid, frame))
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        eid = await _pending(desk)
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        await asyncio.wait_for(task, timeout=10)
        await _wait_run(ac, "s1", gone=True)
        assert desk.pending("s1") == [] and desk._waiting == {}
    # The page that pressed Stop has frozen its chat by then (it closes the
    # card itself, as the stream ends); a tab still listening hears this.
    assert said[-1] == ElicitationResolved(eid, "cancel", "cancel")


async def test_a_link_that_is_not_http_reaches_no_page() -> None:
    desk = Elicitations()
    ask = {
        "mode": "url",
        "message": "Open this.",
        "url": "javascript:alert(1)",
        "elicitationId": "1",
    }
    app, provider = _served(desk, ask)
    async with app.router.lifespan_context(app), _client(app) as ac:
        task, lines = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await asyncio.wait_for(task, timeout=10)
    names = [e for e, _ in _parse_sse("\n".join(lines))]
    assert "run_completed" in names and "elicitation" not in names
    assert _result(provider) == {"action": "cancel"}


async def test_an_app_without_the_registry_has_no_such_route_to_answer() -> None:
    app = _app(Agent(name="bot", model=ScriptedProvider([])))
    async with app.router.lifespan_context(app), _client(app) as ac:
        res = await ac.post(
            "/api/chat/elicit",
            json={"session_id": "s1", "id": "x", "action": "decline"},
        )
        assert res.status_code == 404
        assert res.json()["detail"]["code"] == "feature_unavailable"
        bad = await ac.post(
            "/api/chat/elicit",
            json={"session_id": "s1", "id": "x", "action": "cancel"},
        )
        assert bad.status_code == 422  # only the user's two answers
