"""The Goal plugin: an answer is sent back while the chat's goal is active."""

from __future__ import annotations

import json
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, Runner  # noqa: E402
from lovia.messages import user  # noqa: E402
from lovia.stores import InMemorySession  # noqa: E402
from lovia.transcript import (  # noqa: E402
    InputEntry,
    ToolCallEntry,
    ToolResultEntry,
    TranscriptEntry,
)
from lovia.web import ChatStore, Goal  # noqa: E402
from lovia.web import builder  # noqa: E402
from lovia.web.api.agents import agent_info  # noqa: E402
from lovia.web.goal import GOAL_ROUNDS, _user_directed, goal_from_entries  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402

OBJECTIVE = "every test passes"


def _goal(status: str = "active", call_id: str | None = None) -> Any:
    args = {"objective": OBJECTIVE, "status": status}
    return call("update_goal", args, call_id=call_id or f"g-{status}")


def _agent(script: list[Any], **overrides: Any) -> Agent[Any]:
    return Agent(
        name="a", model=ScriptedProvider(script), plugins=[Goal()], **overrides
    )


async def test_an_answer_is_sent_back_until_the_goal_is_settled() -> None:
    agent = _agent(
        [_goal(), text("done, I think"), _goal("complete"), text("12 passed")]
    )
    result = await Runner.run(agent, "make the tests pass")

    assert result.output == "12 passed"
    (feedback,) = [m for m in result.messages if m.origin == "runtime"]
    assert feedback.text.startswith(f"The goal is still active: {OBJECTIVE}")


async def test_no_goal_no_send_back() -> None:
    result = await Runner.run(_agent([text("hello")]), "hi")
    assert result.turns == 1


async def test_out_of_rounds_the_answer_stands_and_the_goal_waits() -> None:
    session = InMemorySession()
    agent = _agent(
        [_goal(), text("one"), text("two"), text("three"), _goal("blocked"), text("x")],
        output_continue_limit=1,
    )
    first = await Runner.run(agent, "go", session=session, session_id="s")
    # One round, then the answer stands rather than failing the run.
    assert first.output == "two"

    # The goal is the chat's: the next message's run is held to it too.
    second = await Runner.run(agent, "and?", session=session, session_id="s")
    assert second.output == "x"
    assert [m.origin for m in second.messages if m.origin == "runtime"] == ["runtime"]

    # Blocked settles it: nothing is sent back until it is active again.
    agent = agent.clone(model=ScriptedProvider([text("waiting on you")]))
    third = await Runner.run(agent, "hm", session=session, session_id="s")
    assert third.turns == 1


@pytest.mark.parametrize("origin", ["agent", "scheduler"])
async def test_a_run_someone_else_instructed_is_not_held_to_it(origin: str) -> None:
    session = InMemorySession()
    agent = _agent([_goal(), text("one"), text("two")], output_continue_limit=0)
    await Runner.run(agent, "go", session=session, session_id="s")

    # A fork's task or a scheduled instruction, on the chat's transcript: it
    # can read the goal, not change it, and its answer is not sent back.
    script = [_goal("complete"), call("get_goal", {}, call_id="r"), text("one file")]
    agent = agent.clone(model=ScriptedProvider(script), output_continue_limit=3)
    result = await Runner.run(
        agent,
        [user("look at one file", origin=origin)],
        session=session,
        session_id="s",
    )
    refused, read = [m.text for m in result.messages if m.role == "tool"]
    assert "only a run they started changes it" in refused
    assert read == f"Goal (active): {OBJECTIVE}"
    assert result.turns == 3

    # The user's next run is still held to the goal they set.
    agent = agent.clone(
        model=ScriptedProvider([text("so?"), text("still on it")]),
        output_continue_limit=1,
    )
    result = await Runner.run(agent, "and?", session=session, session_id="s")
    assert result.output == "still on it"


