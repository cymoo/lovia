"""Tests for the Subagents plugin's fork: a child that is the current agent,
going on from the parent's conversation as it stood before the spawning turn."""

from __future__ import annotations

from typing import Any, AsyncIterator

import pytest

from lovia import Agent, InMemorySession, RunContext, Runner, Subagents
from lovia.checkpointer import CheckpointOptions
from lovia.context import ClearToolResults, Compaction
from lovia.exceptions import RunCancelled
from lovia.messages import ToolCall, assistant, system, user
from lovia.plugins.subagents import _FORK_HEAD, ChildSpec
from lovia.runtime.result import RunResult
from lovia.stores.checkpointer import InMemoryCheckpointer
from lovia.tools import tool
from lovia.context.state import CompactionState
from lovia.session import STATE_META_KEY
from lovia.transcript import (
    AssistantTextEntry,
    InputEntry,
    ModelDelta,
    ToolCallEntry,
    ToolResultEntry,
    TranscriptEntry,
)

from ..scripted_provider import ScriptedProvider, batch, call, text


def _is_fork(entries: list[TranscriptEntry]) -> bool:
    return any(
        isinstance(e, InputEntry)
        and isinstance(e.content, str)
        and e.content.startswith(_FORK_HEAD)
        for e in entries
    )


class Forking:
    """One provider for a parent and its forks (a fork is a clone of the
    same agent, so it shares the model): a call whose view holds a fork's
    task takes the fork script, any other the parent's. Records each call's
    entries and tool names, per side."""

    name = "forking"
    model = None
    supports_json_schema = False

    def __init__(self, parent: list[Any], fork: list[Any] | None = None) -> None:
        self.parent = ScriptedProvider(parent)
        self.fork = ScriptedProvider(fork or [])
        self.views: dict[bool, list[list[TranscriptEntry]]] = {False: [], True: []}
        self.tools: dict[bool, list[list[str]]] = {False: [], True: []}

    async def stream(
        self, entries: list[TranscriptEntry], **kwargs: Any
    ) -> AsyncIterator[ModelDelta]:
        side = _is_fork(entries)
        self.views[side].append(list(entries))
        self.tools[side].append(
            [t["function"]["name"] for t in kwargs.get("tools") or []]
        )
        script = self.fork if side else self.parent
        async for delta in script.stream(entries, **kwargs):
            yield delta


@tool
def note() -> str:
    """Take a note."""
    return "noted"


def _results(entries: list[TranscriptEntry]) -> dict[str, str]:
    return {e.call_id: e.output for e in entries if isinstance(e, ToolResultEntry)}


def _turn_start(entries: list[TranscriptEntry], call_id: str) -> int:
    """Where the turn that made call ``call_id`` begins in ``entries``."""
    return next(
        i
        for i, e in enumerate(entries)
        if isinstance(e, ToolCallEntry) and e.call_id == call_id
    )


class Captured:
    """A ``run_child`` that keeps each spec and answers at once."""

    def __init__(self) -> None:
        self.specs: list[ChildSpec] = []

    async def __call__(self, spec: ChildSpec) -> RunResult:
        self.specs.append(spec)
        done = Agent(name="done", model=ScriptedProvider([text("child done")]))
        return await Runner.run(done, "x")


# --------------------------------------------------------------------------- #
# schema
# --------------------------------------------------------------------------- #


async def _spawn_tool(plugin: Subagents) -> Any:
    ctx: RunContext[Any] = RunContext(deps=None, entries=[], agent=Agent(name="a"))
    inst = await plugin.setup(ctx)
    return next(t for t in inst.tools if t.name == "spawn_subagent")


_FRESH_PROMPT = (
    "The full, self-contained task for the subagent: the goal, what done "
    "looks like, what to leave alone, and what its final report must "
    "contain. It sees nothing else — include every fact and constraint it "
    "needs."
)


def test_the_old_fork_keyword_is_gone() -> None:
    with pytest.raises(TypeError):
        Subagents(fork=True)  # type: ignore[call-arg]
    assert Subagents(allow_fork=True).allow_fork


async def test_fork_off_leaves_the_spawn_schema_as_it_was() -> None:
    plain = await _spawn_tool(Subagents())
    assert plain.parameters == {
        "type": "object",
        "properties": {"prompt": {"type": "string", "description": _FRESH_PROMPT}},
        "required": ["prompt"],
        "additionalProperties": False,
    }
    two = [Agent(name="a"), Agent(name="b")]
    catalog = await _spawn_tool(Subagents(two))
    assert catalog.parameters["required"] == ["agent", "prompt"]
    assert catalog.parameters["properties"]["agent"]["description"] == (
        "Which subagent to spawn."
    )
    assert "context" not in catalog.parameters["properties"]


