"""``lovia.web.bridge`` end to end: a real ``default_app`` listening on
loopback with a scripted model on one side, a recording chat app on the
other. Nothing leaves the machine."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Annotated, Any

import httpx
import pytest

pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")

from fastapi import APIRouter, FastAPI, Request  # noqa: E402

from lovia import Agent, RunContext, ToolError, tool  # noqa: E402
from lovia.exceptions import UserError  # noqa: E402
from lovia.plugins import PluginInstance  # noqa: E402
from lovia.testing import ScriptedProvider, batch, call, text  # noqa: E402
from lovia.transcript import TextDelta  # noqa: E402
from lovia.web import bridge as bridge_module  # noqa: E402
from lovia.web import default, default_app  # noqa: E402
from lovia.web.bridge import Ask, Bridge, File, Notice, Text, Typing  # noqa: E402
from lovia.web.config import models as models_module  # noqa: E402
from lovia.web.titles import TITLE_INSTRUCTIONS  # noqa: E402
from lovia.workspace import path_permission  # noqa: E402

PEER = "alice"
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0000003010100c9fe92ef"
    "0000000049454e44ae426082"
)

# ---------------------------------------------------------------- the model -


class Gate:
    """A scripted turn the model does not start until ``open()``."""

    def __init__(self, then: Any) -> None:
        self.then = then
        self._opened = asyncio.Event()
        #: The model call is held: its turn has read its input, so a message
        #: steered in now is read by the next turn.
        self.reached = False

    def open(self) -> None:
        self._opened.set()

    async def wait(self) -> None:
        self.reached = True
        await self._opened.wait()


class Trickle:
    """A scripted turn whose text arrives a few characters at a time."""

    def __init__(self, then: Any, every: float = 0.02, size: int = 3) -> None:
        self.then, self.every, self.size = then, every, size


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The model's turns, in order; the chat's title is not one of them."""
    turns: list[Any] = []

    def _titling(entries: Any) -> bool:
        return any(getattr(e, "content", None) == TITLE_INSTRUCTIONS for e in entries)

    class Scripted(ScriptedProvider):
        def __init__(self) -> None:
            super().__init__([])
            self._script = turns  # shared: every agent the server builds pops it

        def _pop(self, input: Any) -> Any:
            if _titling(input):
                return text("A title")
            return super()._pop(input)

        async def stream(self, entries: Any, **kwargs: Any) -> Any:
            if _titling(entries):
                async for delta in super().stream(entries, **kwargs):
                    yield delta
                return
            if turns and isinstance(turns[0], Gate):
                gate = turns[0]
                await gate.wait()
                if turns and turns[0] is gate:
                    turns[0] = gate.then
            trickle = None
            if turns and isinstance(turns[0], Trickle):
                trickle, turns[0] = turns[0], turns[0].then
            pending = ""
            async for delta in super().stream(entries, **kwargs):
                if trickle is not None and isinstance(delta, TextDelta):
                    pending += delta.text
                    if len(pending) >= trickle.size:
                        await asyncio.sleep(trickle.every)
                        yield TextDelta(text=pending)
                        pending = ""
                    continue
                if pending:
                    yield TextDelta(text=pending)
                    pending = ""
                yield delta

    monkeypatch.setattr(
        models_module, "provider_from_string", lambda *a, **k: Scripted()
    )
    return turns


# --------------------------------------------------------------- the server -


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass
class Served:
    client: httpx.AsyncClient
    workspace: Path
    deps: Any = None


@tool(return_direct=True)
def clause(n: int) -> str:
    """A contract clause, verbatim."""
    return "**Clause 7** as written"


@tool
def lookup(word: str) -> str:
    """Look a word up."""
    return f"{word}: found"


@pytest.fixture
async def web(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    write_config: Callable[..., Path],
    script: list[Any],
) -> AsyncIterator[Callable[..., Awaitable[Served]]]:
    """``await web()``: what ``lovia web`` serves, listening on loopback until
    the test ends. Call it again for a restart."""
    home, workspace = tmp_path / "home", tmp_path / "workspace"
    workspace.mkdir()
    write_config(home=home)
    monkeypatch.chdir(workspace)

    class Server(uvicorn.Server):  # type: ignore[misc, name-defined]
        @contextlib.contextmanager
        def capture_signals(self) -> Iterator[None]:  # the test runner's stay
            yield

    running: list[tuple[Any, asyncio.Task[None], httpx.AsyncClient]] = []

    async def stop() -> None:
        from sse_starlette.sse import AppStatus

        while running:
            server, task, client = running.pop()
            await client.aclose()
            # What uvicorn's signal handler does: open event streams end only
            # once sse-starlette hears of the exit, and no signal comes.
            AppStatus.should_exit = True
            server.should_exit = True
            try:
                await asyncio.wait_for(task, 30)
            finally:
                AppStatus.should_exit = False

    async def serve(customize: Any = None) -> Served:
        await stop()

        def tools(agent: Agent[Any]) -> Agent[Any]:
            agent = agent.clone(tools=[*agent.tools, clause, lookup])
            return customize(agent) if customize is not None else agent

        app = default_app(home=home, workspace=workspace, customize=tools)
        port = _free_port()
        server = Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        )
        task = asyncio.create_task(server.serve())
        client = httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}",
            timeout=httpx.Timeout(30.0, read=None),
            trust_env=False,
            transport=httpx.AsyncHTTPTransport(retries=5),
        )
        running.append((server, task, client))
        for _ in range(250):
            if server.started:
                break
            await asyncio.sleep(0.02)
        assert server.started, "the server did not start"
        return Served(client=client, workspace=workspace, deps=app.state.deps)

    yield serve
    await stop()


# ------------------------------------------------------------- the chat app -


