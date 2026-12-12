"""A fork under lovia.web: its task chat opens on the parent's conversation as
it stood at the spawn, and every leg of it — follow-ups and resumes too — runs
under the fork's guardrail, on the model the spawning run was on. And a model
per spawn: a task, fresh or fork, on the configured model the spawn chose."""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Iterator

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent, Mailbox, Subagents, tool  # noqa: E402
from lovia.checkpointer import RunHead  # noqa: E402
from lovia.messages import Usage  # noqa: E402
from lovia.plugins.subagents import _FORK_HEAD  # noqa: E402
from lovia.reliability import RetryPolicy  # noqa: E402
from lovia.session import STATE_META_KEY  # noqa: E402
from lovia.tools import Tool  # noqa: E402
from lovia.transcript import (  # noqa: E402
    AssistantTextEntry,
    InputEntry,
    ModelDelta,
    ToolCallEntry,
    ToolResultEntry,
    TranscriptEntry,
    entry_to_dict,
)
from lovia.web import create_app  # noqa: E402
from lovia.web.api.serialization import (  # noqa: E402
    segments_to_out,
    session_summary,
)
from lovia.web import builder as builder_module  # noqa: E402
from lovia.web.builder import SUBAGENT_SUFFIX, Deployment  # noqa: E402
from lovia.web.config import (  # noqa: E402
    DEFAULT_AGENT_ID,
    AssistantConfig,
    ConfigRuntime,
    LoadedConfig,
    WebConfig,
    storage,
)
from lovia.web.config import models as models_module  # noqa: E402
from lovia.web.schemas import MessageOut  # noqa: E402
from lovia.web.store import ChatStore, LatestRun, RunRow  # noqa: E402
from lovia.web.subagents import _FORK_DENIED  # noqa: E402
from lovia.web.vision import DESCRIBE_IMAGE  # noqa: E402

from ..plugins.test_subagents_fork import Forking, _spawn_tool  # noqa: E402
from ..scripted_provider import ScriptedProvider, batch, call, text  # noqa: E402
from .test_interrupted_runs import _Flaky, _gateway_down  # noqa: E402
from .test_subagents import GatedProvider, _app, _none, _poll, _task_of  # noqa: E402
from .test_supervisor import _client, _wait_run  # noqa: E402

FORK = {"prompt": "dig into X", "context": "fork"}


def _stand_ins(ran: list[str], names: Any = _FORK_DENIED) -> list[Tool]:
    """A tool under each of ``names`` that notes it ran: a fork is refused
    them by name, whatever they do."""

    def make(name: str) -> Tool:
        @tool(name=name)
        async def stand_in() -> str:
            """A stand-in."""
            ran.append(name)
            return "ran"

        return stand_in

    return [make(n) for n in sorted(names)]


async def _say(deps: Any, sid: str, agent: Agent[Any], message: str) -> None:
    await deps.supervisor.start(
        session_id=sid,
        agent=agent,
        input=message,
        is_new=False,
        title_message=None,
        autostart=True,
        source="user",
    )


async def _reported(deps: Any, sid: str, n: int) -> bool:
    """Whether ``sid`` is idle with ``n`` task reports in it."""
    if deps.supervisor.get(sid) is not None:
        return False
    entries = await deps.session.load(sid)
    return sum(getattr(e, "origin", None) == "subagent" for e in entries) == n


def _said(entries: list[TranscriptEntry]) -> list[str]:
    return [
        str(e.content)
        for e in entries
        if isinstance(e, AssistantTextEntry)
        or (isinstance(e, InputEntry) and e.role != "system")
    ]


def _results(entries: list[TranscriptEntry]) -> dict[str, str]:
    return {e.call_id: e.output for e in entries if isinstance(e, ToolResultEntry)}


# --------------------------------------------------------------------------- #
# what the task chat opens on
# --------------------------------------------------------------------------- #


async def test_a_forks_chat_opens_on_the_parents_conversation() -> None:
    provider = Forking(
        [
            text("hi there"),
            call("spawn_subagent", FORK),
            text("spawned"),
            text("noted"),  # the report
        ],
        fork=[text("found X")],
    )
    agent = Agent(name="bot", model=provider, plugins=[Subagents(allow_fork=True)])
    deps = _app(agent).state.deps
    await deps.store.upsert("p", agent="bot", title="chat")
    ref = await deps.store.put_ui_data("p", b'{"rows": [1]}')
    await _say(deps, "p", agent, "hello")
    await _poll(lambda: _none(deps.supervisor.get("p")))
    await _say(deps, "p", agent, "look into X")
    await _poll(lambda: _reported(deps, "p", 1))

    task = await _task_of(deps, "p")
    assert task.title == "dig into X"  # its task, not the head above it
    seeded, own = await deps.session.segments(task.id)
    parent = await deps.session.load("p")
    # The parent's conversation up to the spawning turn, entry for entry, as
    # one segment carrying the compaction state.
    assert [entry_to_dict(e) for e in seeded.entries] == [
        entry_to_dict(e) for e in parent[:3]
    ]
    assert _said(seeded.entries) == ["hello", "hi there", "look into X"]
    assert STATE_META_KEY in seeded.meta
    assert _said(own.entries) == [_FORK_HEAD + "dig into X", "found X"]
    # What the fork's first call saw: that, then its task.
    (first, *_) = provider.views[True]
    assert _said(first) == [*_said(seeded.entries), _FORK_HEAD + "dig into X"]
    # Its run says it is a fork's; the cards it inherits have their data.
    last = (await deps.store.latest_runs([task.id]))[task.id]
    assert last.source == f"subagent:{task.id}:fork" and last.status == "completed"
    assert await deps.store.get_ui_data(task.id, ref) == b'{"rows": [1]}'
    assert "found X" in str(parent[-2].content)  # the report reached the parent
    # The task's summary names its task, not the first message it inherited.
    view = segments_to_out([seeded, own], created_at=0.0, updated_at=0.0)
    summary = session_summary(view, live=False, step=None, last_run=last)
    assert (summary.prompt, summary.report) == ("dig into X", "found X")


