"""Tests for the Subagents plugin's ``models``: a spawn may put its child on
another model, fresh or fork, and every later leg of the task stays there."""

from __future__ import annotations

from typing import Any

import pytest

from lovia import Agent, RunContext, Runner, Subagents
from lovia.stores import InMemorySession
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


async def _surface(plugin: Subagents) -> tuple[Any, str | None, str]:
    ctx: RunContext[Any] = RunContext(deps=None, entries=[], agent=Agent(name="a"))
    inst = await plugin.setup(ctx)
    spawn = next(t for t in inst.tools if t.name == "spawn_subagent")
    return spawn.parameters, inst.instructions, spawn.description


async def test_no_models_leaves_the_spawn_tool_as_it_was() -> None:
    off = await _surface(Subagents())
    assert off[0] == {
        "type": "object",
        "properties": {"prompt": {"type": "string", "description": _FRESH_PROMPT}},
        "required": ["prompt"],
        "additionalProperties": False,
    }
    # Models add their parameter and change nothing else.
    for allow_fork in (False, True):
        params, instructions, description = await _surface(
            Subagents(allow_fork=allow_fork)
        )
        offered = await _surface(Subagents(allow_fork=allow_fork, models=[FAST]))
        assert (instructions, description) == offered[1:]
        props = dict(offered[0]["properties"])
        assert props.pop("model")["enum"] == [FAST]
        assert {**offered[0], "properties": props} == params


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
    forking = (await _spawn_tool(Subagents(allow_fork=True, models=[FAST]))).parameters
    help = forking["properties"]["model"]["description"]
    assert "Either context takes any model" in help and "prompt cache" in help
    # The way out, a fresh subagent with the background in its prompt, is
    # told once: in the context parameter.
    assert '"fresh"' not in help
    assert '"fresh"' in forking["properties"]["context"]["description"]


async def test_a_plain_list_keeps_the_schema_exactly() -> None:
    # Pinned verbatim: notes add to the description, a list never does.
    fresh = (await _spawn_tool(Subagents(models=[FAST]))).parameters
    assert fresh["properties"]["model"]["description"] == (
        "Which model the subagent runs on; omit it to keep its own."
    )
    forking = (await _spawn_tool(Subagents(allow_fork=True, models=[FAST]))).parameters
    assert forking["properties"]["model"]["description"] == (
        "Which model the subagent runs on; omit it to keep its own (a fork's "
        "is yours). Either context takes any model, but a fork on a model "
        "other than yours cannot reuse your prompt cache."
    )
    # A mapping with no notes is the list.
    for allow_fork in (False, True):
        plain = await _surface(Subagents(allow_fork=allow_fork, models=[SLOW, FAST]))
        bare = await _surface(
            Subagents(allow_fork=allow_fork, models={SLOW: "", FAST: " "})
        )
        assert bare == plain


async def test_notes_list_each_model_on_a_line_in_the_mapping_order() -> None:
    plugin = Subagents(models={SLOW: "deep reasoning", FAST: "fast and cheap"})
    model = (await _spawn_tool(plugin)).parameters["properties"]["model"]
    assert model == {
        "type": "string",
        "enum": [SLOW, FAST],
        "description": (
            "Which model the subagent runs on; omit it to keep its own.\n"
            f"- {SLOW}: deep reasoning\n"
            f"- {FAST}: fast and cheap"
        ),
    }
    forking = Subagents(allow_fork=True, models={FAST: "fast and cheap"})
    help = (await _spawn_tool(forking)).parameters["properties"]["model"]["description"]
    assert help.endswith(f"your prompt cache.\n- {FAST}: fast and cheap")


async def test_a_model_without_a_note_is_offered_not_listed() -> None:
    plugin = Subagents(models={SLOW: "", FAST: "fast and cheap"})
    model = (await _spawn_tool(plugin)).parameters["properties"]["model"]
    assert model["enum"] == [SLOW, FAST]
    assert model["description"] == (
        "Which model the subagent runs on; omit it to keep its own.\n"
        f"- {FAST}: fast and cheap"
    )


def test_a_note_is_kept_to_one_line() -> None:
    # Folded, not cut: every word the deployer wrote stays, on one line.
    plugin = Subagents(models={FAST: "  fast\nand   cheap;\n\tgood for summaries "})
    assert plugin.models == {FAST: "fast and cheap; good for summaries"}
    assert Subagents(models={FAST: "x" * 1000}).models == {FAST: "x" * 1000}


async def test_a_mapping_refuses_a_model_not_on_offer(models) -> None:
    run_child = Captured()
    parent = Agent(
        name="main",
        model=ScriptedProvider(
            [call("spawn_subagent", {"prompt": "dig", "model": "sub:huge"}), text("ok")]
        ),
        plugins=[Subagents(models={FAST: "fast", SLOW: ""}, run_child=run_child)],
    )
    result = await Runner.run(parent, "go")
    (out,) = _results(result.entries).values()
    assert out == (
        "Nothing spawned: unknown model 'sub:huge' (available: sub:fast, sub:slow)."
    )
    assert run_child.specs == []


# --------------------------------------------------------------------------- #
# the model the run is on
# --------------------------------------------------------------------------- #


