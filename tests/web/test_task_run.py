"""``is_task_run()``: a plugin tells, as its run starts, whether the run is in
a background task chat — a subagent's, fresh or fork — or one of the
person's own. A fork runs the served agent itself, so only the run can tell."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, PluginInstance, Subagents, tool  # noqa: E402
from lovia.run_context import RunContext  # noqa: E402
from lovia.transcript import ModelDelta, TranscriptEntry  # noqa: E402
from lovia.web import create_app, is_task_run  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..plugins.test_subagents_fork import Forking  # noqa: E402
from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_subagent_fork import FORK, _reported, _resumable, _say, _start_fork  # noqa: E402
from .test_subagents import _app, _poll, _task_of  # noqa: E402
from .test_supervisor import _client, _wait_run  # noqa: E402


@tool
def capture_todo(item: str) -> str:
    """Note a to-do of the person's."""
    return "noted"


@dataclass
class Capture:
    """Gives its run the capture tool, except in a task run; notes what
    ``is_task_run()`` said in each run, by chat."""

    name: str = "capture"
    seen: list[tuple[str, bool]] = field(default_factory=list)

    async def setup(self, ctx: RunContext[Any]) -> PluginInstance:
        task = is_task_run()
        self.seen.append((ctx.session_id or "", task))
        return PluginInstance() if task else PluginInstance(tools=[capture_todo])


class Tools:
    """Delegates to ``inner``; notes the tool names each call was offered."""

    name = "tools"
    model = None
    supports_json_schema = False

    def __init__(self, inner: ScriptedProvider) -> None:
        self.inner = inner
        self.offered: list[list[str]] = []

    async def stream(
        self, entries: list[TranscriptEntry], **kwargs: Any
    ) -> AsyncIterator[ModelDelta]:
        self.offered.append([t["function"]["name"] for t in kwargs.get("tools") or []])
        async for delta in self.inner.stream(entries, **kwargs):
            yield delta


def test_outside_a_served_run_it_is_false() -> None:
    assert is_task_run() is False


async def test_a_fresh_task_runs_as_a_task_and_its_parent_does_not() -> None:
    capture = Capture()
    child_model = Tools(ScriptedProvider([text("found")]))
    child = Agent(name="researcher", model=child_model, plugins=[capture])
    agent = Agent(
        name="bot",
        model=ScriptedProvider(
            [call("spawn_subagent", {"prompt": "dig"}), text("spawned"), text("noted")]
        ),
        plugins=[capture, Subagents(child)],
    )
    deps = _app(agent).state.deps
    await deps.store.upsert("p", agent="bot", title="chat")
    await _say(deps, "p", agent, "look into X")
    await _poll(lambda: _reported(deps, "p", 1))

    task = await _task_of(deps, "p")
    # The person's turn and the report's run in the parent; the task's own.
    assert capture.seen.count(("p", False)) == 2
    assert [t for sid, t in capture.seen if sid == task.id] == [True]
    assert child_model.offered and all(
        "capture_todo" not in names for names in child_model.offered
    )


async def test_a_fork_runs_as_a_task_though_it_is_the_served_agent() -> None:
    capture = Capture()
    provider = Forking(
        [call("spawn_subagent", FORK), text("spawned"), text("noted")],
        fork=[text("found X")],
    )
    agent = Agent(
        name="bot", model=provider, plugins=[capture, Subagents(allow_fork=True)]
    )
    deps = _app(agent).state.deps
    await deps.store.upsert("p", agent="bot", title="chat")
    await _say(deps, "p", agent, "look into X")
    await _poll(lambda: _reported(deps, "p", 1))

    task = await _task_of(deps, "p")
    assert [t for sid, t in capture.seen if sid == task.id] == [True]
    assert {t for sid, t in capture.seen if sid == "p"} == {False}
    assert all("capture_todo" in names for names in provider.tools[False])
    assert provider.tools[True] and all(
        "capture_todo" not in names for names in provider.tools[True]
    )


async def test_a_follow_up_to_a_finished_task_runs_as_a_task() -> None:
    capture = Capture()
    provider = Forking(
        [
            call("spawn_subagent", FORK),
            text("spawned"),
            text("noted"),
            call("send_to_subagent", {"id": "t1", "message": "and more"}),
            text("asked"),
            text("noted again"),
        ],
        fork=[text("first"), text("second")],
    )
    agent = Agent(
        name="bot", model=provider, plugins=[capture, Subagents(allow_fork=True)]
    )
    deps = _app(agent).state.deps
    await deps.store.upsert("p", agent="bot", title="chat")
    await _say(deps, "p", agent, "look into X")
    await _poll(lambda: _reported(deps, "p", 1))
    await _say(deps, "p", agent, "and more?")
    await _poll(lambda: _reported(deps, "p", 2))

    task = await _task_of(deps, "p")
    assert [t for sid, t in capture.seen if sid == task.id] == [True, True]
    assert {t for sid, t in capture.seen if sid == "p"} == {False}


async def test_a_resumed_task_run_is_still_a_task_run() -> None:
    # Answered after the supervisor let go of the suspended run: the resume
    # starts the run anew (start_resume), and it is still the task chat's.
    capture = Capture()
    provider = ScriptedProvider([call("push", {}, call_id="c1"), text("done")])
    agent = _resumable(provider, [])
    agent = agent.clone(plugins=[capture, *agent.plugins])
    app = create_app(
        agent, store=ChatStore.in_memory(), titles=False, suspend_after=0.2
    )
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
    assert capture.seen == [("t1", True), ("t1", True)]