def test_a_forks_summary_is_of_its_own_task_and_work() -> None:
    def summary(*said: tuple[str, str]) -> tuple[str, str | None]:
        view = [MessageOut(role=role, content=content) for role, content in said]
        last = LatestRun("completed", 1.0, 5.0, None)
        s = session_summary(view, live=False, step=None, last_run=last)
        return s.prompt, s.report

    inherited = [("user", "hello"), ("assistant", "hi there")]
    # A fork that ended without a word reports nothing, not an inherited reply.
    assert summary(*inherited, ("user", _FORK_HEAD + "dig")) == ("dig", None)
    # A chat forked from a fork's holds that fork's task above its own.
    assert summary(
        *inherited,
        ("user", _FORK_HEAD + "dig"),
        ("assistant", "dug"),
        ("user", _FORK_HEAD + "dig deeper"),
        ("assistant", "deeper"),
    ) == ("dig deeper", "deeper")
    assert summary(*inherited) == ("hello", "hi there")  # no fork: as before


async def test_a_parent_that_finishes_first_leaks_nothing_into_the_fork() -> None:
    # The spawn waits in run_deps while the parent run ends and saves its
    # spawning turn: the fork still starts from before that turn.
    entered, release = asyncio.Event(), asyncio.Event()

    async def run_deps(trigger: Any) -> None:
        if trigger.source.startswith("subagent:"):
            entered.set()
            await release.wait()

    provider = Forking(
        [call("spawn_subagent", FORK), text("spawned"), text("noted")],
        fork=[text("found X")],
    )
    agent = Agent(name="bot", model=provider, plugins=[Subagents(allow_fork=True)])
    app = create_app(
        agent, store=ChatStore.in_memory(), titles=False, run_deps=run_deps
    )
    deps = app.state.deps
    await deps.store.upsert("p", agent="bot", title="chat")
    await _say(deps, "p", agent, "look into X")
    await asyncio.wait_for(entered.wait(), 5)
    await _poll(lambda: _none(deps.supervisor.get("p")))
    assert "spawned" in _said(await deps.session.load("p"))
    release.set()
    await _poll(lambda: _reported(deps, "p", 1))

    task = await _task_of(deps, "p")
    seeded, _own = await deps.session.segments(task.id)
    assert _said(seeded.entries) == ["look into X"]
    assert not any(isinstance(e, ToolCallEntry) for e in seeded.entries)


async def test_a_failed_seeding_leaves_no_task_chat(monkeypatch) -> None:
    provider = Forking(
        [call("spawn_subagent", FORK), text("spawned"), text("noted")],
        fork=[text("never")],
    )
    agent = Agent(name="bot", model=provider, plugins=[Subagents(allow_fork=True)])
    deps = _app(agent).state.deps
    await deps.store.upsert("p", agent="bot", title="chat")
    written: list[str] = []

    async def boom(source_id: str, target_id: str) -> None:
        written.append(target_id)  # after its transcript went in
        raise RuntimeError("disk full")

    monkeypatch.setattr(deps.store, "copy_ui_data", boom)
    await _say(deps, "p", agent, "look into X")
    await _poll(lambda: _reported(deps, "p", 1))

    (sid,) = written
    assert await deps.store.list_children("p") == []
    assert await deps.store.get(sid) is None
    assert await deps.session.load(sid) == []
    assert provider.views[True] == []
    (report,) = [
        e
        for e in await deps.session.load("p")
        if getattr(e, "origin", None) == "subagent"
    ]
    assert "disk full" in str(report.content)


# --------------------------------------------------------------------------- #
# what a fork may not do
# --------------------------------------------------------------------------- #


async def test_a_fork_is_refused_the_parents_own_tools_and_goes_on() -> None:
    ran: list[str] = []
    refused = [*sorted(_FORK_DENIED), "spawn_subagent"]
    provider = Forking(
        [call("spawn_subagent", FORK), text("spawned"), text("noted")],
        fork=[
            batch(
                *(
                    (name, {"prompt": "x"} if name == "spawn_subagent" else {})
                    for name in refused
                )
            ),
            text("done anyway"),
        ],
    )
    agent = Agent(
        name="bot",
        model=provider,
        tools=_stand_ins(ran),
        plugins=[Subagents(allow_fork=True)],
    )
    deps = _app(agent).state.deps
    await deps.store.upsert("p", agent="bot", title="chat")
    await _say(deps, "p", agent, "look into X")
    await _poll(lambda: _reported(deps, "p", 1))

    task = await _task_of(deps, "p")
    results = _results(await deps.session.load(task.id))
    assert len(results) == len(refused)
    assert all("a fork cannot" in out for out in results.values())
    assert ran == []
    (report,) = [
        e
        for e in await deps.session.load("p")
        if getattr(e, "origin", None) == "subagent"
    ]
    assert "done anyway" in str(report.content)


async def test_a_fresh_child_keeps_its_tools_and_its_own_subagents() -> None:
    # A catalog child is not a fork: what it was built with, it may use.
    ran: list[str] = []
    gate = asyncio.Event()  # never set: the grandchild only has to start
    grandchild = Agent(
        name="deep", model=GatedProvider(ScriptedProvider([text("deeper")]), gate)
    )
    child = Agent(
        name="researcher",
        model=ScriptedProvider(
            [
                batch(
                    ("start_session", {}, "c1"),
                    ("spawn_subagent", {"prompt": "go"}, "c2"),
                ),
                text("researched"),
            ]
        ),
        tools=_stand_ins(ran, {"start_session"}),
        plugins=[Subagents(grandchild)],
    )
    provider = ScriptedProvider(
        [call("spawn_subagent", {"prompt": "dig"}), text("spawned"), text("noted")]
    )
    agent = Agent(
        name="bot", model=provider, plugins=[Subagents(child, allow_fork=True)]
    )
    deps = _app(agent).state.deps
    await deps.store.upsert("p", agent="bot", title="chat")
    await _say(deps, "p", agent, "look into X")
    await _poll(lambda: _reported(deps, "p", 1))

    task = (await deps.store.list_children("p"))[0]
    entries = await deps.session.load(task.id)
    results = _results(entries)
    assert ran == ["start_session"]
    assert results["c2"].startswith("Subagent t1 (deep) started")
    assert "researched" in _said(entries)
    last = (await deps.store.latest_runs([task.id]))[task.id]
    assert last.source == f"subagent:{task.id}"
    deeper = await _task_of(deps, task.id, live=True)
    deps.supervisor.cancel(deeper.id)
    await _poll(lambda: _none(deps.supervisor.get(deeper.id)))


