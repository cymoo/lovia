"""A subagent's task chat is read-only for a person: no message, steer,
attachment or rewind goes in, while its cards and its stop work as in any
chat. And the background commands a task started end with it."""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, Mailbox, tool  # noqa: E402
from lovia.reliability import RetryPolicy  # noqa: E402
from lovia.transcript import InputEntry  # noqa: E402
from lovia.web import create_app, processes  # noqa: E402
from lovia.web.process_logs import read_record  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402
from lovia.workspace import Workspace  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_interrupted_runs import _Flaky, _gateway_down  # noqa: E402
from .test_process_wake import _exited  # noqa: E402
from .test_processes import _until, _world  # noqa: E402
from .test_processes import CHAT as WORLD_CHAT  # noqa: E402
from .test_supervisor import _client, _wait_run  # noqa: E402

PARENT = uuid.UUID(int=1).hex
TASK = uuid.UUID(int=2).hex
REFUSED = (409, "task_chat_read_only")


def _agent(provider: ScriptedProvider, root: Path | None = None) -> Agent[Any]:
    @tool(permission="ask")
    async def push() -> str:
        """Push to the remote."""
        return "pushed"

    @tool
    async def hold() -> str:
        """Wait until the test lets go."""
        _HOLDING.set()
        await _RELEASE.wait()
        return "held"

    workspace = None
    if root is not None:
        root.mkdir(exist_ok=True)
        workspace = Workspace.local(str(root), mode="trusted")
    return Agent(name="bot", model=provider, tools=[push, hold], workspace=workspace)


_RELEASE = asyncio.Event()
_HOLDING = asyncio.Event()


@pytest.fixture(autouse=True)
def _fresh_release() -> None:
    global _RELEASE, _HOLDING
    _RELEASE, _HOLDING = asyncio.Event(), asyncio.Event()


async def _start_task(app: Any, agent: Agent[Any], sid: str = TASK) -> Any:
    """Start ``agent`` in a task chat of ``PARENT``, as run_child does."""
    store = app.state.deps.store
    await store.upsert(PARENT, agent="bot", title="parent")
    await store.upsert(sid, agent="bot", title="task", parent_id=PARENT)
    return await app.state.deps.supervisor.start(
        session_id=sid,
        agent=agent,
        input="go",
        is_new=False,
        title_message=None,
        autostart=True,
        source=f"subagent:{sid}",
        mailbox=Mailbox(),
    )


def _error(res: Any) -> tuple[int, str]:
    return res.status_code, res.json()["detail"]["code"]


# ---------------------------------------------------------------- refusals -


async def test_a_finished_task_chat_takes_nothing_from_a_person(tmp_path) -> None:
    provider = ScriptedProvider([text("report")])
    agent = _agent(provider, tmp_path / "ws")
    store = ChatStore.sqlite(tmp_path / "data" / "chat.db")
    app = create_app(agent, store=store, titles=False)
    async with _client(app) as ac:
        await _start_task(app, agent)
        await _wait_run(ac, TASK, gone=True)
        before = await store.session.load(TASK)
        runs = (await ac.get("/api/runs/history", params={"session_id": TASK})).json()

        body = {"message": "one more thing", "session_id": TASK}
        for path in ("/api/chat", "/api/chat/stream"):
            res = await ac.post(path, json=body)
            assert _error(res) == REFUSED
            assert "spawned" in res.json()["detail"]["hint"]
        rewind = await ac.post(f"/api/sessions/{TASK}/rewind", json={"user_turn": 0})
        assert _error(rewind) == REFUSED
        upload = await ac.post(
            f"/api/sessions/{TASK}/attachments", files={"file": ("a.txt", b"data")}
        )
        assert _error(upload) == REFUSED

        assert await store.session.load(TASK) == before  # nothing cut, nothing added
        after = (await ac.get("/api/runs/history", params={"session_id": TASK})).json()
        assert after == runs and len(provider.calls) == 1
    folder = await store.attachment_folder(TASK)
    assert folder is None or not folder.exists()


