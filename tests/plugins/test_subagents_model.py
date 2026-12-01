"""Tests for the Subagents plugin's ``models``: a spawn may put its child on
another model, fresh or fork, and every later leg of the task stays there."""

from __future__ import annotations

from typing import Any

import pytest

from lovia import Agent, InMemorySession, RunContext, Runner, Subagents
from lovia.messages import ToolCall
from lovia.plugins.subagents import _FORK_HEAD
from lovia.providers import _REGISTRY
from lovia.transcript import ToolResultEntry, TranscriptEntry

from ..scripted_provider import ScriptedProvider, batch, call, text
from .test_subagents_fork import _FRESH_PROMPT, Captured, _spawn_tool

FAST, SLOW = "sub:fast", "sub:slow"


@pytest.fixture
def models(monkeypatch: pytest.MonkeyPatch) -> dict[str, ScriptedProvider]:
    """``sub:<name>`` resolves to ``models[<name>]``: which provider a call
    went to says which model it ran on."""
    made: dict[str, ScriptedProvider] = {}
    monkeypatch.setitem(_REGISTRY, "sub", lambda model, **_: made[model])
    return made


def _results(entries: list[TranscriptEntry]) -> dict[str, str]:
    return {e.call_id: e.output for e in entries if isinstance(e, ToolResultEntry)}


def _said(provider: ScriptedProvider) -> list[str]:
    """The user-side messages of each call ``provider`` answered, joined."""
    return [
        " | ".join(str(m.content) for m in msgs if m.role == "user")
        for msgs in provider.calls
    ]


# --------------------------------------------------------------------------- #
# schema
# --------------------------------------------------------------------------- #

_FORK_PROMPT = (
    "The task for the subagent. A fresh one sees nothing else — include every "
    "fact and constraint it needs; a fork already has this conversation. Say "
    "what its final report should contain."
)
_CONTEXT = {
    "type": "string",
    "enum": ["fresh", "fork"],
    "description": (
        '"fresh" (default): a new subagent that sees only your prompt — for '
        "independent work, and for work that needs an independent judgment "
        '(reviews, checks). "fork": you yourself, going on from this '
        "conversation as it stood before your current turn, then your prompt "
        "— for work that builds on what is established here, or several "
        "branches from the same point. Not for a second opinion: a fork "
        "shares your assumptions."
    ),
}


async def _surface(plugin: Subagents) -> tuple[Any, str | None, str]:
    ctx: RunContext[Any] = RunContext(deps=None, entries=[], agent=Agent(name="a"))
    inst = await plugin.setup(ctx)
    spawn = next(t for t in inst.tools if t.name == "spawn_subagent")
    return spawn.parameters, inst.instructions, spawn.description


async def test_no_models_leaves_the_spawn_tool_as_it_was() -> None:
    def schema(**props: Any) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": props,
            "required": ["prompt"],
            "additionalProperties": False,
        }

    off, on = await _surface(Subagents()), await _surface(Subagents(fork=True))
    assert off[0] == schema(prompt={"type": "string", "description": _FRESH_PROMPT})
    assert on[0] == schema(
        prompt={"type": "string", "description": _FORK_PROMPT}, context=_CONTEXT
    )
    # Instructions and description never depend on the models.
    for fork in (False, True):
        _, instructions, description = await _surface(Subagents(fork=fork))
        offered = await _surface(Subagents(fork=fork, models=[FAST]))
        assert (instructions, description) == offered[1:]


def test_one_model_given_as_a_string_is_one_model() -> None:
    assert Subagents(models="sub:fast").models == ("sub:fast",)


async def test_models_are_offered_as_an_enum_independent_of_context() -> None:
    plain = (await _spawn_tool(Subagents(models=[SLOW, FAST]))).parameters
    assert plain["properties"]["model"] == {
        "type": "string",
        "enum": [SLOW, FAST],
        "description": "Which model the subagent runs on; omit it to keep its own.",
    }
    assert plain["required"] == ["prompt"]
    forking = (await _spawn_tool(Subagents(fork=True, models=[FAST]))).parameters
    help = forking["properties"]["model"]["description"]
    assert "Either context takes any model" in help
    assert "full price" in help and "use a fresh subagent" in help
    assert forking["properties"]["context"] == _CONTEXT