@dataclass
class App:
    """A chat app that keeps what it was sent."""

    sent: list[Any] = field(default_factory=list)
    typing: list[bool] = field(default_factory=list)
    #: Seconds each send takes: a slow app.
    delay: float = 0.0
    fail: bool = False

    async def send(self, peer: str, out: Any) -> Any:
        assert peer == PEER
        if isinstance(out, Typing):
            self.typing.append(out.on)
            return None
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("the app is away")
        self.sent.append(out)
        if isinstance(out, Ask) and out.outcome is None:
            return {"card": out.id}
        if isinstance(out, Text) and not out.final:
            return out.ref or "message-1"
        return None

    def texts(self) -> list[str]:
        return [o.text for o in self.sent if isinstance(o, Text) and o.final]

    def notices(self) -> list[str]:
        return [o.code for o in self.sent if isinstance(o, Notice)]

    def cards(self, outcome: Any = None) -> list[Ask]:
        return [o for o in self.sent if isinstance(o, Ask) and o.outcome == outcome]


@pytest.fixture
def chat_app() -> App:
    return App()


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Bridge, "typing_interval", 0.1)
    monkeypatch.setattr(Bridge, "retry_delay", 0.05)


@pytest.fixture
async def connect(
    web: Callable[..., Awaitable[Served]], chat_app: App, tmp_path: Path
) -> AsyncIterator[Callable[..., Awaitable[tuple[Served, Bridge]]]]:
    """``served, bridge = await connect(typed=True)``: a server and a bridge
    entered against it. Again for a restart of both, on the same data."""
    stack = contextlib.AsyncExitStack()
    entered: list[contextlib.AsyncExitStack] = []

    async def _connect(
        customize: Any = None, enter: bool = True, **options: Any
    ) -> tuple[Served, Bridge]:
        while entered:
            await entered.pop().aclose()
        served = await web(customize)
        bridge = Bridge(served.client, tmp_path / "data", chat_app.send, **options)
        if enter:
            inner = contextlib.AsyncExitStack()
            await inner.enter_async_context(bridge)
            entered.append(inner)
            stack.push_async_callback(inner.aclose)
        return served, bridge

    yield _connect
    await stack.aclose()


Until = Callable[..., Awaitable[Any]]


@pytest.fixture
def until() -> Until:
    """``await until(lambda: ...)``: poll until it holds, and return it."""

    async def _until(check: Callable[[], Any], timeout: float = 10.0) -> Any:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            found = check()
            if asyncio.iscoroutine(found):
                found = await found
            if found:
                return found
            assert loop.time() < deadline, "timed out waiting"
            await asyncio.sleep(0.02)

    return _until


async def _entries(served: Served, session_id: str) -> list[dict[str, Any]]:
    """The chat's entries, once no run is going."""
    for _ in range(250):
        if not (await served.client.get("/api/runs")).json():
            break
        await asyncio.sleep(0.02)
    res = await served.client.get(f"/api/sessions/{session_id}")
    assert res.status_code == 200, res.text
    return list(res.json()["entries"])


async def _waiting(served: Served) -> bool:
    return await _status(served) == "waiting"


async def _status(served: Served) -> str:
    runs = (await served.client.get("/api/runs")).json()
    return str(runs[0]["status"]) if runs else ""


@pytest.fixture
def suspend_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    """An ask nobody answers suspends its run at once, not after a minute."""
    monkeypatch.setattr(default, "SUSPEND_AFTER", 0.3)


def _taken(bridge: Bridge) -> bool:
    return bridge._peers[PEER].inbox.empty()


RM = call("shell", {"command": "rm -rf build"})
CITIES = [{"label": "Paris"}, {"label": "Rome"}]

# ------------------------------------------------------------------- chats -