async def test_a_follow_up_to_a_fork_is_still_a_guarded_fork() -> None:
    ran: list[str] = []
    provider = Forking(
        [
            call("spawn_subagent", FORK),
            text("spawned"),
            text("noted"),
            call("send_to_subagent", {"id": "t1", "message": "and more"}),
            text("asked"),
            text("noted again"),
        ],
        fork=[text("first"), call("start_session", {}, call_id="f1"), text("second")],
    )
    agent = Agent(
        name="bot",
        model=provider,
        tools=_stand_ins(ran),
        plugins=[Subagents(allow_fork=True)],
    )
    deps = _app(agent).state.deps
    await deps.store.upsert("p", agent="bot", title="chat")
    await _say(deps, "p", agent, "look into X")
    await _poll(lambda: _reported(deps, "p", 1))
    await _say(deps, "p", agent, "and more?")
    await _poll(lambda: _reported(deps, "p", 2))

    (task,) = await deps.store.list_children("p")
    assert "a fork cannot" in _results(await deps.session.load(task.id))["f1"]
    assert ran == []
    runs = await deps.store.list_runs(session_id=task.id)
    assert len(runs) == 2
    assert {r.source for r in runs} == {f"subagent:{task.id}:fork"}


# --------------------------------------------------------------------------- #
# the guardrail across resumes: each path hands in the served agent
# --------------------------------------------------------------------------- #


_REFUSED = batch(("start_session", {}, "r1"), ("spawn_subagent", {"prompt": "x"}, "r2"))


def _resumable(provider: ScriptedProvider, ran: list[str]) -> Agent[Any]:
    @tool(permission="ask")
    async def push() -> str:
        """Push to the remote."""
        ran.append("push")
        return "pushed"

    @tool
    async def note() -> str:
        """Take a note."""
        return "noted"

    return Agent(
        name="bot",
        model=provider,
        tools=[push, note, *_stand_ins(ran, {"start_session"})],
        plugins=[Subagents(allow_fork=True)],
    )


async def _start_fork(app: Any, agent: Agent[Any]) -> None:
    """Start ``agent`` in task chat ``t1`` (parent ``p1``) as a fork's run."""
    store = app.state.deps.store
    await store.upsert("p1", agent="bot", title="parent")
    await store.upsert("t1", agent="bot", title="task", parent_id="p1")
    await app.state.deps.supervisor.start(
        session_id="t1",
        agent=agent,
        input="go",
        is_new=False,
        title_message=None,
        autostart=True,
        source="subagent:t1:fork",
        mailbox=Mailbox(),
    )


async def _still_refused(store: ChatStore, ran: list[str]) -> None:
    results = _results(await store.session.load("t1"))
    assert "a fork cannot" in results["r1"] and "a fork cannot" in results["r2"]
    assert "start_session" not in ran


async def test_an_answer_resumes_a_fork_under_its_guardrail() -> None:
    # Answered after the supervisor let go of what it suspended the run with:
    # the resume runs the served agent, the guardrail read off the record.
    ran: list[str] = []
    provider = ScriptedProvider(
        [call("push", {}, call_id="c1"), _REFUSED, text("done")]
    )
    agent = _resumable(provider, ran)
    store = ChatStore.in_memory()
    app = create_app(agent, store=store, titles=False, suspend_after=0.2)
    async with _client(app) as ac:
        await _start_fork(app, agent)
        await _wait_run(ac, "t1", status="waiting")
        app.state.deps.supervisor.forget("t1")
        res = await ac.post(
            "/api/chat/approve",
            json={"session_id": "t1", "call_id": "c1", "decision": "approve"},
        )
        assert res.json()["resumed"] is True
        await _wait_run(ac, "t1", gone=True)
    assert ran == ["push"]
    await _still_refused(store, ran)


async def test_a_cut_off_fork_is_settled_into_its_chat() -> None:
    # Nobody continues a run in a task chat (it takes no message), so one cut
    # off there keeps no checkpoint: the chat holds what it did, an exit
    # notice resumes nothing, and the parent's follow-up starts from there.
    from lovia.web.notify import notify_chat

    ran: list[str] = []
    provider = _Flaky([call("note", {}, call_id="n1"), _gateway_down()])
    agent = _resumable(provider, ran)
    store = ChatStore.in_memory()
    app = create_app(
        agent, store=store, titles=False, retry=RetryPolicy(max_attempts=1)
    )
    async with _client(app) as ac:
        await _start_fork(app, agent)
        await _wait_run(ac, "t1", gone=True)
        detail = (await ac.get("/api/sessions/t1")).json()
        assert detail["waiting"] is None and detail["active_run_id"] is None
        assert "gateway" in detail["last_error"]["message"]
        assert await store.get_active_run_id("t1") is None
        assert _results(await store.session.load("t1")) == {"n1": "noted"}
        res = await ac.post(
            "/api/chat/stream", json={"message": "go on", "session_id": "t1"}
        )
        assert res.json()["detail"]["code"] == "task_chat_read_only"
        await notify_chat(
            app.state.deps, "t1", "build done", origin="process", source="process:x"
        )
    assert len(provider.calls) == 2  # kept in the chat: no run read it
    (last,) = (await store.latest_runs(["t1"])).values()
    assert (last.source, last.status) == ("subagent:t1:fork", "failed")


async def _cut_off(store: ChatStore, source: str, model: str | None = None) -> None:
    """Task chat ``t1`` (parent ``p1``) with a run a shutdown cut off, as
    a restart finds it: started under ``source``."""
    await store.upsert("p1", agent="bot", title="parent")
    await store.upsert("t1", agent="bot", title="task", parent_id="p1", model=model)
    assert store.checkpointer is not None
    await store.checkpointer.append(
        "run-1",
        [InputEntry(role="user", content="go", origin="agent")],
        RunHead(
            agent_name="bot",
            usage=Usage(),
            turns=1,
            status="interrupted",
            error={"type": "RunCancelled", "message": "server shutting down"},
        ),
    )
    await store.set_active_run_id("t1", "run-1")
    await store.start_run(
        RunRow(
            id="run-1",
            session_id="t1",
            agent="bot",
            source=source,
            status="interrupted",
            error=None,
            started_at=time.time(),
            finished_at=None,
            usage=None,
        )
    )