async def test_fork_on_offers_the_context_parameter() -> None:
    two = [Agent(name="a"), Agent(name="b")]
    spawn = await _spawn_tool(Subagents(two, allow_fork=True))
    props = spawn.parameters["properties"]
    assert props["context"]["enum"] == ["fresh", "fork"]
    # agent is required of fresh spawns only, which the schema cannot say.
    assert spawn.parameters["required"] == ["prompt"]
    assert "a fork already has this conversation" in props["prompt"]["description"]
    # What a fork costs is told where the model picks one.
    assert "whole conversation" in props["context"]["description"]


# --------------------------------------------------------------------------- #
# what a fork starts from
# --------------------------------------------------------------------------- #


async def test_forks_of_one_turn_get_the_body_before_it() -> None:
    run_child = Captured()
    policy = Compaction()
    provider = Forking(
        [
            text("hi"),  # the earlier run
            call("note", {}, call_id="c_note"),
            batch(
                ("spawn_subagent", {"prompt": "A", "context": "fork"}, "c_a"),
                ("spawn_subagent", {"prompt": "B", "context": "fork"}, "c_b"),
                ("wait_subagents", {}, "c_wait"),
            ),
            text("final"),
        ]
    )
    parent = Agent(
        name="main",
        instructions="Be brief.",
        model=provider,
        tools=[note],
        plugins=[Subagents(allow_fork=True, run_child=run_child)],
    )
    session = InMemorySession()
    await Runner.run(parent, "hello", session=session, session_id="s")
    history = await session.load("s")
    result = await Runner.run(
        parent,
        "go",
        session=session,
        session_id="s",
        extra_instructions="Extra.",
        context_policy=policy,
    )
    assert result.output == "final"

    body = [*history, *result.entries[: _turn_start(result.entries, "c_a")]]
    a, b = run_child.specs
    assert a.seed is not None and b.seed is not None
    assert a.seed.entries == body == b.seed.entries
    assert a.seed.context_state == b.seed.context_state
    assert a.seed.context_state is not b.seed.context_state  # copies
    # Without the runner's own system prompt.
    assert a.seed.entries[0] == InputEntry(role="user", content="hello", origin="user")
    assert a.seed.extra_instructions == "Extra."
    assert a.seed.context_policy is policy
    assert a.context == "fork" and not a.continues
    assert a.prompt == _FORK_HEAD + "A"
    # The current agent itself, with one guardrail more.
    assert a.agent.name == "main"
    assert a.agent.tool_guardrails[:-1] == parent.tool_guardrails
    assert a.agent.plugins == parent.plugins


async def test_a_caller_supplied_opening_is_kept_whole() -> None:
    # A caller's leading system input and an opening that ends in assistant
    # text: only the loop's record of the turn tells that text from output.
    run_child = Captured()
    parent = Agent(
        name="main",
        model=Forking(
            [
                batch(
                    ("spawn_subagent", {"prompt": "go", "context": "fork"}, "c_f"),
                    ("wait_subagents", {}, "c_wait"),
                ),
                text("final"),
            ]
        ),
        # No instructions anywhere: the runner adds no system head of its own.
        plugins=[Subagents(allow_fork=True, run_child=run_child, instructions="")],
    )
    opening = [system("House rules."), user("q"), assistant("an earlier answer")]
    result = await Runner.run(parent, opening)
    (spec,) = run_child.specs
    assert spec.seed is not None
    assert spec.seed.entries == result.entries[:3]
    assert spec.seed.entries[0] == InputEntry(role="system", content="House rules.")
    assert spec.seed.entries[2].content == "an earlier answer"  # type: ignore[union-attr]


async def test_the_forks_first_view_is_the_parents_last_one_plus_its_task() -> None:
    provider = Forking(
        [
            call("note", {}, call_id="c_note"),
            batch(
                ("spawn_subagent", {"prompt": "dig", "context": "fork"}, "c_f"),
                ("wait_subagents", {}, "c_wait"),
            ),
            text("final"),
        ],
        fork=[text("dug")],
    )
    parent = Agent(
        name="main",
        instructions="Be brief.",
        model=provider,
        tools=[note],
        plugins=[Subagents(allow_fork=True)],
    )
    result = await Runner.run(parent, "go", extra_instructions="Extra.")
    assert result.output == "final"
    assert "dug" in _results(result.entries)["c_wait"]

    spawning = provider.views[False][1]
    first = provider.views[True][0]
    assert first[:-1] == spawning
    assert first[-1] == InputEntry(
        role="user", content=_FORK_HEAD + "dig", origin="agent"
    )
    assert provider.tools[True][0] == provider.tools[False][1]