async def _model_help(plugin: Subagents) -> str:
    return (await _spawn_tool(plugin)).parameters["properties"]["model"]["description"]


async def test_the_runs_own_model_is_marked_on_its_note_line() -> None:
    plugin = Subagents(
        models={SLOW: "deep reasoning", FAST: "fast and cheap"},
        current_model=lambda _: FAST,
    )
    assert await _model_help(plugin) == (
        "Which model the subagent runs on; omit it to keep its own.\n"
        f"- {SLOW}: deep reasoning\n"
        f"- {FAST} (yours): fast and cheap"
    )


async def test_the_runs_own_model_without_a_note_gets_a_line_in_its_place() -> None:
    plugin = Subagents(
        models={SLOW: "", FAST: "fast and cheap"}, current_model=lambda _: SLOW
    )
    assert await _model_help(plugin) == (
        "Which model the subagent runs on; omit it to keep its own.\n"
        f"- {SLOW} (yours)\n"
        f"- {FAST}: fast and cheap"
    )
    # No notes at all: its line is the only one.
    plain = Subagents(
        allow_fork=True, models=[SLOW, FAST], current_model=lambda _: FAST
    )
    assert await _model_help(plain) == (
        "Which model the subagent runs on; omit it to keep its own (a fork's "
        "is yours). Either context takes any model, but a fork on a model "
        "other than yours cannot reuse your prompt cache.\n"
        f"- {FAST} (yours)"
    )
    assert (await _spawn_tool(plain)).parameters["properties"]["model"]["enum"] == [
        SLOW,
        FAST,
    ]


def _raises(_: RunContext[Any]) -> str:
    raise RuntimeError("no idea")


@pytest.mark.parametrize(
    "current", [_raises, lambda _: "sub:huge", lambda _: None, lambda _: object()]
)
async def test_no_model_on_offer_marks_none_and_the_run_goes_on(current) -> None:
    for offered in ([SLOW, FAST], {SLOW: "deep reasoning", FAST: ""}):
        unset = await _surface(Subagents(allow_fork=True, models=offered))
        got = await _surface(
            Subagents(allow_fork=True, models=offered, current_model=current)
        )
        assert got == unset
    parent = Agent(
        name="main",
        model=ScriptedProvider([text("ok")]),
        plugins=[Subagents(models=[FAST], current_model=current)],
    )
    assert (await Runner.run(parent, "go")).output == "ok"


class _Seeing(ScriptedProvider):
    """Records the ``model`` parameter's description each call is offered."""

    def __init__(self, script: list[Any]) -> None:
        super().__init__(script)
        self.helps: list[str] = []

    async def stream(self, entries: list[TranscriptEntry], **kwargs: Any) -> Any:
        (spawn,) = [
            t for t in kwargs["tools"] if t["function"]["name"] == "spawn_subagent"
        ]
        self.helps.append(
            spawn["function"]["parameters"]["properties"]["model"]["description"]
        )
        async for delta in super().stream(entries, **kwargs):
            yield delta


async def test_current_model_is_asked_with_the_runs_context(models) -> None:
    # The recipe for an agent whose model is one of the names.
    models["fast"] = seeing = _Seeing([text("ok")])
    parent = Agent(
        name="main",
        model=FAST,
        plugins=[
            Subagents(models=[SLOW, FAST], current_model=lambda ctx: ctx.agent.model)
        ],
    )
    assert (await Runner.run(parent, "go")).output == "ok"
    assert seeing.helps == [
        f"Which model the subagent runs on; omit it to keep its own.\n- {FAST} (yours)"
    ]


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
        name="main",
        model=parent_model,
        plugins=[Subagents(allow_fork=True, models=[FAST])],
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


async def test_a_model_that_is_no_string_is_refused_like_any_other(models) -> None:
    # A list is unhashable: asking a mapping whether it holds one would raise.
    parent = Agent(
        name="main",
        model=ScriptedProvider(
            [call("spawn_subagent", {"prompt": "dig", "model": [FAST]}), text("ok")]
        ),
        plugins=[Subagents(models={FAST: "fast and cheap"})],
    )
    result = await Runner.run(parent, "go")
    (out,) = _results(result.entries).values()
    assert out.startswith("Nothing spawned: unknown model")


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
        plugins=[Subagents(allow_fork=True, models=[FAST, SLOW], run_child=run_child)],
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


@pytest.mark.parametrize("kept", [True, False])
async def test_a_mapping_filters_a_recalled_model_by_its_names(kept: bool) -> None:
    run_child = Captured()
    parent, session = _two_runs(Subagents(models={FAST: "f"}, run_child=run_child))
    await Runner.run(parent, "go", session=session, session_id="s")
    offer = {FAST: "fast", SLOW: "slow"} if kept else {SLOW: "slow"}
    again = Subagents(models=offer, run_child=run_child)
    await Runner.run(
        parent.clone(plugins=[again]), "again", session=session, session_id="s"
    )
    _, follow_up = run_child.specs
    assert follow_up.continues and follow_up.model == (FAST if kept else None)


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
        plugins=[Subagents(allow_fork=True, models=[SLOW], run_child=run_child)],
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