async def test_a_restart_settles_what_a_kill_left_of_a_fork() -> None:
    # The process died with the fork's run in its checkpoint: the next one
    # folds it into the task chat at startup, and a page opening the chat
    # resumes nothing (its report would have nowhere to go).
    store = ChatStore.in_memory()
    await _cut_off(store, "subagent:t1:fork")
    provider = ScriptedProvider([])
    app = create_app(_resumable(provider, []), store=store, titles=False)
    async with app.router.lifespan_context(app), _client(app) as ac:
        assert await store.get_active_run_id("t1") is None
        assert store.checkpointer is not None
        assert await store.checkpointer.load("run-1") is None
        assert _said(await store.session.load("t1")) == ["go"]
        detail = (await ac.get("/api/sessions/t1")).json()
        assert detail["active_run_id"] is None and detail["waiting"] is None
        res = await ac.post("/api/chat/reconnect", params={"session_id": "t1"})
        assert res.json()["detail"]["code"] == "run_not_found"
    assert not provider.calls


async def test_a_restart_saves_a_result_a_kill_left_unsaved() -> None:
    # The run completed (its checkpoint says so), and the process died before
    # the chat was handed it: the result is saved, not dropped with the rest.
    store = ChatStore.in_memory()
    await _cut_off(store, "subagent:t1")
    assert store.checkpointer is not None
    await store.checkpointer.append(
        "run-1",
        [AssistantTextEntry(content="found it")],
        RunHead(agent_name="bot", usage=Usage(), turns=1, status="completed"),
    )
    provider = ScriptedProvider([])
    app = create_app(_resumable(provider, []), store=store, titles=False)
    async with app.router.lifespan_context(app):
        entries = await store.session.load("t1")
        assert [getattr(e, "content", None) for e in entries] == ["go", "found it"]
        assert await store.get_active_run_id("t1") is None
        assert await store.checkpointer.load("run-1") is None
        (last,) = (await store.latest_runs(["t1"])).values()
        assert last.status == "completed"
    assert not provider.calls


async def test_a_restart_saves_an_ordinary_chats_result_a_kill_left_unsaved() -> None:
    # As above, in a chat of the user's own (#730): every later path that
    # meets a completed checkpoint only drops it, so startup saves it first.
    store = ChatStore.in_memory()
    await store.upsert("c1", agent="bot", title="chat")
    assert store.checkpointer is not None
    await store.checkpointer.append(
        "run-1",
        [InputEntry(role="user", content="go"), AssistantTextEntry(content="done")],
        RunHead(
            agent_name="bot",
            usage=Usage(input_tokens=30, output_tokens=7),
            turns=1,
            status="completed",
        ),
    )
    await store.set_active_run_id("c1", "run-1")
    await store.start_run(
        RunRow(
            id="run-1",
            session_id="c1",
            agent="bot",
            source="user",
            status="running",
            error=None,
            started_at=time.time(),
            finished_at=None,
            usage=None,
        )
    )
    provider = ScriptedProvider([])
    app = create_app(_resumable(provider, []), store=store, titles=False)
    async with app.router.lifespan_context(app), _client(app) as ac:
        assert _said(await store.session.load("c1")) == ["go", "done"]
        assert await store.get_active_run_id("c1") is None
        assert await store.checkpointer.load("run-1") is None
        (last,) = (await store.latest_runs(["c1"])).values()
        assert last.status == "completed"
        # Its spend, which only the checkpoint kept, is the record's (#868).
        record = await store.latest_run_for("user")
        assert record is not None and record.usage is not None
        assert (record.usage["input_tokens"], record.usage["output_tokens"]) == (30, 7)
        detail = (await ac.get("/api/sessions/c1")).json()
        assert detail["active_run_id"] is None
    assert not provider.calls


async def test_a_restart_leaves_an_ordinary_chats_cut_off_run_to_its_person() -> None:
    store = ChatStore.in_memory()
    await store.upsert("c1", agent="bot", title="chat")
    assert store.checkpointer is not None
    await store.checkpointer.append(
        "run-1",
        [InputEntry(role="user", content="go")],
        RunHead(agent_name="bot", usage=Usage(), turns=1, status="interrupted"),
    )
    await store.set_active_run_id("c1", "run-1")
    provider = ScriptedProvider([])
    app = create_app(_resumable(provider, []), store=store, titles=False)
    async with app.router.lifespan_context(app):
        assert await store.get_active_run_id("c1") == "run-1"
        assert await store.checkpointer.load("run-1") is not None
        assert await store.session.load("c1") == []
    assert not provider.calls


# --------------------------------------------------------------------------- #
# the model a fork runs on
# --------------------------------------------------------------------------- #


class _Model(Forking):
    """One configured model. A call whose view holds a task (an input the
    agent wrote: a fork's or a fresh child's) takes the second script and is
    recorded under ``views[True]``; any other the first."""

    def __init__(self, model: str, parent: list[Any], fork: list[Any]) -> None:
        super().__init__(parent, fork)
        self.model = model  # type: ignore[misc]
        self.supports_vision = False
        self.max_tokens: int | None = None
        # Per call, the spawn tool's ``model`` description (None: not offered).
        self.helps: dict[bool, list[str | None]] = {False: [], True: []}

    async def stream(
        self, entries: list[TranscriptEntry], **kwargs: Any
    ) -> AsyncIterator[ModelDelta]:
        side = any(isinstance(e, InputEntry) and e.origin == "agent" for e in entries)
        self.views[side].append(list(entries))
        spawn = [
            t["function"]["parameters"]["properties"]
            for t in kwargs.get("tools") or []
            if t["function"]["name"] == "spawn_subagent"
        ]
        self.helps[side].append(
            spawn[0]["model"]["description"] if spawn and "model" in spawn[0] else None
        )
        script = self.fork if side else self.parent
        async for delta in script.stream(entries, **kwargs):
            yield delta


