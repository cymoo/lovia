"""Background work belongs to the tool call that started it: a rewind (edit
and resend, regenerate) that cuts the call out of the chat stops the
subagent tasks and background commands it started, and no report or exit
notice of theirs reaches the chat. What kept turns started goes on."""

from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, Subagents, tool  # noqa: E402
from lovia.web import create_app, processes  # noqa: E402
from lovia.web.process_logs import read_record  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402
from lovia.web.waiting import find_waiting  # noqa: E402
from lovia.checkpointer import RunHead  # noqa: E402
from lovia.transcript import (  # noqa: E402
    AssistantTextEntry,
    InputEntry,
    ToolCallEntry,
    ToolResultEntry,
    entry_to_dict,
)
from lovia.messages import Usage  # noqa: E402
from lovia.web.store import RunRow  # noqa: E402
from lovia.web.api.sessions import _COMMAND_STARTED  # noqa: E402
from lovia.workspace import Workspace  # noqa: E402
from lovia.workspace.types import CommandResult  # noqa: E402
from lovia.workspace.tools import (  # noqa: E402
    _process_reminder,
    _render_command_result,
)

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_processes import _until  # noqa: E402
from .test_subagents import GatedProvider, _none, _poll, _reports  # noqa: E402
from .test_supervisor import _client, _wait_run  # noqa: E402


def _spawning(child: Agent[Any], spawns: int, **kw: Any) -> Any:
    """An app whose assistant spawns one task of ``child`` per message."""
    script: list[Any] = []
    for n in range(spawns):
        script += [call("spawn_subagent", {"prompt": f"task {n}"}), text("bye")]
    script += [text("noted")] * spawns  # a report's run, should one come
    agent = Agent(
        name="bot", model=ScriptedProvider(script), plugins=[Subagents(child)]
    )
    return create_app(agent, store=ChatStore.in_memory(), titles=False, **kw)


async def _say(ac: Any, message: str, sid: str | None = None) -> str:
    body = {"message": message} | ({"session_id": sid} if sid else {})
    res = await ac.post("/api/chat", json=body)
    assert res.status_code == 200, res.text
    return str(res.json()["session_id"])


async def _tasks(deps: Any, parent: str, n: int) -> list[Any]:
    """``parent``'s ``n`` task chats, in spawn order, their runs started."""

    async def ready() -> bool:
        kids = await deps.store.list_children(parent)
        return len(kids) == n and all(deps.supervisor.get(k.id) for k in kids)

    await _poll(ready)
    kids = await deps.store.list_children(parent)
    return sorted(kids, key=lambda k: k.title)


async def _is(deps: Any, sid: str, status: str) -> bool:
    """Whether the chat's last run ended as ``status``."""
    last = (await deps.store.latest_runs([sid])).get(sid)
    return last is not None and last.status == status


async def test_a_rewind_stops_the_tasks_its_cut_turns_spawned() -> None:
    gate = asyncio.Event()
    child = Agent(
        name="researcher",
        model=GatedProvider(ScriptedProvider([text("a"), text("b")]), gate),
    )
    app = _spawning(child, 2)
    deps = app.state.deps
    async with app.router.lifespan_context(app), _client(app) as ac:
        sid = await _say(ac, "go")
        await _say(ac, "again", sid)
        kept, cut = await _tasks(deps, sid, 2)

        # A refused rewind stops nothing.
        res = await ac.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 9})
        assert res.status_code == 404
        assert deps.supervisor.get(cut.id) is not None

        res = await ac.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 1})
        assert res.status_code == 200, res.text
        assert deps.supervisor.get(cut.id) is None
        assert deps.supervisor.get(kept.id) is not None  # spawned in a kept turn

        # A stop takes hold once the model call under way returns. The kept
        # task reports as ever; the cut one never does.
        gate.set()
        await _poll(lambda: _is(deps, cut.id, "cancelled"))
        assert await deps.store.get(cut.id) is not None  # its chat stays

        async def reported() -> bool:
            run = await deps.store.latest_run_for("subagent-report:t1")
            return run is not None and run.status == "completed"

        await _poll(reported)
        await asyncio.sleep(0.1)
        assert await deps.store.latest_run_for("subagent-report:t2") is None
        reports = await _reports(deps, sid)
        assert [r.split(":")[0] for r in reports] == ["[subagent t1"]