async def test_text_in_and_out(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    script.append(text("**hello** back"))
    assert bridge.chat_of(PEER) is None
    bridge.receive(PEER, "  hello  ")
    await until(lambda: chat_app.texts() == ["**hello** back"])
    said = chat_app.sent[-1]
    assert said == Text("**hello** back", markdown=True, final=True, ref=None)

    session_id = bridge.chat_of(PEER)
    assert session_id and bridge.peer_of(session_id) == PEER
    assert bridge.peer_of("another chat") is None and bridge.peer_of(None) is None
    entries = await _entries(served, session_id)
    assert [e["content"] for e in entries] == ["hello", "**hello** back"]
    # Typing while it worked, and an end to it.
    assert chat_app.typing[0] is True and chat_app.typing[-1] is False

    script.append(text("again"))
    bridge.receive(PEER, "more")
    await until(lambda: chat_app.texts()[-1] == "again")
    assert bridge.chat_of(PEER) == session_id  # the same chat goes on
    bridge.receive(PEER, "   ")
    await until(lambda: chat_app.notices() == ["empty"])


async def test_a_message_during_a_run_steers_it(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    gate = Gate(text("first answer"))
    script += [gate, text("answer to both")]
    bridge.receive(PEER, "one")
    await until(lambda: gate.reached)
    bridge.receive(PEER, "two")
    await until(lambda: _taken(bridge))
    await asyncio.sleep(0.2)  # the steer is queued in the run
    gate.open()
    await until(lambda: chat_app.texts() == ["first answer", "answer to both"])
    session_id = bridge.chat_of(PEER)
    await _entries(served, session_id)
    history = await served.client.get(
        "/api/runs/history", params={"session_id": session_id}
    )
    assert len(history.json()) == 1  # one run took both


async def test_a_message_that_finds_the_run_just_ended_starts_another(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    script.append(text("one"))
    bridge.receive(PEER, "first")
    await until(lambda: chat_app.texts() == ["one"])
    await _entries(served, bridge.chat_of(PEER))
    # The follower is still reading as the next message comes, its run over.
    peer = bridge._peers[PEER]
    peer.follower = asyncio.create_task(asyncio.sleep(0.2))
    script.append(text("two"))
    bridge.receive(PEER, "second")
    await until(lambda: chat_app.texts() == ["one", "two"])
    assert chat_app.notices() == []


async def test_new_keeps_the_mode_set_on_the_page(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    script += [text("one"), text("two")]
    bridge.receive(PEER, "first chat")
    await until(lambda: chat_app.texts() == ["one"])
    first = bridge.chat_of(PEER)
    await _entries(served, first)
    res = await served.client.patch(
        f"/api/sessions/{first}", json={"workspace_mode": "readonly"}
    )
    assert res.status_code == 200, res.text

    bridge.receive(PEER, "/New")
    await until(lambda: chat_app.notices() == ["new_chat"])
    bridge.receive(PEER, "second chat")
    await until(lambda: chat_app.texts()[-1] == "two")
    second = bridge.chat_of(PEER)
    assert second != first and bridge.peer_of(first) is None
    await _entries(served, second)
    made = (await served.client.get(f"/api/sessions/{second}")).json()
    was = (await served.client.get(f"/api/sessions/{first}")).json()
    assert made["workspace_mode"] == "readonly"
    assert made["workspace_root"] == was["workspace_root"]


async def test_new_chats_work_in_the_folder_set(
    connect: Any, chat_app: App, script: list[Any], until: Until, tmp_path: Path
) -> None:
    served, bridge = await connect()
    (tmp_path / "other").mkdir()
    res = await served.client.post(
        "/api/workspaces", json={"path": str(tmp_path / "other")}
    )
    assert res.status_code == 200, res.text
    folders = await bridge.folders()
    own = next(f for f in folders if f.kind == "default")
    other = next(f for f in folders if f.name == "other")
    assert bridge.folder is None
    with pytest.raises(UserError):  # only what the page offers
        await bridge.set_folder(str(tmp_path))
    await bridge.set_folder(other.root)
    assert bridge.folder == other.root

    async def root_of(session_id: str | None) -> str:
        await _entries(served, session_id)
        res = await served.client.get(f"/api/sessions/{session_id}")
        return str(res.json()["workspace_root"])

    script += [text("one"), text("two")]
    bridge.receive(PEER, "first chat")
    await until(lambda: chat_app.texts() == ["one"])
    first = bridge.chat_of(PEER)
    assert await root_of(first) == other.root
    # Back to the server's own: the next chat, not this one.
    await bridge.set_folder(own.root)
    assert bridge.folder is None
    assert await root_of(first) == other.root
    bridge.receive(PEER, "/new")
    bridge.receive(PEER, "second chat")
    await until(lambda: chat_app.texts() == ["one", "two"])
    assert await root_of(bridge.chat_of(PEER)) == own.root
    await bridge.set_folder(other.root)
    kept = json.loads((tmp_path / "data" / "bridge.json").read_text("utf-8"))
    assert kept["folder"] == other.root  # outlives a restart


async def test_stop(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    bridge.receive(PEER, "/stop")
    await until(lambda: chat_app.notices() == ["idle"])

    gate = Gate(text("never said"))
    script.append(gate)
    bridge.receive(PEER, "go")
    await until(lambda: gate.reached)
    bridge.receive(PEER, "/stop")
    await until(lambda: chat_app.notices() == ["idle", "stopped"])
    await until(lambda: _idle(served))
    gate.open()
    await asyncio.sleep(0.2)
    assert chat_app.texts() == []
    assert chat_app.sent[-1] == Notice("stopped", "Stopped.")


async def _idle(served: Served) -> bool:
    return not (await served.client.get("/api/runs")).json()


async def test_stop_closes_what_is_open(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    (served.workspace / "build").mkdir()
    script += [RM, text("never said")]
    bridge.receive(PEER, "clean up")
    await until(lambda: chat_app.cards())
    bridge.receive(PEER, "/stop")
    await until(lambda: chat_app.notices() == ["stopped"])
    closed = chat_app.cards("stopped")
    assert len(closed) == 1 and closed[0].ref == {"card": closed[0].id}
    assert bridge.asks(PEER) == []
    await until(lambda: _idle(served))
    assert (served.workspace / "build").exists()


async def test_a_run_error_is_said_and_the_bridge_goes_on(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    _, bridge = await connect()
    bridge.receive(PEER, "the script is empty")  # the model call fails
    await until(lambda: chat_app.notices() == ["error"])
    assert chat_app.sent[-1].text.startswith("Something went wrong: ")
    assert chat_app.sent[-1].detail
    script.append(text("fine now"))
    bridge.receive(PEER, "again")
    await until(lambda: chat_app.texts() == ["fine now"])


async def test_an_ask_left_by_new_can_still_be_answered(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    _, bridge = await connect()
    script.append(call("ask_human", {"question": "Which city?"}))
    bridge.receive(PEER, "book it")
    (card,) = await until(lambda: chat_app.cards())
    first = bridge.chat_of(PEER)
    bridge.receive(PEER, "/new")
    await until(lambda: chat_app.notices() == ["new_chat"])
    assert bridge.chat_of(PEER) != first
    assert [ask.id for ask in bridge.asks(PEER)] == [card.id]
    assert await bridge.answer(card.id, "Rome")


# -------------------------------------------------------------------- asks -


async def test_an_approval_is_decided_by_its_id(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    (served.workspace / "build").mkdir()
    script += [RM, text("removed")]
    bridge.receive(PEER, "clean up")
    (card,) = await until(lambda: chat_app.cards())
    assert (card.kind, card.title, card.detail) == (
        "approval",
        "shell",
        "command: rm -rf build",
    )
    assert card.hint == "" and not card.typed and len(card.id) == 8
    assert bridge.asks(PEER) == [replace(card, ref={"card": card.id})]
    await until(lambda: chat_app.typing[-1] is False)  # it waits on the person

    # Unanswered, it waits: a message meanwhile steers the run.
    bridge.receive(PEER, "wait, not yet")
    await until(lambda: _taken(bridge))
    assert await _status(served) == "blocked_on_approval"

    assert await bridge.decide(card.id, True) is True
    await until(lambda: chat_app.texts() == ["removed"])
    assert not (served.workspace / "build").exists()
    (closed,) = chat_app.cards("approved")
    assert closed.ref == {"card": card.id}  # what send returned for the card
    assert await bridge.decide(card.id, True) is False  # it is over
    assert await bridge.answer(card.id, "yes") is False
    assert bridge.asks(PEER) == []


async def test_an_approval_is_denied(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    (served.workspace / "build").mkdir()
    script += [RM, text("left alone")]
    bridge.receive(PEER, "clean up")
    (card,) = await until(lambda: chat_app.cards())
    assert await bridge.decide(card.id, False)
    await until(lambda: chat_app.texts() == ["left alone"])
    assert (served.workspace / "build").exists()
    assert len(chat_app.cards("denied")) == 1


async def test_an_approval_the_reviewer_gave_sends_no_card(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    async def review(request: Any, ctx: Any) -> str:
        return "allow"

    served, bridge = await connect(
        customize=lambda agent: agent.clone(approval_handler=review)
    )
    (served.workspace / "build").mkdir()
    script += [RM, text("removed")]
    bridge.receive(PEER, "clean up")
    await until(lambda: chat_app.texts() == ["removed"])
    assert not (served.workspace / "build").exists()
    # Nothing to answer, and nothing sent and taken back.
    assert [o for o in chat_app.sent if isinstance(o, Ask)] == []
    assert bridge.asks(PEER) == []


async def test_a_question_is_answered_by_an_option_or_the_next_reply(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    script += [
        call("ask_human", {"question": "Which city?",
                           "options": [{"label": "Paris"}, {"label": "Rome"}]}),
        text("Rome it is"),
        call("ask_human", {"question": "How many?"}, call_id="call_2"),
        text("three, then"),
    ]  # fmt: skip
    bridge.receive(PEER, "book it")
    (card,) = await until(lambda: chat_app.cards())
    assert (card.kind, card.title, card.options) == (
        "question",
        "Which city?",
        ("Paris", "Rome"),
    )
    assert card.hint == "Pick one, or reply with your own answer."
    assert await bridge.answer(card.id, card.options[1])
    await until(lambda: chat_app.texts() == ["Rome it is"])
    assert chat_app.cards("answered")[0].answer == "Rome"

    bridge.receive(PEER, "another")
    await until(lambda: len(chat_app.cards()) == 2)
    # Without `typed`, a number is an answer like any other.
    bridge.receive(PEER, "3")
    await until(lambda: chat_app.texts()[-1] == "three, then")
    assert chat_app.cards("answered")[1].answer == "3"
    entries = await _entries(served, bridge.chat_of(PEER))
    assert "3" not in [e["content"] for e in entries if e["role"] == "user"]


async def test_typed_replies(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect(typed=True)
    (served.workspace / "build").mkdir()
    script += [
        RM,
        call("ask_human", {"question": "Which city?", "options": CITIES}),
        call("ask_human", {"question": "How many?"}, call_id="call_3"),
        text("booked"),
    ]
    bridge.receive(PEER, "clean up and book")
    (card,) = await until(lambda: chat_app.cards())
    assert card.typed and card.hint == "Reply 1 to approve, 2 to deny."
    assert card.reason == "Deletes a directory tree."
    assert card.text == (
        "Needs your approval: shell\ncommand: rm -rf build\n"
        "Deletes a directory tree.\nReply 1 to approve, 2 to deny."
    )
    # Anything but 1 or 2 is a message for the chat; the approval still waits.
    bridge.receive(PEER, "hmm")
    await until(lambda: _taken(bridge))
    assert len(bridge.asks(PEER)) == 1
    bridge.receive(PEER, "1")
    await until(lambda: len(chat_app.cards()) == 2)
    assert not (served.workspace / "build").exists()

    question = chat_app.cards()[1]
    assert question.text == (
        "Which city?\n1. Paris\n2. Rome\nReply with a number, or with your own answer."
    )
    bridge.receive(PEER, "2")
    await until(lambda: len(chat_app.cards()) == 3)
    assert chat_app.cards("answered")[0].answer == "Rome"
    assert chat_app.cards()[2].text == "How many?\nReply with your answer."
    bridge.receive(PEER, "2")  # no options: the number is the answer
    await until(lambda: chat_app.texts() == ["booked"])
    assert chat_app.cards("answered")[1].answer == "2"
    entries = await _entries(served, bridge.chat_of(PEER))
    said = [e["content"] for e in entries if e["role"] == "user"]
    assert said == ["clean up and book", "hmm"]


async def test_a_typed_reply_to_a_stale_ask_is_a_message(
    suspend_soon: None, connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect(typed=True)
    script += [RM, text("left alone"), text("one what?")]
    bridge.receive(PEER, "clean up")
    (card,) = await until(lambda: chat_app.cards())
    await until(lambda: _waiting(served))
    # Answered on the page meanwhile, with nobody here to hear of it.
    res = await served.client.post(
        "/api/chat/approve",
        json={
            "session_id": bridge.chat_of(PEER),
            "call_id": "call_shell",
            "decision": "deny",
        },
    )
    assert res.status_code == 200 and res.json()["resumed"]
    # The page's answer resumed the run; the bridge shows the ask, so follows.
    await until(lambda: chat_app.texts() == ["left alone"])
    await until(lambda: chat_app.cards("denied"))
    await _entries(served, bridge.chat_of(PEER))
    bridge.receive(PEER, "1")
    await until(lambda: chat_app.texts() == ["left alone", "one what?"])


async def test_two_approvals_in_one_turn(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect(typed=True)
    for name in ("build", "dist"):
        (served.workspace / name).mkdir()
    script += [
        batch(("shell", {"command": "rm -rf build"}), ("shell", {"command": "rm -rf dist"})),
        text("both gone"),
    ]  # fmt: skip
    bridge.receive(PEER, "clean up")
    for n in (1, 2):  # the oldest first, whether they come together or in turn
        await until(lambda: bridge.asks(PEER))
        bridge.receive(PEER, "1")
        await until(lambda n=n: len(chat_app.cards("approved")) == n)
    await until(lambda: chat_app.texts() == ["both gone"])
    assert len(chat_app.cards("approved")) == 2
    assert not (served.workspace / "build").exists()
    assert not (served.workspace / "dist").exists()


async def test_an_approval_answered_after_its_run_suspended(
    suspend_soon: None, connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    (served.workspace / "build").mkdir()
    script += [replace(RM, content="On it."), text("removed")]
    bridge.receive(PEER, "clean up")
    (card,) = await until(lambda: chat_app.cards())
    await until(lambda: _waiting(served))
    assert await bridge.decide(card.id, True)  # resumes it; its answer arrives
    await until(lambda: chat_app.texts() == ["On it.", "removed"])
    assert not (served.workspace / "build").exists()
    await _entries(served, bridge.chat_of(PEER))
    assert chat_app.texts() == ["On it.", "removed"]  # the resumed run repeats none
    assert len(chat_app.cards()) == 1  # asked once


async def test_a_question_answered_after_its_run_suspended(
    suspend_soon: None, connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    script += [call("ask_human", {"question": "Which city?"}), text("Rome it is")]
    bridge.receive(PEER, "book it")
    await until(lambda: chat_app.cards())
    await until(lambda: _waiting(served))
    bridge.receive(PEER, "Rome")
    await until(lambda: chat_app.texts() == ["Rome it is"])
    assert len(chat_app.cards()) == 1


async def test_a_restart_keeps_the_chat_and_the_open_asks(
    suspend_soon: None, connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    (served.workspace / "build").mkdir()
    script += [RM, text("removed"), text("still here")]
    bridge.receive(PEER, "clean up")
    (card,) = await until(lambda: chat_app.cards())
    await until(lambda: _waiting(served))
    await until(lambda: bridge.asks(PEER)[0].ref)
    first = bridge.chat_of(PEER)

    served, again = await connect()
    await until(lambda: again.watching)
    assert again.chat_of(PEER) == first
    assert again.asks(PEER) == [replace(card, ref={"card": card.id})]
    assert await again.decide(card.id, True)
    await until(lambda: chat_app.texts() == ["removed"])
    assert chat_app.cards("approved")[0].ref == {"card": card.id}
    await _entries(served, first)
    again.receive(PEER, "you there?")
    await until(lambda: chat_app.texts() == ["removed", "still here"])
    assert again.chat_of(PEER) == first


async def test_a_message_that_lifts_a_limit_repeats_nothing(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    served.deps.max_turns = 2
    script += [
        replace(call("lookup", {"word": "a"}), content="one"),
        replace(call("lookup", {"word": "b"}), content="two"),
    ]
    bridge.receive(PEER, "look them up")
    await until(lambda: chat_app.notices() == ["error"])  # the limit
    script.append(text("three"))
    bridge.receive(PEER, "go on")  # continues the run the limit cut off
    await until(lambda: chat_app.texts()[-1:] == ["three"])
    assert chat_app.texts() == ["one", "two", "three"]


async def test_a_message_after_a_restart_mid_run_repeats_nothing(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    gate = Gate(text("two"))
    script += [replace(call("lookup", {"word": "a"}), content="one"), gate]
    bridge.receive(PEER, "look it up")
    await until(lambda: chat_app.texts() == ["one"] and gate.reached)

    served, again = await connect()  # the run is cut off, and kept
    gate.open()
    again.receive(PEER, "go on")
    await until(lambda: chat_app.texts()[-1:] == ["two"])
    assert chat_app.texts() == ["one", "two"]


async def test_an_approval_answered_after_a_restart_repeats_nothing(
    suspend_soon: None, connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    (served.workspace / "build").mkdir()
    script += [replace(RM, content="On it."), text("removed")]
    bridge.receive(PEER, "clean up")
    (card,) = await until(lambda: chat_app.cards())
    await until(lambda: _waiting(served))
    await until(lambda: bridge.asks(PEER)[0].ref)

    served, again = await connect()
    await until(lambda: again.watching)
    assert await again.decide(card.id, True)
    await until(lambda: chat_app.texts()[-1:] == ["removed"])
    assert chat_app.texts() == ["On it.", "removed"]


async def test_an_ask_nothing_waits_on_is_closed_at_the_next_start(
    suspend_soon: None, connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    script.append(RM)
    bridge.receive(PEER, "clean up")
    await until(lambda: chat_app.cards())
    await until(lambda: _waiting(served))
    session_id = bridge.chat_of(PEER)

    served, again = await connect(enter=False)
    await served.client.post("/api/chat/cancel", params={"session_id": session_id})
    await until(lambda: _idle(served))
    async with again:
        await until(lambda: chat_app.cards("gone"))
        assert again.asks(PEER) == []


# ---------------------------------------------------- runs lovia starts itself -


async def _schedule(served: Served, session_id: str) -> str:
    made = await served.client.post(
        "/api/schedules",
        json={
            "input": "daily report",
            "session_id": session_id,
            "trigger_kind": "every",
            "trigger_expr": "3600",
        },
    )
    assert made.status_code < 300, made.text
    return str(made.json()["id"])


async def _fire(served: Served, schedule_id: str) -> None:
    fired = await served.client.post(f"/api/schedules/{schedule_id}/run")
    assert fired.status_code < 300, fired.text


async def test_a_run_lovia_starts_itself_reaches_the_app(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    script.append(text("No news."))
    bridge.receive(PEER, "hi")
    await until(lambda: chat_app.texts() == ["No news."])
    session_id = bridge.chat_of(PEER)
    await _entries(served, session_id)
    await until(lambda: bridge.watching)

    schedule_id = await _schedule(served, session_id)
    # The same words as the answer before: another answer all the same.
    for n in (2, 3):
        script.append(text("No news."))
        await _fire(served, schedule_id)
        await until(lambda n=n: chat_app.texts() == ["No news."] * n)
        await _entries(served, session_id)


async def test_a_run_started_while_nobody_listened_is_found(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    script.append(text("one"))
    bridge.receive(PEER, "hi")
    await until(lambda: chat_app.texts() == ["one"])
    session_id = bridge.chat_of(PEER)
    await _entries(served, session_id)
    schedule_id = await _schedule(served, session_id)

    # The bridge is away (a restart of its own, a dropped events stream).
    served, again = await connect(enter=False)
    gate = Gate(text("the report"))
    script.append(gate)
    await _fire(served, schedule_id)
    await until(lambda: gate.reached)
    async with again:
        await until(lambda: again.watching)
        gate.open()
        await until(lambda: chat_app.texts() == ["one", "the report"])


async def test_a_run_that_ended_before_the_reconnect_is_read_from_the_chat(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect()
    script += [text("No news."), text("No news.")]
    bridge.receive(PEER, "hi")
    await until(lambda: chat_app.texts() == ["No news."])
    session_id = bridge.chat_of(PEER)
    await _entries(served, session_id)
    res = await served.client.post(
        "/api/chat", json={"session_id": session_id, "message": "and now?"}
    )
    assert res.status_code == 200, res.text
    # Heard of only now, as another run than the one followed before.
    bridge._heard(session_id, "run-2")
    await until(lambda: chat_app.texts() == ["No news.", "No news."])


async def test_a_dropped_events_stream_reconnects_and_reads_the_runs_again(
    monkeypatch: pytest.MonkeyPatch, connect: Any, until: Until
) -> None:
    served, bridge = await connect()
    await until(lambda: bridge.watching)
    real, reads = bridge._reconcile, []

    async def counted() -> None:
        reads.append(bridge.watching)
        await real()

    monkeypatch.setattr(bridge, "_reconcile", counted)
    # The server lets a reader that fell behind go: the bridge comes back
    # and, nothing being replayed, reads the runs once more.
    for sub in list(served.deps.bus._subs):
        served.deps.bus._drop(sub)
    await until(lambda: reads)
    assert reads == [True] and bridge.watching


# ------------------------------------------------------------- the stream -


@pytest.mark.parametrize("partials", [False, True])
async def test_a_dropped_reader_reconnects_and_says_nothing_twice(
    monkeypatch: pytest.MonkeyPatch,
    connect: Any,
    chat_app: App,
    script: list[Any],
    until: Until,
    partials: bool,
) -> None:
    served, bridge = await connect(partials=partials)
    real, streams = bridge_module._sse, []

    async def dropping(response: httpx.Response) -> AsyncIterator[Any]:
        if response.url.path.startswith("/api/chat/"):
            streams.append(str(response.url.path))
        async for event, data in real(response):
            yield event, data
            if len(streams) == 1 and event == "model_call_completed":
                return  # the server let this reader go; the run goes on

    monkeypatch.setattr(bridge_module, "_sse", dropping)
    first, second = Gate(text("first answer")), Gate(text("second answer"))
    script += [first, second]
    bridge.receive(PEER, "one")
    await until(lambda: first.reached)
    bridge.receive(PEER, "two")
    await until(lambda: _taken(bridge))
    await asyncio.sleep(0.2)
    first.open()
    await until(lambda: second.reached)
    await until(lambda: len(streams) == 2)
    second.open()
    await until(lambda: chat_app.texts() == ["first answer", "second answer"])
    assert streams == ["/api/chat/stream", "/api/chat/reconnect"]
    await _entries(served, bridge.chat_of(PEER))
    assert chat_app.texts() == ["first answer", "second answer"]


def test_catching_up_goes_by_position(tmp_path: Path, chat_app: App) -> None:
    bridge = Bridge(httpx.AsyncClient(), tmp_path, chat_app.send)
    peer, run = bridge_module._Peer(PEER), bridge_module._Run("s")

    def told() -> list[str]:
        out = [item.text for item in peer.outbox]  # type: ignore[union-attr]
        peer.outbox.clear()
        return out

    def say(content: str, **more: Any) -> dict[str, Any]:
        return {"role": "assistant", "content": content, **more}

    ask = {"role": "user", "content": "q"}
    ok = bridge_module._said("ok")
    peer.told = [ok]
    # The tail still starts with what was told: only the rest is new, the
    # same words included.
    bridge._catch_up(peer, run, [say("old"), ask, say("ok"), say("ok"), say("")])
    assert told() == ["ok"] and peer.told == [ok, ok]
    # Another user message since: all of its tail is new.
    bridge._catch_up(peer, run, [ask, say("ok"), say("ok"), ask, say("ok")])
    assert told() == ["ok"] and peer.told == [ok]
    bridge._catch_up(peer, run, [ask, say("ok")])
    assert told() == []

    answers_only = Bridge(httpx.AsyncClient(), tmp_path, chat_app.send, interim=False)
    peer.told = []
    answers_only._catch_up(
        peer, run, [ask, say("looking", tool_calls=[{"id": "c"}]), say("found")]
    )
    assert told() == ["found"]
    assert peer.told == [bridge_module._said("looking"), bridge_module._said("found")]


async def test_a_tools_direct_output_is_not_markdown(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    _, bridge = await connect()
    script.append(replace(call("clause", {"n": 7}), content="Let me look."))
    bridge.receive(PEER, "clause 7?")
    await until(lambda: len(chat_app.texts()) == 2)
    assert chat_app.sent[-2:] == [
        Text("Let me look."),
        Text("**Clause 7** as written", markdown=False),
    ]


async def test_answers_only(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    served, bridge = await connect(interim=False)
    script += [
        replace(call("lookup", {"word": "quokka"}), content="Let me look."),
        text("A small wallaby."),
    ]
    bridge.receive(PEER, "quokka?")
    await until(lambda: chat_app.texts() == ["A small wallaby."])
    await _entries(served, bridge.chat_of(PEER))
    assert chat_app.texts() == ["A small wallaby."]


async def test_partials_grow_one_message_and_a_slow_app_gets_fewer(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    _, bridge = await connect(partials=True)
    answer = "a fairly long answer that arrives a few characters at a time"
    script.append(Trickle(text(answer)))
    chat_app.delay = 0.15
    bridge.receive(PEER, "go on")
    await until(lambda: chat_app.texts() == [answer])
    said = [o for o in chat_app.sent if isinstance(o, Text)]
    partials = said[:-1]
    assert partials and all(not p.final for p in partials)
    assert len(partials) < len(answer) / 3 / 2  # newer text replaced what waited
    assert all(answer.startswith(p.text) for p in partials)
    assert [len(p.text) for p in partials] == sorted({len(p.text) for p in partials})
    # One message: each carries what send returned for the one before.
    assert partials[0].ref is None
    assert [p.ref for p in said[1:]] == ["message-1"] * (len(said) - 1)

    with pytest.raises(UserError, match="interim"):
        Bridge(
            httpx.AsyncClient(), Path("."), chat_app.send, partials=True, interim=False
        )


# ------------------------------------------------------------------- files -


async def test_files_arrive_as_attachments(
    monkeypatch: pytest.MonkeyPatch,
    connect: Any,
    chat_app: App,
    script: list[Any],
    until: Until,
) -> None:
    served, bridge = await connect()

    async def png() -> bytes:
        return PNG

    async def lost() -> bytes:
        raise OSError("gone from the app's servers")

    script.append(text("a pixel"))
    bridge.receive(
        PEER, "what is this?", [File("dot.png", png), File("lost.pdf", lost)]
    )
    await until(lambda: chat_app.texts() == ["a pixel"])
    assert chat_app.sent[0] == Notice(
        "file_unread", "Could not fetch the file: lost.pdf", "lost.pdf"
    )
    session_id = bridge.chat_of(PEER)
    first = (await _entries(served, session_id))[0]
    assert "what is this?" in json.dumps(first["content"])
    stored = await served.client.get(
        f"/api/sessions/{session_id}/attachments/dot.png", params={"download": 1}
    )
    assert stored.content == PNG

    # A file alone is a message too; one the server refuses is said.
    script.append(text("another pixel"))
    bridge.receive(PEER, files=[File("photo", png)])  # its format is in its bytes
    await until(lambda: chat_app.texts()[-1] == "another pixel")
    stored = await served.client.get(
        f"/api/sessions/{session_id}/attachments/photo.png", params={"download": 1}
    )
    assert stored.content == PNG
    monkeypatch.setenv("LOVIA_UPLOAD_ALLOWED_EXT", "txt")
    bridge.receive(PEER, files=[File("dot.png", png)])
    await until(lambda: chat_app.notices()[-1] == "file_unsupported")
    assert len(chat_app.texts()) == 2  # nothing to send: no run


async def test_voice_is_transcribed_or_attached(
    monkeypatch: pytest.MonkeyPatch,
    connect: Any,
    chat_app: App,
    script: list[Any],
    until: Until,
) -> None:
    served, bridge = await connect()

    async def ogg() -> bytes:
        return b"OggS fake voice"

    note = File("voice.ogg", ogg, "audio/ogg", voice=4.0)
    # No transcription configured: the note is a file.
    script.append(text("a file"))
    bridge.receive(PEER, files=[note])
    await until(lambda: chat_app.texts() == ["a file"])
    session_id = bridge.chat_of(PEER)
    await _entries(served, session_id)
    stored = await served.client.get(
        f"/api/sessions/{session_id}/attachments/voice.ogg", params={"download": 1}
    )
    assert stored.content == b"OggS fake voice"

    heard: list[Any] = []

    async def engine(request: Any) -> str:
        heard.append((request.audio, request.media_type))
        return "remind me at noon"

    monkeypatch.setattr(
        "lovia.web.config.runtime.openai_transcriber", lambda **kw: engine
    )
    res = await served.client.put(
        "/api/config/voice", json={"base_url": "https://stt.example/v1", "model": "m"}
    )
    assert res.status_code == 200, res.text
    script.append(text("will do"))
    bridge.receive(PEER, "also:", [note])
    await until(lambda: chat_app.texts()[-1] == "will do")
    assert heard == [(b"OggS fake voice", "audio/ogg")]
    said = (await _entries(served, session_id))[2]
    assert said["content"] == "also:\nremind me at noon"


# ----------------------------------------------------- the app's own sends -


async def test_post_goes_in_order_and_a_failing_send_stops_nothing(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    _, bridge = await connect()
    script.append(text("one"))
    chat_app.delay = 0.1
    bridge.receive(PEER, "hi")
    await until(lambda: bridge._peers[PEER].outbox)
    assert await bridge.post(PEER, {"photo": "cat.jpg"}) is None
    assert chat_app.sent == [Text("one"), {"photo": "cat.jpg"}]

    chat_app.fail = True
    with pytest.raises(RuntimeError, match="away"):
        await bridge.post(PEER, "lost")
    script.append(text("never arrives"))
    bridge.receive(PEER, "hello?")
    await until(lambda: not script)
    await asyncio.sleep(0.3)
    chat_app.fail = False
    script.append(text("two"))
    bridge.receive(PEER, "and now?")
    await until(lambda: chat_app.texts() == ["one", "two"])


async def test_forget(
    connect: Any, chat_app: App, script: list[Any], until: Until, tmp_path: Path
) -> None:
    served, bridge = await connect()
    (served.workspace / "build").mkdir()
    script.append(RM)
    bridge.receive(PEER, "clean up")
    await until(lambda: bridge.asks(PEER))
    first = bridge.chat_of(PEER)
    await bridge.forget()
    assert bridge.chat_of(PEER) is None and bridge.asks(PEER) == []
    kept = json.loads((tmp_path / "data" / "bridge.json").read_text("utf-8"))
    assert kept == {"chats": {}, "carried": {}, "asks": {}, "folder": None, "told": {}}
    assert (tmp_path / "data" / "bridge.json").stat().st_mode & 0o777 == 0o600
    await served.client.post("/api/chat/cancel", params={"session_id": first})

    script.append(text("a new start"))
    bridge.receive(PEER, "hi")
    await until(lambda: chat_app.texts() == ["a new start"])
    assert bridge.chat_of(PEER) != first


# ------------------------------------------- the documented send-file recipe -


async def test_the_send_file_recipe(
    connect: Any, chat_app: App, script: list[Any], until: Until
) -> None:
    """The recipe of docs/en/web-bridges.md: a tool that posts a file, and a
    plugin that offers it only in the app's chats."""
    holder: list[Bridge] = []

    @dataclass(frozen=True)
    class Photo:
        name: str
        data: bytes
        caption: str

    @tool(
        description="Send a file to the user in the chat app.",
        permission=path_permission("read"),
    )
    async def send_chat_file(
        ctx: RunContext[Any],
        path: Annotated[str, "Workspace-relative or absolute path of the file."],
        caption: Annotated[str, "A line of text shown with the file."] = "",
    ) -> str:
        peer = holder[0].peer_of(ctx.session_id)
        if peer is None:
            raise ToolError("this chat did not come from the chat app")
        if ctx.workspace is None:
            raise ToolError("this run has no workspace to read the file with")
        file = await ctx.workspace.read_bytes(path, max_bytes=20 * 1024 * 1024)
        name = Path(file.path).name or "file"
        try:
            await holder[0].post(peer, Photo(name, file.data, caption))
        except Exception as exc:
            raise ToolError(f"the chat app did not take the file: {exc}") from exc
        return f"Sent {name}."

    @dataclass(frozen=True)
    class OnChatApp:
        name: str = "chat-app"

        async def setup(self, ctx: RunContext[Any]) -> PluginInstance:
            if holder[0].peer_of(ctx.session_id) is None:
                return PluginInstance()
            return PluginInstance(
                tools=[send_chat_file], instructions="## This chat is on Chat App"
            )

    def customize(agent: Agent[Any]) -> Agent[Any]:
        return agent.clone(plugins=[*agent.plugins, OnChatApp()])

    served, bridge = await connect(customize)
    holder.append(bridge)
    (served.workspace / "notes.txt").write_text("remember the milk", "utf-8")
    script += [
        replace(
            call("send_chat_file", {"path": "notes.txt", "caption": "your notes"}),
            content="Here it comes.",
        ),
        text("Sent."),
    ]
    bridge.receive(PEER, "send me my notes")
    await until(lambda: chat_app.texts() == ["Here it comes.", "Sent."])
    assert chat_app.sent == [
        Text("Here it comes."),
        Photo("notes.txt", b"remember the milk", "your notes"),
        Text("Sent."),
    ]

    # A chat of the page's own has neither the note nor the tool.
    script.append(call("send_chat_file", {"path": "notes.txt"}))
    script.append(text("no such tool here"))
    res = await served.client.post("/api/chat", json={"message": "send it"})
    assert res.json()["output"] == "no such tool here"
    assert len(chat_app.sent) == 3


# ---------------------------------------------------- a whole bridge, small -


def _acme_bridge(api: httpx.AsyncClient, data: Path, acme: httpx.AsyncClient) -> Any:
    """A bridge for an app that POSTs each message to a webhook and takes
    replies on a REST call: no editing, no buttons. The guide's example."""

    async def say(peer: str, words: str) -> None:
        (
            await acme.post("/messages", json={"to": peer, "text": words})
        ).raise_for_status()

    async def send(peer: str, out: object) -> None:
        match out:
            case Text(text=words) | Notice(text=words):
                await say(peer, words)
            case Ask(outcome=None):
                await say(peer, out.text)

    bridge = Bridge(api, data, send, typed=True, interim=False)
    router = APIRouter()

    async def fetch(url: str) -> bytes:
        return (await acme.get(url)).content

    @router.post("/hook")
    async def hook(request: Request) -> dict[str, bool]:
        event = await request.json()
        if event["from"] not in ALLOWED:
            return {"ok": False}
        files = [
            File(f["name"], lambda u=f["url"]: fetch(u))
            for f in event.get("files") or []
        ]
        bridge.receive(str(event["from"]), str(event.get("text") or ""), files)
        return {"ok": True}

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with bridge:
            yield

    return router, lifespan


ALLOWED = {PEER}


async def test_a_whole_bridge_in_forty_lines(
    web: Any, script: list[Any], until: Until, tmp_path: Path
) -> None:
    served = await web()
    (served.workspace / "build").mkdir()
    got: list[str] = []

    def acme_api(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/messages":
            got.append(json.loads(request.content)["text"])
            return httpx.Response(200, json={})
        return httpx.Response(200, content=PNG)

    acme = httpx.AsyncClient(
        base_url="https://api.acme.example", transport=httpx.MockTransport(acme_api)
    )
    router, lifespan = _acme_bridge(served.client, tmp_path / "acme", acme)
    app = FastAPI()
    app.include_router(router)
    hooks = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://acme.test"
    )

    async def says(who: str, words: str, **more: Any) -> None:
        res = await hooks.post("/hook", json={"from": who, "text": words, **more})
        assert res.status_code == 200

    script += [
        RM,
        call("ask_human", {"question": "Which city?", "options": CITIES}),
        text("Rome it is"),
        text("a pixel"),
    ]
    async with lifespan(app), acme, hooks:
        await says("mallory", "let me in")
        await says(PEER, "clean up, then book")
        await until(lambda: len(got) == 1)
        assert got[0].endswith("Reply 1 to approve, 2 to deny.")
        await says(PEER, "1")
        await until(lambda: len(got) == 2)
        assert got[1].startswith("Which city?\n1. Paris\n2. Rome\n")
        await says(PEER, "2")
        await until(lambda: got[2:] == ["Rome it is"])
        assert not (served.workspace / "build").exists()

        files = [{"name": "dot.png", "url": "/files/1"}]
        await says(PEER, "and this?", files=files)
        await until(lambda: got[3:] == ["a pixel"])
        await says(PEER, "/new")
        await until(lambda: got[4:] == ["Started a new chat."])


# -------------------------------------------------------------------- words -


def test_an_ask_says_how_to_reply() -> None:
    approval = Ask(
        "a1b2c3d4", "approval", "shell", "command: ls", "outside the project"
    )
    assert approval.hint == ""
    assert (
        approval.text == "Needs your approval: shell\ncommand: ls\noutside the project"
    )
    question = Ask("a1b2c3d4", "question", "Which?", options=("a", "b"))
    assert question.text == "Which?\nPick one, or reply with your own answer."
    assert replace(question, options=()).text == "Which?\nReply with your answer."
    # A question with no words: the title stays empty for the app to fill.
    wordless = Ask("a1b2c3d4", "question", "")
    assert wordless.text == "The assistant has a question.\nReply with your answer."