@pytest.fixture
def two_models(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Any]:
    """Serve the default assistant on ``main`` (the default) and ``fast``,
    each one provider whose scripts a test sets: ``serve(main=…, fast=…)``.
    A script under another name makes a provider no model is configured on
    (``serve.providers["side-model"]``), for a ``customize`` hook to use."""
    monkeypatch.chdir(tmp_path)
    providers: dict[str, _Model] = {}
    clients: list[TestClient] = []

    def make(model: str, **_kw: Any) -> _Model:
        return providers[model]

    monkeypatch.setattr(models_module, "provider_from_string", make)
    # The vision tool's provider, for a test that assigns the vision role.
    monkeypatch.setattr(builder_module, "provider_from_string", make)

    def serve(
        customize: Any = None, **scripts: tuple[list[Any], list[Any]]
    ) -> TestClient:
        for name, (parent, fork) in scripts.items():
            providers[f"{name}-model"] = _Model(f"{name}-model", parent, fork)
        path = storage.config_path(tmp_path / "home")
        config = WebConfig(assistant=AssistantConfig(memory=False, followups=False))
        loaded = LoadedConfig(config, path, storage.display_path(path), exists=False)
        runtime = ConfigRuntime(
            deployment=Deployment(workspace=str(tmp_path), home=tmp_path / "home"),
            loaded=loaded,
            store=ChatStore.in_memory(),
            customize=customize,
        )
        app = create_app({}, store=runtime.store, config_runtime=runtime, titles=False)
        client = TestClient(app, base_url="http://localhost").__enter__()
        clients.append(client)
        for name in ("main", "fast"):
            res = client.post(
                "/api/config/models",
                json={
                    "name": name,
                    "model": f"{name}-model",
                    "base_url": "https://gw.example/v1",
                    "api_key": "k",
                },
            )
            assert res.status_code == 201, res.text
        return client

    serve.providers = providers  # type: ignore[attr-defined]
    yield serve
    for client in clients:
        client.__exit__(None, None, None)


def _settled(client: TestClient, sid: str, reports: int) -> Any:
    """``sid``'s one task, once ``sid`` is idle with ``reports`` reports."""
    deps = client.app.state.deps  # type: ignore[attr-defined]
    for _ in range(250):
        if client.portal.call(_reported, deps, sid, reports):  # type: ignore[union-attr]
            (task,) = client.portal.call(deps.store.list_children, sid)  # type: ignore[union-attr]
            return task
        time.sleep(0.02)
    raise AssertionError(f"{sid} never settled with {reports} reports")


def test_a_fork_runs_on_the_model_its_parent_chat_picked(two_models) -> None:
    client = two_models(
        main=([], []),
        fast=(
            [call("spawn_subagent", FORK), text("spawned"), text("noted")],
            [text("forked")],
        ),
    )
    res = client.post("/api/chat", json={"message": "look into X", "model": "fast"})
    assert res.status_code == 200, res.text
    task = _settled(client, res.json()["session_id"], 1)
    assert task.model == "fast"
    assert len(two_models.providers["fast-model"].views[True]) == 1
    assert two_models.providers["main-model"].views[True] == []


def test_a_follow_up_stays_on_the_forks_model_after_the_parent_switches(
    two_models,
) -> None:
    # The fork was spawned on the default; the parent chat moves to fast and
    # sends a follow-up from there. The follow-up's agent is a clone on fast:
    # the task chat's model, the default, must take it back.
    client = two_models(
        main=(
            [call("spawn_subagent", FORK), text("spawned"), text("noted")],
            [text("first"), text("second")],
        ),
        fast=(
            [
                call("send_to_subagent", {"id": "t1", "message": "and more"}),
                text("asked"),
                text("noted again"),
            ],
            [],
        ),
    )
    res = client.post("/api/chat", json={"message": "look into X"})
    sid = res.json()["session_id"]
    task = _settled(client, sid, 1)
    # Pinned to the default by its own id: the default may change meanwhile.
    assert task.model == "main"
    assert (
        client.patch(f"/api/sessions/{sid}", json={"model": "fast"}).status_code == 200
    )
    assert (
        client.post(
            "/api/chat", json={"message": "more", "session_id": sid}
        ).status_code
        == 200
    )
    _settled(client, sid, 2)
    assert len(two_models.providers["main-model"].views[True]) == 2
    assert two_models.providers["fast-model"].views[True] == []


def test_a_fork_stays_on_its_model_when_the_default_changes(two_models) -> None:
    # Neither chat picked a model: the parent follows the default to fast,
    # the fork stays on the one it was spawned on.
    client = two_models(
        main=(
            [call("spawn_subagent", FORK), text("spawned"), text("noted")],
            [text("first"), text("second")],
        ),
        fast=(
            [
                call("send_to_subagent", {"id": "t1", "message": "and more"}),
                text("asked"),
                text("noted again"),
            ],
            [],
        ),
    )
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    _settled(client, sid, 1)
    assert client.put("/api/config/roles", json={"chat": "fast"}).status_code == 200
    res = client.post("/api/chat", json={"message": "more", "session_id": sid})
    assert res.status_code == 200, res.text
    _settled(client, sid, 2)
    assert len(two_models.providers["main-model"].views[True]) == 2
    assert two_models.providers["fast-model"].views[True] == []


def test_a_self_clone_stays_on_the_model_its_parent_chat_picked(two_models) -> None:
    # Under a switch a self-clone is made again from the served agent (the
    # project hook then applies once), which is on the default: the chat's
    # own pick is recorded on the task, as a fork's is.
    from lovia.web import WorkspaceSwitch

    def customize(agent: Agent[Any]) -> Agent[Any]:
        rest = [p for p in agent.plugins if not isinstance(p, Subagents)]
        return agent.clone(plugins=[*rest, Subagents()])

    client = two_models(
        customize=customize,
        main=([], []),
        fast=(
            [call("spawn_subagent", {"prompt": "dig"}), text("ok"), text("noted")],
            [text("dug")],
        ),
    )
    deps = client.app.state.deps  # type: ignore[attr-defined]
    runtime = deps.config_runtime
    deps.workspace_switch = WorkspaceSwitch(
        roots=None, build=runtime.workspace_for, agent_for=runtime.agent_for
    )
    res = client.post("/api/chat", json={"message": "look into X", "model": "fast"})
    assert res.status_code == 200, res.text
    task = _settled(client, res.json()["session_id"], 1)
    assert task.model == "fast"
    assert len(two_models.providers["fast-model"].views[True]) == 1
    assert two_models.providers["main-model"].views[True] == []


# --------------------------------------------------------------------------- #
# a model per spawn
# --------------------------------------------------------------------------- #

KINDS = pytest.mark.parametrize("kind", ["fresh", "fork"])


def _spawn(kind: str, model: str) -> dict[str, Any]:
    args: dict[str, Any] = {"prompt": "dig into X", "model": model}
    return {**args, "context": "fork"} if kind == "fork" else args


def _offered(client: TestClient) -> Any:
    (agent,) = client.app.state.deps.agents.values()  # type: ignore[attr-defined]
    (plugin,) = [p for p in agent.plugins if isinstance(p, Subagents)]
    return plugin.models