async def test_a_live_task_run_takes_no_steer() -> None:
    provider = ScriptedProvider([call("hold", {}), text("report")])
    agent = _agent(provider)
    app = create_app(agent, store=ChatStore.in_memory(), titles=False)
    async with _client(app) as ac:
        ctrl = await _start_task(app, agent)
        await _wait_run(ac, TASK, status="running")
        body = {"message": "hurry", "session_id": TASK}
        assert _error(await ac.post("/api/chat/inject", json=body)) == REFUSED
        assert _error(await ac.post("/api/chat/stream", json=body)) == REFUSED
        assert _error(await ac.post("/api/chat", json=body)) == REFUSED
        assert ctrl.mailbox.pending() == []
        _RELEASE.set()
        await _wait_run(ac, TASK, gone=True)
    entries = await app.state.deps.session.load(TASK)
    assert [e.content for e in entries if isinstance(e, InputEntry)] == ["go"]


# ------------------------------------------------ a run cut off in a task -


@pytest.mark.parametrize("how", ["a failure", "shutdown"])
async def test_a_cut_off_task_run_keeps_no_checkpoint(how: str) -> None:
    # Nobody could continue it there: the chat keeps what it did instead.
    provider = _Flaky([call("hold", {}, call_id="h1"), _gateway_down()])
    agent = _agent(provider)
    store = ChatStore.in_memory()
    app = create_app(
        agent, store=store, titles=False, retry=RetryPolicy(max_attempts=1)
    )
    async with _client(app) as ac:
        ctrl = await _start_task(app, agent)
        if how == "shutdown":
            await asyncio.wait_for(_HOLDING.wait(), timeout=5)
            down = asyncio.create_task(app.state.deps.supervisor.shutdown())
            await asyncio.sleep(0)
        _RELEASE.set()
        await asyncio.wait_for(ctrl.task, timeout=5)
        if how == "shutdown":
            await down
        assert await store.get_active_run_id(TASK) is None
        entries = await store.session.load(TASK)
        assert [e.content for e in entries if isinstance(e, InputEntry)] == ["go"]
        assert any(getattr(e, "call_id", None) == "h1" for e in entries)
        detail = (await ac.get(f"/api/sessions/{TASK}")).json()
        assert detail["waiting"] is None and detail["active_run_id"] is None
    last = (await store.latest_runs([TASK]))[TASK]
    assert last.status == ("failed" if how == "a failure" else "interrupted")


async def test_a_follow_up_goes_on_from_a_cut_off_task() -> None:
    from lovia import Subagents
    from lovia.transcript import ToolResultEntry

    @tool
    async def step() -> str:
        """Take a step."""
        return "stepped"

    child = Agent(
        name="researcher",
        tools=[step],
        model=ScriptedProvider([call("step", {}), text("all of it")]),
    )
    provider = ScriptedProvider(
        [
            call("spawn_subagent", {"prompt": "dig"}),
            text("started"),
            # Woken by the report of the cut-off run:
            call("send_to_subagent", {"id": "t1", "message": "go on"}, call_id="s1"),
            text("asked"),
            text("thanks"),  # woken by the second report
        ]
    )
    agent = Agent(name="bot", model=provider, plugins=[Subagents(child, max_turns=1)])
    app = create_app(agent, store=ChatStore.in_memory(), titles=False)
    deps = app.state.deps
    await deps.store.upsert(PARENT, agent="bot", title="chat")
    await deps.supervisor.start(
        session_id=PARENT,
        agent=agent,
        input="go",
        is_new=False,
        title_message=None,
        autostart=True,
        source="user",
    )

    async def reports() -> list[str]:
        return [
            str(e.content)
            for e in await deps.session.load(PARENT)
            if isinstance(e, InputEntry) and e.origin == "subagent"
        ]

    async def both() -> bool:
        return len(await reports()) == 2 and deps.supervisor.get(PARENT) is None

    await asyncio.wait_for(_poll_until(both), timeout=10)
    cut, done = await reports()
    assert cut.startswith("[subagent t1: failed]")
    assert "send_to_subagent continues it" in cut
    assert done.startswith("[subagent t1: done]") and done.endswith("all of it")
    sent = [
        e.output
        for e in await deps.session.load(PARENT)
        if isinstance(e, ToolResultEntry) and e.call_id == "s1"
    ]
    assert sent and sent[0].startswith("Subagent t1 continues with your message,")
    (task,) = await deps.store.list_children(PARENT)
    assert await deps.store.get_active_run_id(task.id) is None