async def test_a_rewind_ends_a_cut_task_that_waits_on_a_card() -> None:
    @tool(permission="ask")
    async def push() -> str:
        """Push to the remote."""
        return "pushed"

    child = Agent(
        name="pusher",
        model=ScriptedProvider([call("push", {}, call_id="c1"), text("done")]),
        tools=[push],
    )
    app = _spawning(child, 1, suspend_after=0.2)
    deps = app.state.deps
    async with app.router.lifespan_context(app), _client(app) as ac:
        sid = await _say(ac, "go")
        (task,) = await deps.store.list_children(sid)
        await _wait_run(ac, task.id, status="waiting")

        res = await ac.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 0})
        assert res.status_code == 200, res.text
        assert await find_waiting(deps, task.id) is None
        assert await _is(deps, task.id, "cancelled")
        await asyncio.sleep(0.2)
        assert await deps.store.latest_run_for("subagent-report:t1") is None
        assert await deps.session.load(sid) == []


async def test_a_cut_task_that_finishes_anyway_reports_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A stop is cooperative: the task's last model call may still complete.
    gate = asyncio.Event()
    child = Agent(
        name="researcher", model=GatedProvider(ScriptedProvider([text("a")]), gate)
    )
    app = _spawning(child, 1)
    deps = app.state.deps
    async with app.router.lifespan_context(app), _client(app) as ac:
        sid = await _say(ac, "go")
        (task,) = await _tasks(deps, sid, 1)
        ctrl = deps.supervisor.get(task.id)
        with monkeypatch.context() as m:
            m.setattr(deps.supervisor, "cancel", lambda *a, **kw: True)
            res = await ac.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 0})
        assert res.status_code == 200, res.text
        gate.set()
        await asyncio.wait_for(ctrl.task, timeout=5)
        assert ctrl.final_status == "completed"
        await _poll(lambda: _none(deps._task_legs.get(task.origin_ref)))
        await asyncio.sleep(0.1)
        assert await deps.store.latest_run_for("subagent-report:t1") is None
        assert await deps.session.load(sid) == []


async def test_a_rewind_stops_the_follow_up_a_cut_send_started() -> None:
    # The task was spawned in a kept turn and had finished; the cut turn's
    # send_to_subagent set it going again.
    gate = asyncio.Event()
    child = Agent(
        name="researcher",
        model=GatedProvider(ScriptedProvider([text("a"), text("b")]), gate),
    )
    script = [
        call("spawn_subagent", {"prompt": "dig"}),
        text("bye"),
        text("noted"),  # the report's run
        call("send_to_subagent", {"id": "t1", "message": "dig deeper"}),
        text("bye"),
        text("noted"),  # a second report's run, should one come
    ]
    agent = Agent(
        name="bot", model=ScriptedProvider(script), plugins=[Subagents(child)]
    )
    app = create_app(agent, store=ChatStore.in_memory(), titles=False)
    deps = app.state.deps

    async def report_runs() -> int:
        runs = await deps.store.list_runs(source="subagent-report:t1")
        return sum(r.status == "completed" for r in runs)

    async def reported() -> bool:
        return await report_runs() == 1

    async with app.router.lifespan_context(app), _client(app) as ac:
        sid = await _say(ac, "go")
        gate.set()
        await _poll(reported)
        await _poll(lambda: _none(deps.supervisor.get(sid)))
        gate.clear()
        await _say(ac, "more", sid)
        (task,) = await _tasks(deps, sid, 1)  # its second leg, under way
        turns = [
            e
            for e in await deps.session.load(sid)
            if isinstance(e, InputEntry) and e.role == "user"
        ]
        assert [t.content for t in turns][-1] == "more"

        res = await ac.post(
            f"/api/sessions/{sid}/rewind", json={"user_turn": len(turns) - 1}
        )
        assert res.status_code == 200, res.text
        assert deps.supervisor.get(task.id) is None
        gate.set()
        await _poll(lambda: _is(deps, task.id, "cancelled"))
        await _poll(lambda: _none(deps._task_legs or None))
        await asyncio.sleep(0.1)
        assert await report_runs() == 1
        assert len(await _reports(deps, sid)) == 1  # the kept turn's