@KINDS
def test_a_spawn_runs_on_the_model_it_chose(two_models, kind: str) -> None:
    client = two_models(
        main=(
            [call("spawn_subagent", _spawn(kind, "fast")), text("ok"), text("n")],
            [],
        ),
        fast=([], [text("done on fast")]),
    )
    shown: list[Any] = []

    def run_deps(trigger: Any) -> None:
        if trigger.source.startswith("subagent:"):
            shown.append(trigger.agent.model)

    client.app.state.deps.run_deps = run_deps  # type: ignore[attr-defined]
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    task = _settled(client, sid, 1)
    fast = two_models.providers["fast-model"]
    assert task.model == "fast"
    assert len(fast.views[True]) == 1
    assert two_models.providers["main-model"].views[True] == []
    # The hook sees the task's agent on the model it runs on.
    assert shown == [fast]


@KINDS
def test_a_spawn_on_the_default_leaves_a_parent_on_another_model(
    two_models, kind: str
) -> None:
    # The parent chat runs on fast; the spawn picks main, the default: the
    # task runs there, not on the parent's model.
    client = two_models(
        main=([], [text("done on main")]),
        fast=(
            [call("spawn_subagent", _spawn(kind, "main")), text("ok"), text("n")],
            [],
        ),
    )
    res = client.post("/api/chat", json={"message": "look into X", "model": "fast"})
    task = _settled(client, res.json()["session_id"], 1)
    assert task.model == "main"  # by id, though it is the default
    assert len(two_models.providers["main-model"].views[True]) == 1
    assert two_models.providers["fast-model"].views[True] == []


@KINDS
@pytest.mark.parametrize("change", ["parent", "default"])
def test_a_follow_up_stays_on_the_model_the_spawn_chose(
    two_models, kind: str, change: str
) -> None:
    client = two_models(
        main=(
            [call("spawn_subagent", _spawn(kind, "main")), text("ok"), text("n")],
            [text("first"), text("second")],
        ),
        fast=(
            [
                call("send_to_subagent", {"id": "t1", "message": "and more"}),
                text("asked"),
                text("noted again"),
            ],
            [],
        ),
    )
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    _settled(client, sid, 1)
    # The parent moves to fast: by its own pick, or by following the default.
    if change == "parent":
        res = client.patch(f"/api/sessions/{sid}", json={"model": "fast"})
    else:
        res = client.put("/api/config/roles", json={"chat": "fast"})
    assert res.status_code == 200, res.text
    res = client.post("/api/chat", json={"message": "more", "session_id": sid})
    assert res.status_code == 200, res.text
    _settled(client, sid, 2)
    assert len(two_models.providers["main-model"].views[True]) == 2
    assert two_models.providers["fast-model"].views[True] == []


def test_a_task_whose_own_pick_was_cleared_goes_on_on_the_default(two_models) -> None:
    client = two_models(
        main=(
            [
                call("spawn_subagent", _spawn("fresh", "fast")),
                text("ok"),
                text("n"),
                call("send_to_subagent", {"id": "t1", "message": "and more"}),
                text("asked"),
                text("noted again"),
            ],
            [text("second")],
        ),
        fast=([], [text("first")]),
    )
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    task = _settled(client, sid, 1)
    # Someone sets the task chat back to the default. The parent's follow-up
    # still comes with a clone carrying the profile id as its model.
    res = client.patch(f"/api/sessions/{task.id}", json={"model": None})
    assert res.status_code == 200, res.text
    res = client.post("/api/chat", json={"message": "more", "session_id": sid})
    assert res.status_code == 200, res.text
    _settled(client, sid, 2)
    assert len(two_models.providers["fast-model"].views[True]) == 1
    assert len(two_models.providers["main-model"].views[True]) == 1


def test_a_model_removed_before_the_spawn_is_refused_not_replaced(two_models) -> None:
    client = two_models(
        main=(
            [call("spawn_subagent", _spawn("fresh", "gone")), text("ok"), text("n")],
            [],
        ),
        fast=([], []),
    )
    # A run still offering a model Settings has dropped since it began.
    _offered(client)["gone"] = ""
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    deps = client.app.state.deps  # type: ignore[attr-defined]
    for _ in range(250):
        if client.portal.call(_reported, deps, sid, 1):  # type: ignore[union-attr]
            break
        time.sleep(0.02)
    said = client.portal.call(deps.session.load, sid)  # type: ignore[union-attr]
    assert "no longer configured" in str(
        [e.content for e in said if hasattr(e, "content")]
    )
    assert client.portal.call(deps.store.list_children, sid) == []  # type: ignore[union-attr]
    for provider in two_models.providers.values():
        assert provider.views[True] == []


def test_the_models_on_offer_follow_settings(two_models) -> None:
    client = two_models(main=([], []), fast=([], []))
    assert list(_offered(client)) == ["main", "fast"]
    assert client.delete("/api/config/models/fast").status_code == 200
    assert list(_offered(client)) == []  # one model: nothing to pick
    res = client.post(
        "/api/config/models",
        json={
            "name": "fast",
            "model": "fast-model",
            "base_url": "https://gw.example/v1",
            "api_key": "k",
        },
    )
    assert res.status_code == 201, res.text
    assert list(_offered(client)) == ["main", "fast"]


def _spawn_params(client: TestClient) -> Any:
    """The served assistant's spawn_subagent parameters, as a run gets them."""
    (agent,) = client.app.state.deps.agents.values()  # type: ignore[attr-defined]
    (plugin,) = [p for p in agent.plugins if isinstance(p, Subagents)]
    return client.portal.call(_spawn_tool, plugin).parameters  # type: ignore[union-attr]


def test_each_model_on_offer_is_described(two_models) -> None:
    client = two_models(main=([], []), fast=([], []))
    assert _offered(client) == {
        "main": "main-model; the default",
        "fast": "fast-model",
    }
    res = client.put(
        "/api/config/models/fast",
        json={
            "name": "Fast lane",
            "model": "fast-model",
            "base_url": "https://gw.example/v1",
            "note": "fast and cheap; good for searches and summaries",
        },
    )
    assert res.status_code == 200, res.text
    # The list follows Settings: the agent is rebuilt with the note.
    assert _spawn_params(client)["properties"]["model"]["description"].endswith(
        "\n- main: main-model; the default"
        "\n- fast: fast-model; fast and cheap; good for searches and summaries"
    )
    # The display name is for show only, as Settings says: not sent along.
    assert "Fast lane" not in str(_spawn_params(client))
    assert client.put("/api/config/roles", json={"chat": "fast"}).status_code == 200
    assert _offered(client) == {
        "main": "main-model",
        "fast": (
            "fast-model; the default; fast and cheap; good for searches and summaries"
        ),
    }


