"""A running task's send_to_parent under lovia.web: delivered to the chat that
spawned it the way a report is, from whichever agent the task runs as — a
catalog child on the model its spawn chose, a self-clone made again, a fork
resumed after a suspension."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, RunContext, Subagents, tool  # noqa: E402
from lovia.plugins.subagents import SubagentMessage  # noqa: E402
from lovia.transcript import InputEntry, ToolResultEntry, TranscriptEntry  # noqa: E402
from lovia.web import create_app  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402
from lovia.web.subagents import subagent_deliver  # noqa: E402

from ..plugins.test_subagents_fork import Forking  # noqa: E402
from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_subagent_fork import (  # noqa: E402, F401  (two_models: a fixture)
    FORK,
    _reported,
    _say,
    _settled,
    two_models,
)
from .test_subagents import GatedProvider, _app, _none, _poll, _task_of  # noqa: E402
from .test_supervisor import _client, _wait_run  # noqa: E402

_TEXT = "[subagent t1: message] agent=researcher spawn=ab12\nStuck: A or B?"


def _message(session_id: str | None) -> SubagentMessage:
    return SubagentMessage(
        id="t1", agent="researcher", session_id=session_id, text=_TEXT
    )


def _messages(entries: list[TranscriptEntry]) -> list[str]:
    return [
        e.content
        for e in entries
        if isinstance(e, InputEntry)
        and e.origin == "subagent"
        and isinstance(e.content, str)
        and ": message]" in e.content
    ]


def _results(entries: list[TranscriptEntry]) -> dict[str, str]:
    return {e.call_id: e.output for e in entries if isinstance(e, ToolResultEntry)}


# --------------------------------------------------------------------------- #
# delivery
# --------------------------------------------------------------------------- #


async def test_a_message_is_injected_into_a_live_run() -> None:
    gate = asyncio.Event()
    provider = ScriptedProvider([text("first"), text("read it")])
    agent = Agent(name="bot", model=GatedProvider(provider, gate))
    deps = _app(agent).state.deps
    await deps.store.upsert("s1", agent="bot", title="chat")
    await _say(deps, "s1", agent, "hi")
    ctrl = deps.supervisor.get("s1")
    assert ctrl is not None
    await subagent_deliver(deps)(_message("s1"))
    assert bool(ctrl.mailbox)  # into the live run, read at its next turn
    gate.set()
    await _poll(lambda: _none(deps.supervisor.get("s1")))
    assert _messages(await deps.session.load("s1")) == [_TEXT]


async def test_a_message_wakes_an_idle_chat() -> None:
    agent = Agent(name="bot", model=ScriptedProvider([text("answered")]))
    deps = _app(agent).state.deps
    await deps.store.upsert("s2", agent="bot", title="chat")
    await subagent_deliver(deps)(_message("s2"))
    await _poll(lambda: _none(deps.supervisor.get("s2")))
    assert _messages(await deps.session.load("s2")) == [_TEXT]
    run = await deps.store.latest_run_for("subagent-message:t1")
    assert run is not None and run.status == "completed"
    assert await deps.store.latest_run_for("subagent-report:t1") is None


async def test_a_message_no_run_can_take_is_kept_in_the_chat(monkeypatch) -> None:
    """Refused by the chat's run_deps hook, or at the run cap past every
    retry: shown in the chat and read with its next message, never dropped."""
    from lovia.web import notify
    from lovia.web.errors import WebError

    def refuse(trigger: Any) -> Any:
        raise RuntimeError("no tenant")

    agent = Agent(name="bot", model=ScriptedProvider([]))
    deps = create_app(
        agent, store=ChatStore.in_memory(), titles=False, run_deps=refuse
    ).state.deps
    await deps.store.upsert("s3", agent="bot", title="chat")
    await subagent_deliver(deps)(_message("s3"))
    assert _messages(await deps.session.load("s3")) == [_TEXT]
    assert await deps.store.latest_run_for("subagent-message:t1") is None

    deps = _app(agent).state.deps
    await deps.store.upsert("s4", agent="bot", title="chat")

    async def full(**_kw: Any) -> Any:
        raise WebError(429, "too_many_runs", "full")

    monkeypatch.setattr(deps.supervisor, "start", full)
    monkeypatch.setattr(notify, "_RETRY_DELAYS", (0.0, 0.0))
    await subagent_deliver(deps)(_message("s4"))
    assert _messages(await deps.session.load("s4")) == [_TEXT]


async def test_a_message_to_a_chat_that_is_gone_is_refused_to_its_sender() -> None:
    """The task is still running and can say it in its report; a report to
    a gone chat has nobody left to tell."""
    from lovia.plugins.subagents import SubagentReport

    deps = _app(Agent(name="bot", model=ScriptedProvider([]))).state.deps
    with pytest.raises(RuntimeError, match="gone"):
        await subagent_deliver(deps)(_message("missing"))
    report = SubagentReport(
        id="t1",
        agent="researcher",
        prompt="p",
        session_id="missing",
        result=None,
        error=None,
        text="[subagent t1: done] agent=researcher spawn=ab12\nok",
    )
    await subagent_deliver(deps)(report)  # dropped quietly


def test_the_chat_recognises_the_message_the_core_writes() -> None:
    """The chat draws a message as a card by matching the head the core
    writes (static/js/chat/subagent-report.js), and never as a report."""
    import re
    import time
    from pathlib import Path

    from lovia.plugins.subagents import _Record
    from lovia.reliability import CancelToken
    from lovia.steering import Mailbox

    js = Path(__file__).parents[2] / "lovia/web/static/js/chat/subagent-report.js"
    source = js.read_text()
    message = re.compile(re.search(r"const MESSAGE = /(.+)/;", source).group(1))  # type: ignore[union-attr]
    report = re.compile(re.search(r"const REPORT = /(.+)/;", source).group(1))  # type: ignore[union-attr]
    rec = _Record(
        id="t1",
        spawn_id="0a1b2c3d4e5f",
        agent_name="lovia.sub",
        prompt="p",
        token=CancelToken(),
        mailbox=Mailbox(),
        started=time.monotonic(),
    )
    ctx: RunContext[Any] = RunContext(deps=None, entries=[], agent=Agent(name="a"))
    send = Subagents()._sender(rec, ctx)
    asyncio.run(send("Which **branch**?\nmain or dev"))
    (queued,) = ctx.mailbox.pending()
    assert queued.origin == "subagent"
    m = message.match(str(queued.content))
    assert m is not None
    assert m.groups() == (
        "t1",
        "lovia.sub",
        "0a1b2c3d4e5f",
        "Which **branch**?\nmain or dev",
    )
    assert report.match(str(queued.content)) is None


# --------------------------------------------------------------------------- #
# the agent a task runs as has the tool, bound to its task
# --------------------------------------------------------------------------- #

_SEND = call("send_to_parent", {"message": "halfway"}, call_id="c_send")


def _sent(client: Any, sid: str, task: Any) -> None:
    deps = client.app.state.deps
    parent = client.portal.call(deps.session.load, sid)
    (message,) = _messages(parent)
    assert message.startswith("[subagent t1: message] agent=")
    assert message.endswith("\nhalfway")
    own = client.portal.call(deps.session.load, task.id)
    assert _results(own)["c_send"].startswith("Delivered to your parent")


def test_a_catalog_child_on_the_model_its_spawn_chose_messages_its_parent(
    two_models,  # noqa: F811  (the fixture)
) -> None:
    # The task runs the served catalog child put on that model, not the
    # clone the plugin handed over.
    client = two_models(
        main=(
            [
                call("spawn_subagent", {"prompt": "dig", "model": "fast"}),
                text("ok"),
                text("n"),
                text("n"),
            ],
            [],
        ),
        fast=([], [_SEND, text("done on fast")]),
    )
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    task = _settled(client, sid, 2)
    assert task.model == "fast"
    _sent(client, sid, task)


def test_a_self_clone_made_again_messages_its_parent(
    two_models,  # noqa: F811  (the fixture)
) -> None:
    # Under a switch a self-clone is made again from the served agent.
    from lovia.web import WorkspaceSwitch

    def customize(agent: Agent[Any]) -> Agent[Any]:
        rest = [p for p in agent.plugins if not isinstance(p, Subagents)]
        return agent.clone(plugins=[*rest, Subagents()])

    client = two_models(
        customize=customize,
        main=(
            [
                call("spawn_subagent", {"prompt": "dig"}),
                text("ok"),
                text("n"),
                text("n"),
            ],
            [_SEND, text("dug")],
        ),
    )
    deps = client.app.state.deps  # type: ignore[attr-defined]
    runtime = deps.config_runtime
    deps.workspace_switch = WorkspaceSwitch(
        roots=None, build=runtime.workspace_for, agent_for=runtime.agent_for
    )
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    task = _settled(client, sid, 2)
    _sent(client, sid, task)


async def test_a_fork_messages_its_parent_after_a_suspension() -> None:
    @tool(permission="ask")
    async def push() -> str:
        """Push to the remote."""
        return "pushed"

    provider = Forking(
        [call("spawn_subagent", FORK), text("spawned"), text("n"), text("n")],
        fork=[
            call("push", {}, call_id="c_push"),
            call("send_to_parent", {"message": "pushed; deploy?"}, call_id="c_send"),
            text("done"),
        ],
    )
    agent = Agent(
        name="bot", model=provider, tools=[push], plugins=[Subagents(allow_fork=True)]
    )
    app = create_app(
        agent, store=ChatStore.in_memory(), titles=False, suspend_after=0.2
    )
    deps = app.state.deps
    async with _client(app) as ac:
        await deps.store.upsert("p", agent="bot", title="chat")
        await _say(deps, "p", agent, "go")
        task = await _task_of(deps, "p")
        await _wait_run(ac, task.id, status="waiting")
        assert deps.supervisor.kept(task.id) is not None  # suspended here
        res = await ac.post(
            "/api/chat/approve",
            json={"session_id": task.id, "call_id": "c_push", "decision": "approve"},
        )
        assert res.json()["resumed"] is True
        await _poll(lambda: _reported(deps, "p", 2))
    (message,) = _messages(await deps.session.load("p"))
    assert message.startswith("[subagent t1: message] agent=bot spawn=")
    assert message.endswith("\npushed; deploy?")
    own = _results(await deps.session.load(task.id))
    assert own["c_send"].startswith("Delivered to your parent")