async def test_a_spawn_cut_before_its_task_started_starts_none() -> None:
    # The spawn's run_deps outlasts its parent run and the rewind: no task
    # chat exists yet for the rewind to stop.
    entered, release = asyncio.Event(), asyncio.Event()

    async def run_deps(trigger: Any) -> None:
        if trigger.source.startswith("subagent:"):
            entered.set()
            await release.wait()

    child = Agent(name="researcher", model=ScriptedProvider([text("a")]))
    app = _spawning(child, 1, run_deps=run_deps)
    deps = app.state.deps
    async with app.router.lifespan_context(app), _client(app) as ac:
        sid = await _say(ac, "go")
        await asyncio.wait_for(entered.wait(), 5)
        res = await ac.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 0})
        assert res.status_code == 200, res.text
        release.set()
        await _poll(lambda: _none(deps._task_legs or None))
        await asyncio.sleep(0.1)
        assert await deps.store.list_children(sid) == []
        assert await deps.store.latest_run_for("subagent-report:t1") is None
        assert await deps.session.load(sid) == []


# ------------------------------------------------------ background commands -

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")


def test_the_card_and_the_rewind_read_what_shell_writes_of_a_move() -> None:
    """A command moved at its timeout is found by its result's text: by the
    rewind here, by the card in builtin-views.js. Neither side can change it
    alone."""
    result = CommandResult(
        exit_code=None,
        stdout="so far\n",
        stderr="",
        timed_out=True,
        timeout=300.0,
        process_id="bg-1a2b3c",
        pid=42,
    )
    said = _render_command_result(result, None)  # type: ignore[arg-type]
    js = Path(__file__).parents[2] / "lovia/web/static/js/render/builtin-views.js"
    literal = re.search(r"const MOVED_PROCESS = /(.+)/;", js.read_text())
    card = re.compile(literal.group(1))  # type: ignore[union-attr]
    assert card.match(said).groups() == ("bg-1a2b3c", "300")  # type: ignore[union-attr]
    assert _COMMAND_STARTED.search(said).group(1) == "bg-1a2b3c"  # type: ignore[union-attr]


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


def _serving(
    tmp_path: Path, ids: tuple[str | None, str | None], *, moved: bool = False
) -> Any:
    """An app whose assistant starts one background command per message —
    or, ``moved``, runs one that outlives its timeout."""
    script: list[Any] = []
    for n, call_id in enumerate(ids):
        args: dict[str, Any] = {"command": f"echo {n}; sleep 30"}
        args |= {"timeout": 1} if moved else {"background": True}
        script += [call("shell", args, call_id=call_id), text("serving")]
    (tmp_path / "ws").mkdir()
    agent = Agent(
        name="bot",
        model=ScriptedProvider(script),
        plugins=[Workspace.local(str(tmp_path / "ws"), mode="trusted")],
    )
    store = ChatStore.sqlite(tmp_path / "data" / "chat.db")
    return create_app(agent, store=store, titles=False)


async def _commands(ac: Any, sid: str) -> list[tuple[str, str | None]]:
    rows = (await ac.get(f"/api/sessions/{sid}/processes")).json()
    return [(r["status"], r["ended_by"]) for r in rows]


@posix
# Some providers reuse call ids across turns: a command is known by the id
# its result names, not by its call's. One moved to the background at its
# timeout is known the same way.
@pytest.mark.parametrize(
    ("ids", "moved"),
    [(("c1", "c2"), False), (("c1", "c1"), False), (("c1", "c2"), True)],
)
async def test_a_rewind_stops_the_commands_its_cut_turns_started(
    tmp_path, quick, sent, ids: tuple[str, str], moved: bool
) -> None:
    app = _serving(tmp_path, ids, moved=moved)
    deps = app.state.deps
    async with app.router.lifespan_context(app), _client(app) as ac:
        sid = await _say(ac, "serve")
        await _say(ac, "and another", sid)
        await _until(lambda: deps.processes.running(sid) == 2)

        res = await ac.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 9})
        assert res.status_code == 404
        assert await _commands(ac, sid) == [("running", None)] * 2

        res = await ac.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 1})
        assert res.status_code == 200, res.text
        # Stopped by the time the rewind answers; the kept turn's goes on.
        assert await _commands(ac, sid) == [("running", None), ("killed", "rewind")]
        kept, cut = (await ac.get(f"/api/sessions/{sid}/processes")).json()
        folder = deps.store.process_log_folder(sid)
        await _until(lambda: read_record(folder, cut["process_id"]))
        record, output = read_record(folder, cut["process_id"])
        assert (record.ended_by, output) == ("rewind", "1\n")
        await asyncio.sleep(0.3)  # several more looks
        assert sent == []
        # Nor is the next run's model told to read what the cut one left.
        (reminder,) = _process_reminder(deps.workspaces.get(sid).background_processes())
        listed = [line.split()[1] for line in reminder.content.splitlines()[2:-1]]
        assert listed == [kept["process_id"]]