async def _poll_until(check: Any) -> None:
    while not await check():
        await asyncio.sleep(0.02)


# ------------------------------------------------------ what still works -


async def test_a_tasks_card_is_answered_in_its_chat() -> None:
    provider = ScriptedProvider([call("push", {}, call_id="c1"), text("report")])
    agent = _agent(provider)
    app = create_app(
        agent, store=ChatStore.in_memory(), titles=False, suspend_after=0.2
    )
    async with _client(app) as ac:
        await _start_task(app, agent)
        await _wait_run(ac, TASK, status="waiting")
        res = await ac.post(
            "/api/chat/approve",
            json={"session_id": TASK, "call_id": "c1", "decision": "approve"},
        )
        assert res.json()["resumed"] is True
        await _wait_run(ac, TASK, gone=True)
    last = (await app.state.deps.store.latest_runs([TASK]))[TASK]
    assert last.status == "completed"


async def test_a_tasks_question_is_answered_in_its_chat() -> None:
    from lovia.tools import HumanChannel, ask_human

    channel = HumanChannel()
    provider = ScriptedProvider(
        [call("ask_human", {"question": "Which?"}, call_id="q1"), text("report")]
    )
    agent = Agent(name="bot", model=provider, tools=[ask_human(channel)])
    app = create_app(
        agent,
        store=ChatStore.in_memory(),
        titles=False,
        question_channel=channel,
        suspend_after=0.2,
    )
    async with app.router.lifespan_context(app), _client(app) as ac:
        await _start_task(app, agent)
        await _wait_run(ac, TASK, status="waiting")
        res = await ac.post(
            "/api/chat/answer", json={"session_id": TASK, "answer": "main"}
        )
        assert res.json() == {"ok": True, "resumed": True}
        await _wait_run(ac, TASK, gone=True)
    last = (await app.state.deps.store.latest_runs([TASK]))[TASK]
    assert last.status == "completed"


async def test_a_live_task_run_is_stopped_in_its_chat() -> None:
    provider = ScriptedProvider([call("hold", {}), text("report")])
    agent = _agent(provider)
    app = create_app(agent, store=ChatStore.in_memory(), titles=False)
    async with _client(app) as ac:
        ctrl = await _start_task(app, agent)
        await _wait_run(ac, TASK, status="running")
        res = await ac.post("/api/chat/cancel", params={"session_id": TASK})
        assert res.json() == {"ok": True}
        _RELEASE.set()
        await asyncio.wait_for(ctrl.task, timeout=5)
    last = (await app.state.deps.store.latest_runs([TASK]))[TASK]
    assert last.status == "cancelled"


# ------------------------------------------- a task's background commands -

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
_SERVE = call("shell", {"command": "echo up; sleep 30", "background": True})


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(processes, "_EVERY", 0.05)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def notify_chat(deps, sid, text, *, origin, source):  # type: ignore[no-untyped-def]
        calls.append(source)

    monkeypatch.setattr(processes, "notify_chat", notify_chat)
    return calls


def _served(tmp_path: Path, provider: ScriptedProvider, **kw: Any) -> tuple[Any, Any]:
    agent = _agent(provider, tmp_path / "ws")
    store = ChatStore.sqlite(tmp_path / "data" / "chat.db")
    return create_app(agent, store=store, titles=False, **kw), agent