def test_one_model_offers_none_and_no_note(two_models) -> None:
    client = two_models(main=([], []), fast=([], []))
    res = client.put(
        "/api/config/models/main",
        json={"model": "main-model", "base_url": "https://x/v1", "note": "deep"},
    )
    assert res.status_code == 200, res.text
    assert client.delete("/api/config/models/fast").status_code == 200
    assert _offered(client) == ()
    params = _spawn_params(client)
    assert "model" not in params["properties"]
    assert "deep" not in str(params)


def _yours(provider: _Model, side: bool = False) -> list[str | None]:
    """Per call on ``side``, the model its spawn tool marks as the run's."""
    marked: list[str | None] = []
    for help in provider.helps[side]:
        lines = [ln for ln in (help or "").splitlines() if " (yours)" in ln]
        marked.append(lines[0][2:].split(" (yours)")[0] if lines else None)
    return marked


def _idle(client: TestClient, sid: str) -> None:
    deps = client.app.state.deps  # type: ignore[attr-defined]
    _until(lambda: client.portal.call(_reported, deps, sid, 0), f"{sid} idle")  # type: ignore[union-attr]


def test_a_chat_sees_the_model_it_runs_on_marked(two_models) -> None:
    client = two_models(main=([text("on main")], []), fast=([text("on fast")], []))
    _idle(client, client.post("/api/chat", json={"message": "hi"}).json()["session_id"])
    res = client.post("/api/chat", json={"message": "hi", "model": "fast"})
    _idle(client, res.json()["session_id"])
    main, fast = two_models.providers["main-model"], two_models.providers["fast-model"]
    assert main.helps[False] == [
        "Which model the subagent runs on; omit it to keep its own (a fork's is "
        "yours). Either context takes any model, but a fork on a model other than "
        "yours cannot reuse your prompt cache.\n"
        "- main (yours): main-model; the default\n"
        "- fast: fast-model"
    ]
    assert _yours(fast) == ["fast"]


def test_a_chat_on_the_default_follows_it_to_the_next_run(two_models) -> None:
    client = two_models(main=([text("on main")], []), fast=([text("on fast")], []))
    sid = client.post("/api/chat", json={"message": "hi"}).json()["session_id"]
    _idle(client, sid)
    assert client.put("/api/config/roles", json={"chat": "fast"}).status_code == 200
    res = client.post("/api/chat", json={"message": "again", "session_id": sid})
    assert res.status_code == 200, res.text
    _idle(client, sid)
    assert _yours(two_models.providers["main-model"]) == ["main"]
    fast = two_models.providers["fast-model"]
    assert fast.helps[False][0].endswith(  # type: ignore[union-attr]
        "\n- main: main-model\n- fast (yours): fast-model; the default"
    )


def _child_spawns(agent: Agent[Any]) -> Agent[Any]:
    """Give the catalog child a Subagents of its own, on the same models."""
    if agent.name == DEFAULT_AGENT_ID:
        return agent
    return agent.clone(plugins=[*agent.plugins, Subagents(models=["main", "fast"])])


@KINDS
def test_a_tasks_own_run_is_marked_with_its_model(two_models, kind: str) -> None:
    # A fork has the parent's spawn tool (refused to it); under default_app a
    # fresh child has none, so this one is given its own.
    client = two_models(
        customize=_child_spawns if kind == "fresh" else None,
        main=(
            [call("spawn_subagent", _spawn(kind, "fast")), text("ok"), text("n")],
            [],
        ),
        fast=([], [text("done on fast")]),
    )
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    _settled(client, sid, 1)
    assert _yours(two_models.providers["main-model"]) == ["main"] * 3
    assert _yours(two_models.providers["fast-model"], side=True) == ["fast"]