# --------------------------------------------------------------------------- #
# the child runs on the chosen model
# --------------------------------------------------------------------------- #


def _spawning(args: dict[str, Any]) -> ScriptedProvider:
    """The parent: spawn with ``args``, wait for it, finish."""
    return ScriptedProvider(
        [
            batch(("spawn_subagent", args, "c_s"), ("wait_subagents", {}, "c_w")),
            text("final"),
        ]
    )


async def test_a_fresh_clone_runs_on_the_chosen_model(models) -> None:
    models["fast"] = ScriptedProvider([text("fast did it")])
    parent = Agent(
        name="main",
        model=_spawning({"prompt": "dig", "model": FAST}),
        plugins=[Subagents(models=[FAST, SLOW])],
    )
    result = await Runner.run(parent, "go")
    assert "fast did it" in _results(result.entries)["c_w"]
    assert _said(models["fast"]) == ["dig"]


async def test_a_catalog_agent_runs_on_the_chosen_model(models) -> None:
    models["fast"] = ScriptedProvider([text("fast did it")])
    researcher = Agent(name="researcher", model=ScriptedProvider([]))
    parent = Agent(
        name="main",
        model=_spawning({"prompt": "dig", "agent": "researcher", "model": FAST}),
        plugins=[Subagents([researcher], models=[FAST])],
    )
    result = await Runner.run(parent, "go")
    assert "fast did it" in _results(result.entries)["c_w"]
    assert "researcher" in _results(result.entries)["c_s"]
    assert _said(models["fast"]) == ["dig"]


async def test_a_fork_on_another_model_is_still_a_guarded_fork(models) -> None:
    models["fast"] = ScriptedProvider(
        [call("spawn_subagent", {"prompt": "deeper"}, call_id="f1"), text("forked")]
    )
    parent_model = ScriptedProvider(
        [
            text("hi"),
            batch(
                ("spawn_subagent", {"prompt": "dig", "context": "fork", "model": FAST}),
                ("wait_subagents", {}, "c_w"),
            ),
            text("final"),
        ]
    )
    parent = Agent(
        name="main", model=parent_model, plugins=[Subagents(fork=True, models=[FAST])]
    )
    session = InMemorySession()
    await Runner.run(parent, "hello", session=session, session_id="s")
    result = await Runner.run(parent, "go", session=session, session_id="s")
    assert "forked" in _results(result.entries)["c_w"]
    first, second = models["fast"].calls
    # The parent's conversation, then its task: on fast, not the parent's model.
    assert [m.content for m in first if m.role != "system"][:2] == ["hello", "hi"]
    assert first[-1].content == _FORK_HEAD + "dig"
    assert "cannot start or manage subagents" in str(second[-1].content)
    assert len(parent_model.calls) == 3


async def test_a_model_not_on_offer_spawns_nothing_and_names_the_offer(
    models,
) -> None:
    run_child = Captured()
    parent = Agent(
        name="main",
        model=ScriptedProvider(
            [call("spawn_subagent", {"prompt": "dig", "model": "sub:huge"}), text("ok")]
        ),
        plugins=[Subagents(models=[FAST, SLOW], run_child=run_child)],
    )
    result = await Runner.run(parent, "go")
    (out,) = _results(result.entries).values()
    assert out == (
        "Nothing spawned: unknown model 'sub:huge' (available: sub:fast, sub:slow)."
    )
    assert run_child.specs == []


async def test_the_model_reaches_run_child_on_every_kind(models) -> None:
    run_child = Captured()
    parent = Agent(
        name="main",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "a", "model": FAST}),
                    ("spawn_subagent", {"prompt": "b", "context": "fork"}),
                    (
                        "spawn_subagent",
                        {"prompt": "c", "context": "fork", "model": SLOW},
                    ),
                    ("wait_subagents", {}),
                ),
                text("final"),
            ]
        ),
        plugins=[Subagents(fork=True, models=[FAST, SLOW], run_child=run_child)],
    )
    await Runner.run(parent, "go")
    fresh, fork, fork_slow = sorted(run_child.specs, key=lambda s: s.prompt[-1])
    assert (fresh.model, fresh.agent.model, fresh.context) == (FAST, FAST, "fresh")
    assert (fork.model, fork.agent.model) == (None, parent.model)
    assert (fork_slow.model, fork_slow.agent.model) == (SLOW, SLOW)
    assert fork_slow.context == "fork" and fork_slow.agent.name == "main"