async def _commands(ac: Any, sid: str) -> list[tuple[str, str | None]]:
    rows = (await ac.get(f"/api/sessions/{sid}/processes")).json()
    return [(r["status"], r["ended_by"]) for r in rows]


@posix
async def test_a_finished_tasks_commands_are_stopped_and_wake_nobody(
    tmp_path, quick, sent
) -> None:
    app, agent = _served(tmp_path, ScriptedProvider([_SERVE, text("report")]))
    deps = app.state.deps
    async with app.router.lifespan_context(app), _client(app) as ac:
        ctrl = await _start_task(app, agent)
        await asyncio.wait_for(ctrl.task, timeout=10)
        # Stopped by the time the run is over: before its report goes out.
        assert await _commands(ac, TASK) == [("killed", "task_end")]
        assert deps.processes.running(TASK) == 0
        # The session stays for a follow-up, and the record for the panel.
        assert deps.workspaces.get(TASK) is not None
        (row,) = (await ac.get(f"/api/sessions/{TASK}/processes")).json()
        folder = deps.store.process_log_folder(TASK)
        await _until(lambda: read_record(folder, row["process_id"]))
        record, output = read_record(folder, row["process_id"])
        assert (record.ended_by, output) == ("task_end", "up\n")
        await asyncio.sleep(0.3)  # several more looks
        assert sent == []
        for sid in (TASK, PARENT):
            entries = await deps.session.load(sid)
            assert not any(
                isinstance(e, InputEntry) and e.origin == "process" for e in entries
            )
        runs = (await ac.get("/api/runs/history")).json()
        assert [r["source"] for r in runs] == [f"subagent:{TASK}"]


@posix
async def test_a_command_that_exits_as_it_is_stopped_wakes_nobody(
    tmp_path, quick, sent
) -> None:
    async with _world(tmp_path) as w:
        session = await w.session()
        pid = await w.spawn("sleep 0.3; exit 3")
        await _until(lambda: w.deps.processes.running(WORLD_CHAT) == 1)
        real = session.stop_process

        async def too_late(process_id: str):
            await _exited(session, process_id)  # it got there first
            return await real(process_id)

        session.stop_process = too_late  # type: ignore[method-assign]
        await w.deps.processes.stop_running(WORLD_CHAT)
        await _until(lambda: read_record(w.folder, pid))
        record = w.record(pid)[0]
        assert (record.status, record.exit_code, record.ended_by) == (
            "exited",
            3,
            "exit",
        )
        await asyncio.sleep(0.2)
        assert sent == []


@posix
async def test_a_task_waiting_on_a_card_keeps_its_commands(tmp_path, quick) -> None:
    provider = ScriptedProvider([_SERVE, call("push", {}, call_id="c1"), text("ok")])
    app, agent = _served(tmp_path, provider, suspend_after=0.2)
    async with app.router.lifespan_context(app), _client(app) as ac:
        await _start_task(app, agent)
        await _wait_run(ac, TASK, status="waiting")
        await asyncio.sleep(0.2)
        assert await _commands(ac, TASK) == [("running", None)]
        # Answered, it finishes: then they go.
        await ac.post(
            "/api/chat/approve",
            json={"session_id": TASK, "call_id": "c1", "decision": "approve"},
        )
        await _wait_run(ac, TASK, gone=True)
        await _until(lambda: app.state.deps.processes.running(TASK) == 0)
        assert await _commands(ac, TASK) == [("killed", "task_end")]