@KINDS
async def test_a_deployers_own_models_put_the_first_leg_on_its_model(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # Plain create_app, no configured models: the core's clone carries the
    # chosen model, and nothing is recorded on the task chat.
    from lovia.providers import _REGISTRY

    fast = _Model("fast", [], [text("done on fast")])
    monkeypatch.setitem(_REGISTRY, "sub", lambda model, **_: fast)
    provider = _Model(
        "main",
        [call("spawn_subagent", _spawn(kind, "sub:fast")), text("ok"), text("n")],
        [],
    )
    agent = Agent(
        name="bot",
        model=provider,
        plugins=[Subagents(allow_fork=True, models=["sub:fast"])],
    )
    deps = _app(agent).state.deps
    await deps.store.upsert("p", agent="bot", title="chat")
    await _say(deps, "p", agent, "look into X")
    await _poll(lambda: _reported(deps, "p", 1))
    assert len(fast.views[True]) == 1
    assert provider.views[True] == []
    (task,) = await deps.store.list_children("p")
    assert task.model is None  # no chat models here to record it as


# --------------------------------------------------------------------------- #
# a pick of the default: on the provider the served assistant runs on now
# --------------------------------------------------------------------------- #


@tool(name="push", permission="ask")
async def _push() -> str:
    """Push to the remote."""
    return "pushed"


def _with_push(agent: Agent[Any]) -> Agent[Any]:
    return agent.clone(tools=[*agent.tools, _push])


def _until(check: Any, what: str) -> Any:
    for _ in range(250):
        if got := check():
            return got
        time.sleep(0.02)
    raise AssertionError(f"never {what}")


def _status(client: TestClient, sid: str) -> str | None:
    runs = client.get("/api/runs").json()
    return next((r["status"] for r in runs if r["session_id"] == sid), None)


async def _open(deps: Any, sid: str, model: str) -> None:
    await deps.store.upsert(sid, agent=DEFAULT_AGENT_ID, title="chat", model=model)
    await _say(deps, sid, deps.agents[DEFAULT_AGENT_ID], "go")


@pytest.mark.parametrize("kind", ["fresh", "fork", "chat"])
def test_a_waiting_run_resumes_on_its_pick_now_the_default(
    two_models, kind: str
) -> None:
    # A run on fast suspends on an approval, kept with the agent it was
    # handed, built on main; Settings make fast the default meanwhile.
    asks = [call("push", {}, call_id="c1"), text("done")]
    if kind == "chat":
        client = two_models(customize=_with_push, main=([], []), fast=(asks, []))
    else:
        client = two_models(
            customize=_with_push,
            main=([call("spawn_subagent", _spawn(kind, "fast")), text("ok")], []),
            fast=([text("noted")], asks),
        )
    deps = client.app.state.deps  # type: ignore[attr-defined]
    deps.suspend_after = 0.2
    portal = client.portal
    assert portal is not None
    if kind == "chat":
        sid = waiting = "c"
        portal.call(_open, deps, sid, "fast")
    else:
        res = client.post("/api/chat", json={"message": "look into X"})
        sid = res.json()["session_id"]
        (task,) = _until(lambda: portal.call(deps.store.list_children, sid), "spawned")
        waiting = task.id
    _until(lambda: _status(client, waiting) == "waiting", "suspended")
    assert client.put("/api/config/roles", json={"chat": "fast"}).status_code == 200
    res = client.post(
        "/api/chat/approve",
        json={"session_id": waiting, "call_id": "c1", "decision": "approve"},
    )
    assert res.json()["resumed"] is True
    if kind == "chat":
        _until(lambda: _status(client, sid) is None, "finished")
    else:
        _settled(client, sid, 1)
    side = kind != "chat"
    assert len(two_models.providers["fast-model"].views[side]) == 2
    assert two_models.providers["main-model"].views[side] == []


@KINDS
def test_a_spawn_held_by_run_deps_runs_on_its_pick_now_the_default(
    two_models, kind: str
) -> None:
    client = two_models(
        main=([call("spawn_subagent", _spawn(kind, "fast")), text("ok")], []),
        fast=([text("noted")], [text("done on fast")]),
    )
    entered, release = threading.Event(), asyncio.Event()

    async def run_deps(trigger: Any) -> None:
        if trigger.source.startswith("subagent:"):
            entered.set()
            await release.wait()

    client.app.state.deps.run_deps = run_deps  # type: ignore[attr-defined]
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    assert entered.wait(5)
    assert client.put("/api/config/roles", json={"chat": "fast"}).status_code == 200
    client.portal.call(release.set)  # type: ignore[union-attr]
    task = _settled(client, sid, 1)
    assert task.model == "fast"
    assert len(two_models.providers["fast-model"].views[True]) == 1
    assert two_models.providers["main-model"].views[True] == []


def test_a_spawn_on_the_default_moves_a_customized_child_onto_it(two_models) -> None:
    # A customize hook put the catalog child on a provider of its own; a
    # spawn that picks the default runs there instead.
    def customize(agent: Agent[Any]) -> Agent[Any]:
        if agent.name.endswith(SUBAGENT_SUFFIX):
            return agent.clone(model=two_models.providers["side-model"])
        return agent

    client = two_models(
        customize=customize,
        main=(
            [call("spawn_subagent", _spawn("fresh", "main")), text("ok"), text("n")],
            [text("done on main")],
        ),
        fast=([], []),
        side=([], []),
    )
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    task = _settled(client, sid, 1)
    assert task.model == "main"
    assert len(two_models.providers["main-model"].views[True]) == 1
    assert two_models.providers["side-model"].views[True] == []


def test_a_chat_and_its_fork_stay_on_a_customized_assistants_provider(
    two_models,
) -> None:
    # The hook put the assistant itself elsewhere. A chat that picked nothing
    # runs there; its fork, pinned to the default by id, runs where it did.
    def customize(agent: Agent[Any]) -> Agent[Any]:
        if agent.name == DEFAULT_AGENT_ID:
            return agent.clone(model=two_models.providers["side-model"])
        return agent

    client = two_models(
        customize=customize,
        main=([], []),
        fast=([], []),
        side=(
            [call("spawn_subagent", FORK), text("spawned"), text("noted")],
            [text("forked")],
        ),
    )
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    task = _settled(client, sid, 1)
    assert task.model == "main"
    side = two_models.providers["side-model"]
    assert (len(side.views[False]), len(side.views[True])) == (3, 1)
    assert two_models.providers["main-model"].views == {False: [], True: []}


def test_a_pick_of_the_default_leaves_the_served_assistant_as_it_is(
    two_models,
) -> None:
    client = two_models(main=([text("hi")], []), fast=([], []))
    # With a vision model the assistant has a describe_image tool to keep.
    assert client.put("/api/config/roles", json={"vision": "fast"}).status_code == 200
    deps = client.app.state.deps  # type: ignore[attr-defined]
    served = deps.agents[DEFAULT_AGENT_ID]
    assert DESCRIBE_IMAGE in [t.name for t in served.tools]
    shown: list[Agent[Any]] = []
    deps.run_deps = lambda trigger: shown.append(trigger.agent)
    res = client.post("/api/chat", json={"message": "hi", "model": "main"})
    assert res.status_code == 200, res.text
    (agent,) = shown
    assert agent.model is served.model
    assert agent.context_policy is served.context_policy
    assert [id(t) for t in agent.tools] == [id(t) for t in served.tools]
    assert len(two_models.providers["main-model"].views[False]) == 1


def test_an_unattended_run_shows_its_hook_the_chats_model(two_models) -> None:
    # A run nobody sent: a process's exit notice, a schedule bound to the chat.
    from functools import partial

    from lovia.web.notify import notify_chat
    from lovia.web.scheduler import Scheduler

    from .test_scheduler import _row

    client = two_models(
        main=([], []), fast=([text("hi"), text("noted"), text("on time")], [])
    )
    deps = client.app.state.deps  # type: ignore[attr-defined]
    shown: list[tuple[str, Any]] = []

    def run_deps(trigger: Any) -> None:
        shown.append((trigger.source.split(":")[0], trigger.agent.model))

    deps.run_deps = run_deps
    res = client.post("/api/chat", json={"message": "hi", "model": "fast"})
    sid = res.json()["session_id"]
    _idle(client, sid)
    notice = partial(
        notify_chat, deps, sid, "build done", origin="process", source="process:x"
    )
    client.portal.call(notice)  # type: ignore[union-attr]
    _idle(client, sid)

    async def fire() -> None:
        row = _row(id="s", agent=DEFAULT_AGENT_ID, session_id=sid)
        await deps.store.add_schedule(row)
        await Scheduler(deps).run_due()

    client.portal.call(fire)  # type: ignore[union-attr]
    _idle(client, sid)
    fast = two_models.providers["fast-model"]
    assert shown == [("user", fast), ("process", fast), ("schedule", fast)]