@posix
async def test_a_command_the_user_stopped_still_tells_the_model(
    tmp_path, quick
) -> None:
    app = _serving(tmp_path, ("c1", "c2"))
    deps = app.state.deps
    async with app.router.lifespan_context(app), _client(app) as ac:
        sid = await _say(ac, "serve")
        (row,) = (await ac.get(f"/api/sessions/{sid}/processes")).json()
        await deps.processes.stop(sid, row["process_id"])
        (reminder,) = _process_reminder(deps.workspaces.get(sid).background_processes())
        assert f"- {row['process_id']} killed" in reminder.content


async def test_a_rewind_keeps_what_kept_work_queued_on_the_run_it_drops() -> None:
    # Turn 1 (saved) spawned t1; turn 2, cut off with its checkpoint, spawned
    # t2 and started p2. All three sent something while it was stopped. The
    # rewind drops turn 2: t1's report stays in the chat (#737), the rest go.
    store = ChatStore.in_memory()
    await store.upsert("c1", agent="bot", title="chat")
    assert store.checkpointer is not None and store.session is not None

    def started(id: str, spawn: str) -> ToolResultEntry:
        # The task is read from ``raw``, whatever the text says.
        leg = {"id": id, "agent": "x", "spawn": spawn, "kind": "started"}
        return ToolResultEntry(
            call_id=spawn, output="Subagent started", raw={"subagent": leg}
        )

    await store.session.append(
        "c1",
        [
            InputEntry(role="user", content="one"),
            ToolCallEntry(call_id="aa", name="spawn_subagent", arguments={}),
            started("t1", "aa"),
            AssistantTextEntry(content="spawned"),
        ],
    )
    await store.checkpointer.append(
        "run-2",
        [
            InputEntry(role="user", content="two"),
            ToolCallEntry(call_id="bb", name="spawn_subagent", arguments={}),
            started("t2", "bb"),
            ToolCallEntry(call_id="c", name="shell", arguments={}),
            ToolResultEntry(call_id="c", output="started background process p2 (x)"),
        ],
        RunHead(agent_name="bot", usage=Usage(), turns=1, status="interrupted"),
    )
    await store.set_active_run_id("c1", "run-2")
    await store.start_run(
        RunRow(
            id="run-2",
            session_id="c1",
            agent="bot",
            source="user",
            status="interrupted",
            error=None,
            started_at=0.0,
            finished_at=None,
            usage=None,
        )
    )
    for content, origin in [
        ("[subagent t1: completed] agent=x\nfound it", "subagent"),
        ("[subagent t2: completed] agent=x\ncut", "subagent"),
        ("[process p2: exited with code 0] x", "process"),
    ]:
        entry = entry_to_dict(InputEntry(role="user", content=content, origin=origin))
        assert await store.queue_for_run("run-2", entry)
    app = create_app(
        Agent(name="bot", model=ScriptedProvider([])), store=store, titles=False
    )
    async with _client(app) as ac:
        res = await ac.post("/api/sessions/c1/rewind", json={"user_turn": 1})
        assert res.status_code == 200, res.text
    said = [str(getattr(e, "content", "")) for e in await store.session.load("c1")]
    assert said[-1] == "[subagent t1: completed] agent=x\nfound it"
    assert not any("t2:" in s or "p2:" in s for s in said)
    assert await store.get_active_run_id("c1") is None