async def test_a_fork_keeps_the_compaction_decisions_the_parent_had_made() -> None:
    # A decision the policy would not make again here (the conversation is far
    # under any threshold): only the carried state can account for it.
    decided = CompactionState()
    decided.cleared.add("c_old")
    carried: dict[str, Any] = {}
    decided.save(carried)
    session = InMemorySession()
    await session.append(
        "s",
        [
            InputEntry(role="user", content="earlier"),
            ToolCallEntry(call_id="c_old", name="note", arguments="{}"),
            ToolResultEntry(call_id="c_old", output="OLD-RESULT"),
            AssistantTextEntry(content="done"),
        ],
        meta={STATE_META_KEY: carried},
    )
    provider = Forking(
        [
            batch(
                ("spawn_subagent", {"prompt": "dig", "context": "fork"}, "c_f"),
                ("wait_subagents", {}, "c_wait"),
            ),
            text("final"),
        ],
        fork=[text("dug")],
    )
    parent = Agent(
        name="main", model=provider, tools=[note], plugins=[Subagents(allow_fork=True)]
    )
    await Runner.run(parent, "go", session=session, session_id="s")

    spawning = provider.views[False][0]
    first = provider.views[True][0]
    assert "OLD-RESULT" not in _results(spawning)["c_old"]  # the parent's view
    assert first[:-1] == spawning
    assert "OLD-RESULT" not in _results(first)["c_old"]


async def test_a_fork_whose_task_crosses_the_threshold_compacts_and_runs() -> None:
    big = "alpha beta " * 800  # ~2.2K estimated tokens

    @tool
    def fetch() -> str:
        """Fetch the data."""
        return big

    policy = Compaction(
        context_window=100_000,
        compact_at=5_000,
        compact_to=4_000,
        keep_recent_tokens=200,
        reserve_output_tokens=0,
        stages=[ClearToolResults(keep_last=0)],
    )
    provider = Forking(
        [
            call("fetch", {}, call_id="c_fetch"),
            batch(
                (
                    "spawn_subagent",
                    {"prompt": "gamma delta " * 1_200, "context": "fork"},
                    "c_f",
                ),
                ("wait_subagents", {}, "c_wait"),
            ),
            text("final"),
        ],
        fork=[text("forked")],
    )
    parent = Agent(
        name="main",
        instructions="Be brief.",
        model=provider,
        tools=[fetch],
        plugins=[Subagents(allow_fork=True)],
    )
    result = await Runner.run(parent, "go", context_policy=policy)
    assert result.output == "final"
    assert "forked" in _results(result.entries)["c_wait"]
    # The parent sent the result whole; the fork, past the threshold with its
    # task, cleared it (with the policy the parent run had) before its call.
    assert _results(provider.views[False][1])["c_fetch"] == big
    assert _results(provider.views[True][0])["c_fetch"] != big


# --------------------------------------------------------------------------- #
# what a fork may not do
# --------------------------------------------------------------------------- #


async def test_a_fork_is_refused_subagent_tools_and_handoffs_and_goes_on() -> None:
    other = Agent(name="other", model=ScriptedProvider([]))
    provider = Forking(
        [
            batch(
                ("spawn_subagent", {"prompt": "dig", "context": "fork"}, "c_f"),
                ("wait_subagents", {}, "c_wait"),
            ),
            text("final"),
        ],
        fork=[
            batch(
                ("spawn_subagent", {"prompt": "deeper"}, "f1"),
                ("wait_subagents", {}, "f2"),
                ("send_to_subagent", {"id": "t1", "message": "hi"}, "f3"),
                ("cancel_subagent", {"id": "t1"}, "f4"),
                ("transfer_to_other", {}, "f5"),
            ),
            text("still here"),
        ],
    )
    parent = Agent(
        name="main",
        model=provider,
        handoffs=[other],
        plugins=[Subagents(allow_fork=True)],
    )
    result = await Runner.run(parent, "go")
    assert result.output == "final"
    assert "still here" in _results(result.entries)["c_wait"]
    refused = _results(provider.views[True][1])
    for call_id in ("f1", "f2", "f3", "f4"):
        assert "cannot start or manage subagents" in refused[call_id]
    assert "cannot transfer the conversation" in refused["f5"]