# --------------------------------------------------------------------------- #
# follow-ups stay on it
# --------------------------------------------------------------------------- #


async def test_a_follow_up_in_process_stays_on_the_chosen_model(models) -> None:
    models["fast"] = ScriptedProvider([text("first"), text("second")])
    researcher = Agent(name="researcher", model=ScriptedProvider([]))
    parent = Agent(
        name="main",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "dig", "model": FAST}),
                    ("wait_subagents", {}, "c_w1"),
                ),
                batch(
                    ("send_to_subagent", {"id": "t1", "message": "more"}),
                    ("wait_subagents", {}, "c_w2"),
                ),
                text("final"),
            ]
        ),
        plugins=[Subagents([researcher], models=[FAST])],
    )
    result = await Runner.run(parent, "go")
    assert "second" in _results(result.entries)["c_w2"]
    assert _said(models["fast"]) == ["dig", "dig | more"]


def _two_runs(plugin: Subagents) -> tuple[Agent[Any], InMemorySession]:
    parent = Agent(
        name="main",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "dig", "model": FAST}),
                    ("wait_subagents", {}),
                ),
                text("first run"),
                batch(
                    ("send_to_subagent", {"id": "t1", "message": "more"}),
                    ("wait_subagents", {}),
                ),
                text("second run"),
            ]
        ),
        plugins=[plugin],
    )
    return parent, InMemorySession()


async def test_a_task_an_earlier_run_spawned_goes_on_on_its_model() -> None:
    run_child = Captured()
    parent, session = _two_runs(Subagents(models=[FAST, SLOW], run_child=run_child))
    await Runner.run(parent, "go", session=session, session_id="s")
    await Runner.run(parent, "again", session=session, session_id="s")
    first, follow_up = run_child.specs
    assert follow_up.continues and follow_up.spawn_id == first.spawn_id
    assert (follow_up.model, follow_up.agent.model) == (FAST, FAST)


async def test_a_recalled_model_no_longer_on_offer_is_not_honoured() -> None:
    run_child = Captured()
    plugin = Subagents(models=[FAST, SLOW], run_child=run_child)
    parent, session = _two_runs(plugin)
    await Runner.run(parent, "go", session=session, session_id="s")
    # The next run's agent offers fast no more.
    narrowed = Subagents(models=[SLOW], run_child=run_child)
    await Runner.run(
        parent.clone(plugins=[narrowed]), "again", session=session, session_id="s"
    )
    _, follow_up = run_child.specs
    assert follow_up.continues
    assert (follow_up.model, follow_up.agent.model) == (None, parent.model)


async def test_a_fork_recalled_with_its_model_is_still_guarded() -> None:
    run_child = Captured()
    parent = Agent(
        name="main",
        model=ScriptedProvider(
            [
                batch(
                    (
                        "spawn_subagent",
                        {"prompt": "dig", "context": "fork", "model": SLOW},
                    ),
                    ("wait_subagents", {}),
                ),
                text("first run"),
                batch(
                    ("send_to_subagent", {"id": "t1", "message": "more"}),
                    ("wait_subagents", {}),
                ),
                text("second run"),
            ]
        ),
        plugins=[Subagents(fork=True, models=[SLOW], run_child=run_child)],
    )
    session = InMemorySession()
    await Runner.run(parent, "go", session=session, session_id="s")
    await Runner.run(parent, "again", session=session, session_id="s")
    _, follow_up = run_child.specs
    assert follow_up.context == "fork" and follow_up.model == SLOW
    assert follow_up.agent.model == SLOW
    guard = follow_up.agent.tool_guardrails[-1]
    ctx: RunContext[Any] = RunContext(deps=None, entries=[], agent=follow_up.agent)
    denied = guard(ToolCall(id="x", name="spawn_subagent", arguments="{}"), {}, ctx)
    assert getattr(denied, "action", None) == "deny"