async def test_get_goal_with_none_set() -> None:
    agent = _agent([call("get_goal", {}, call_id="r"), text("none")])
    result = await Runner.run(agent, "what is the goal?")
    (read,) = [m.text for m in result.messages if m.role == "tool"]
    assert read == "No goal has been set in this chat."


def test_a_report_does_not_change_whose_run_it_is() -> None:
    asked = InputEntry(role="user", content="go", origin="user")
    report = InputEntry(role="user", content="child done", origin="subagent")
    nudge = InputEntry(role="user", content="keep going", origin="runtime")
    assert _user_directed([asked, report, nudge])
    # Any other origin instructs — a plugin's own name, or none on record.
    for origin in ("agent", "automation", None):
        task = InputEntry(role="user", content="task", origin=origin)
        assert not _user_directed([asked, task, report])
    assert not _user_directed([])


def _write(
    call_id: str, status: str, *, result: bool | None, objective: str = OBJECTIVE
) -> list[TranscriptEntry]:
    """An ``update_goal`` call; ``result``: ok, an error, or ``None`` for none."""
    args = json.dumps({"objective": objective, "status": status})
    entries: list[TranscriptEntry] = [
        ToolCallEntry(call_id=call_id, name="update_goal", arguments=args)
    ]
    if result is not None:
        entries.append(
            ToolResultEntry(call_id=call_id, output="…", is_error=not result)
        )
    return entries


def test_the_goal_is_the_newest_write_that_succeeded() -> None:
    active = _write("c1", "active", result=True)
    assert goal_from_entries([]) is None
    assert goal_from_entries(active).status == "active"  # type: ignore[union-attr]
    # An errored write, one with no result yet, and one that does not parse
    # leave the earlier goal standing.
    for later in (
        _write("c2", "complete", result=False),
        _write("c2", "complete", result=None),
        _write("c2", "finished", result=True),
        _write("c2", "complete", result=True, objective=" "),
    ):
        goal = goal_from_entries([*active, *later])
        assert goal is not None and goal.status == "active"
    # A provider may reuse a call id: each call is judged by its own result.
    reused = [*active, *_write("c1", "complete", result=False)]
    assert goal_from_entries(reused).status == "active"  # type: ignore[union-attr]
    done = [*active, *_write("c2", "complete", result=True)]
    assert goal_from_entries(done).status == "complete"  # type: ignore[union-attr]
    # Within one turn too: both calls, then both results, in the same order.
    (set_call, set_ok) = _write("c1", "active", result=True)
    (end_call, end_failed) = _write("c1", "complete", result=False)
    same_turn = [set_call, end_call, set_ok, end_failed]
    assert goal_from_entries(same_turn).status == "active"  # type: ignore[union-attr]
    # Another tool's call under that id takes its own result with it.
    other = ToolCallEntry(call_id="c1", name="shell", arguments="{}")
    mixed = [set_call, other, set_ok, end_failed]
    assert goal_from_entries(mixed).status == "active"  # type: ignore[union-attr]


async def test_an_empty_objective_is_refused() -> None:
    blank = call("update_goal", {"objective": "  "}, call_id="g0")
    result = await Runner.run(_agent([blank, text("ok")]), "go")
    (refused,) = [m for m in result.messages if m.role == "tool"]
    assert "a goal needs an objective" in refused.text
    assert result.turns == 2  # no goal was set, so the answer stands


def test_lovia_web_serves_it_with_rounds_to_spare(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.chdir(tmp_path)
    agent = builder.build_agent(
        builder.Deployment(), ChatStore.in_memory(), ScriptedProvider([])
    )
    assert any(isinstance(p, Goal) for p in agent.plugins)
    assert agent.output_continue_limit == GOAL_ROUNDS == 15
    assert agent_info("lovia", agent).goal
    assert not agent_info("bot", Agent(name="bot", model=ScriptedProvider([]))).goal
    # Likewise the Scheduling plugin's start_session, which `/worktree` needs.
    assert agent_info("lovia", agent).start_session
    assert not agent_info(
        "bot", Agent(name="bot", model=ScriptedProvider([]))
    ).start_session