async def test_a_fork_cannot_name_an_agent() -> None:
    researcher = Agent(name="researcher", model=ScriptedProvider([]))
    parent = Agent(
        name="main",
        model=Forking(
            [
                call(
                    "spawn_subagent",
                    {"prompt": "dig", "context": "fork", "agent": "researcher"},
                    call_id="c_f",
                ),
                text("final"),
            ]
        ),
        plugins=[Subagents([researcher], allow_fork=True)],
    )
    result = await Runner.run(parent, "go")
    out = _results(result.entries)["c_f"]
    assert out.startswith("Nothing spawned") and "a fork is always you" in out


async def test_a_follow_up_to_a_fork_is_still_a_guarded_fork() -> None:
    provider = Forking(
        [
            batch(
                ("spawn_subagent", {"prompt": "dig", "context": "fork"}, "c_f"),
                ("wait_subagents", {}, "c_w1"),
            ),
            batch(
                ("send_to_subagent", {"id": "t1", "message": "and more"}, "c_s"),
                ("wait_subagents", {}, "c_w2"),
            ),
            text("final"),
        ],
        fork=[
            text("first"),
            call("spawn_subagent", {"prompt": "deeper"}, call_id="f1"),
            text("second"),
        ],
    )
    parent = Agent(name="main", model=provider, plugins=[Subagents(allow_fork=True)])
    result = await Runner.run(parent, "go")
    assert result.output == "final"
    assert "second" in _results(result.entries)["c_w2"]
    leg_two = provider.views[True][-1]
    assert "cannot start or manage subagents" in _results(leg_two)["f1"]


async def test_a_fork_an_earlier_run_spawned_is_continued_as_one() -> None:
    run_child = Captured()
    parent = Agent(
        name="main",
        model=Forking(
            [
                batch(
                    ("spawn_subagent", {"prompt": "dig", "context": "fork"}, "c_f"),
                    ("wait_subagents", {}, "c_w"),
                ),
                text("first run"),
                batch(
                    ("send_to_subagent", {"id": "t1", "message": "more"}, "c_s"),
                    ("wait_subagents", {}, "c_w2"),
                ),
                text("second run"),
            ]
        ),
        plugins=[Subagents(allow_fork=True, run_child=run_child)],
    )
    session = InMemorySession()
    await Runner.run(parent, "go", session=session, session_id="s")
    await Runner.run(parent, "again", session=session, session_id="s")
    first, follow_up = run_child.specs
    assert follow_up.continues and follow_up.context == "fork"
    assert follow_up.seed is None and follow_up.prompt == "more"
    assert follow_up.spawn_id == first.spawn_id
    guard = follow_up.agent.tool_guardrails[-1]
    ctx: RunContext[Any] = RunContext(deps=None, entries=[], agent=follow_up.agent)
    denied = guard(ToolCall(id="x", name="spawn_subagent", arguments="{}"), {}, ctx)
    assert getattr(denied, "action", None) == "deny"


# --------------------------------------------------------------------------- #
# resume
# --------------------------------------------------------------------------- #


async def test_a_fork_spawn_left_pending_runs_on_resume_from_the_same_point() -> None:
    @tool(parallel=False)
    def halt(ctx: RunContext[Any]) -> str:
        """Stop the run."""
        ctx.cancel_token.cancel("stopped")
        return "halted"

    provider = Forking(
        [
            call("note", {}, call_id="c_note"),
            batch(
                ("halt", {}, "c_halt"),
                ("spawn_subagent", {"prompt": "dig", "context": "fork"}, "c_f"),
            ),
            call("wait_subagents", {}, call_id="c_wait"),
            text("final"),
        ],
        fork=[text("dug")],
    )
    parent = Agent(
        name="main",
        instructions="Be brief.",
        model=provider,
        tools=[note, halt],
        plugins=[Subagents(allow_fork=True)],
    )
    cp = InMemoryCheckpointer()
    with pytest.raises(RunCancelled):
        await Runner.run(parent, "go", checkpoint=CheckpointOptions(cp, "r1"))
    snapshot = await cp.load("r1")
    assert snapshot is not None
    turn = _turn_start(list(snapshot.entries), "c_halt")
    assert snapshot.output_step["turn"] == turn
    assert "c_f" not in _results(list(snapshot.entries))  # still pending

    result = await Runner.run(parent, [], checkpoint=CheckpointOptions(cp, "r1"))
    assert result.output == "final"
    first = provider.views[True][0]
    assert first[1:-1] == list(snapshot.entries)[:turn]