@posix
@pytest.mark.parametrize("how", ["cut off", "stopped"])
async def test_a_task_that_did_not_finish_loses_its_commands_too(
    tmp_path, quick, sent, how: str
) -> None:
    script = [_SERVE, _gateway_down() if how == "cut off" else call("hold", {})]
    app, agent = _served(tmp_path, _Flaky(script), retry=RetryPolicy(max_attempts=1))
    async with app.router.lifespan_context(app), _client(app) as ac:
        ctrl = await _start_task(app, agent)
        if how == "stopped":
            await _until(lambda: app.state.deps.processes.running(TASK) == 1)
            await ac.post("/api/chat/cancel", params={"session_id": TASK})
            _RELEASE.set()
        await asyncio.wait_for(ctrl.task, timeout=10)
        assert ctrl.final_status == ("failed" if how == "cut off" else "cancelled")
        assert await _commands(ac, TASK) == [("killed", "task_end")]
        await asyncio.sleep(0.2)
        assert sent == []


@posix
async def test_an_ordinary_chats_commands_outlive_its_run(tmp_path, quick) -> None:
    app, _ = _served(tmp_path, ScriptedProvider([_SERVE, text("serving")]))
    async with app.router.lifespan_context(app), _client(app) as ac:
        res = await ac.post("/api/chat", json={"message": "serve it"})
        sid = res.json()["session_id"]
        await asyncio.sleep(0.2)
        assert await _commands(ac, sid) == [("running", None)]


@posix
async def test_stopping_a_waiting_task_stops_its_commands(
    tmp_path, quick, sent
) -> None:
    # No run is live to end: the stop of a suspended one does it instead.
    provider = ScriptedProvider([_SERVE, call("push", {}, call_id="c1")])
    app, agent = _served(tmp_path, provider, suspend_after=0.2)
    async with app.router.lifespan_context(app), _client(app) as ac:
        await _start_task(app, agent)
        await _wait_run(ac, TASK, status="waiting")
        assert await _commands(ac, TASK) == [("running", None)]
        await ac.post("/api/chat/cancel", params={"session_id": TASK})
        assert await _commands(ac, TASK) == [("killed", "task_end")]
        await asyncio.sleep(0.2)
        assert sent == []


@posix
async def test_a_child_that_outlives_its_shell_is_stopped_too(tmp_path, quick) -> None:
    async with _world(tmp_path) as w:
        session = await w.session()
        pid = await w.spawn("sleep 30 & exit 0")
        await _exited(session, pid)
        (status,) = session.background_processes()
        assert status.status == "exited" and not status.output_closed
        await w.deps.processes.stop_running(WORLD_CHAT)
        (status,) = session.background_processes()
        assert status.output_closed
        await _until(lambda: read_record(w.folder, pid))
        assert w.record(pid)[0].ended_by == "exit"


async def test_a_host_that_hangs_holds_a_tasks_end_up_only_so_long(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(processes, "_TASK_END_TIMEOUT", 0.2)
    async with _world(tmp_path) as w:
        session = await w.session()
        w.deps.processes.mark(WORLD_CHAT)

        async def never() -> list[Any]:
            await asyncio.Event().wait()
            return []

        session.background_processes = never  # type: ignore[method-assign]
        await asyncio.wait_for(w.deps.processes.stop_running(WORLD_CHAT), timeout=2)


async def test_a_task_refused_at_the_door_is_not_said_to_continue() -> None:
    from lovia.plugins.subagents import ChildSpec
    from lovia.reliability import CancelToken
    from lovia.web.subagents import subagent_runner

    def banned(message: Any, ctx: Any) -> str | None:
        return "banned word" if "banned" in message.text else None

    agent = Agent(name="bot", model=ScriptedProvider([]), input_guardrails=[banned])
    app = create_app(agent, store=ChatStore.in_memory(), titles=False)
    deps = app.state.deps
    await deps.store.upsert(PARENT, agent="bot", title="chat")
    spec = ChildSpec(
        id="t1",
        spawn_id="abc123",
        agent=agent,
        prompt="a banned thing",
        token=CancelToken(),
        parent_session_id=PARENT,
        max_turns=None,
        budget=None,
        mailbox=Mailbox(),
    )
    with pytest.raises(RuntimeError) as failed:
        await subagent_runner(deps)(spec)
    assert "spawn a new subagent" in str(failed.value)
    assert "send_to_subagent" not in str(failed.value)
