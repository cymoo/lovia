"""Tests for the small DX wrappers: Agent.run/.run_sync/.stream, Runner.run_sync,
@tool(strict=True), Annotated parameter metadata, and friendly error hints.
"""

from __future__ import annotations

from typing import Annotated

import pytest
from pydantic import BaseModel, Field

from lovia import (
    Agent,
    CheckpointOptions,
    RunBudget,
    RunContext,
    Runner,
    Todo,
    tool,
)
from lovia.exceptions import (
    LoviaError,
    OutputValidationError,
    UserError,
)
from lovia.checkpointer import RunHead
from lovia.messages import Usage
from lovia.stores import InMemoryCheckpointer, InMemorySession
from lovia.tracing import InMemoryTracer
from lovia.transcript import InputEntry

from .scripted_provider import ScriptedProvider, call, text


@pytest.mark.asyncio
async def test_agent_run_instance_method() -> None:
    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="a", model=provider)
    result = await agent.run("hello")
    assert result.output == "hi"


@pytest.mark.asyncio
async def test_agent_stream_instance_method() -> None:
    provider = ScriptedProvider([text("ok")])
    agent = Agent(name="a", model=provider)
    handle = agent.stream("hello")
    events = [e async for e in handle]
    assert any(type(e).__name__ == "RunCompleted" for e in events)


def test_runner_run_sync_smoke() -> None:
    provider = ScriptedProvider([text("ok")])
    agent = Agent(name="a", model=provider)
    result = Runner.run_sync(agent, "hi")
    assert result.output == "ok"


def test_agent_run_sync_smoke() -> None:
    provider = ScriptedProvider([text("ok")])
    agent = Agent(name="a", model=provider)
    assert agent.run_sync("hi").output == "ok"


@pytest.mark.asyncio
async def test_run_sync_rejects_running_loop() -> None:
    provider = ScriptedProvider([text("x")])
    agent = Agent(name="a", model=provider)
    with pytest.raises(UserError) as exc_info:
        Runner.run_sync(agent, "hi")
    assert "running event loop" in str(exc_info.value)
    assert "await" in str(exc_info.value)


def test_tool_strict_makes_all_args_required() -> None:
    @tool(strict=True)
    def f(a: int, b: str = "x") -> str:
        return f"{a}:{b}"

    assert f.parameters["additionalProperties"] is False
    assert set(f.parameters["required"]) == {"a", "b"}
    assert f.strict is True
    assert f.openai_schema()["function"]["strict"] is True


class _Filter(BaseModel):
    field: str
    value: str = ""


def test_tool_strict_schema_is_strict_at_every_depth() -> None:
    @tool(strict=True)
    def search(query: str, filters: list[_Filter] = [], limit: int = 5) -> str:
        return query

    function = search.openai_schema()["function"]
    assert function["parameters"] == search.parameters
    assert function["parameters"] == {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "filters": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "field": {"type": "string"},
                        "value": {"type": "string", "description": 'default: ""'},
                    },
                    "required": ["field", "value"],
                    "additionalProperties": False,
                },
                "description": "default: []",
            },
            "limit": {"type": "integer", "description": "default: 5"},
        },
        "required": ["query", "filters", "limit"],
        "additionalProperties": False,
    }


async def test_tool_strict_still_validates_against_the_signature() -> None:
    @tool(strict=True)
    def f(a: int, b: str = "x") -> str:
        return f"{a}:{b}"

    # The wire schema requires ``b``; the signature's default still applies
    # to a provider that does not enforce it.
    ctx: RunContext[None] = RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    assert await f.invoke({"a": "1"}, ctx) == "1:x"


def test_tool_not_strict_emits_no_strict_key() -> None:
    @tool
    def f(a: int, b: str = "x") -> str:
        return f"{a}:{b}"

    assert f.strict is False
    assert "strict" not in f.openai_schema()["function"]
    assert f.parameters["required"] == ["a"]


def test_tool_strict_rejects_a_signature_with_no_strict_form() -> None:
    with pytest.raises(UserError) as exc_info:

        @tool(strict=True)
        def f(headers: dict[str, str]) -> str:
            return ""

    assert "'f' cannot be strict" in str(exc_info.value)
    assert "dict[str, X]" in str(exc_info.value)


def test_tool_annotated_string_becomes_description() -> None:
    @tool
    def f(query: Annotated[str, "the search query"]) -> str:
        return query

    props = f.parameters["properties"]
    assert props["query"]["description"] == "the search query"


def test_tool_annotated_field_metadata_carried() -> None:
    @tool
    def f(n: Annotated[int, Field(ge=0, le=10, description="a number")]) -> int:
        return n

    schema = f.parameters["properties"]["n"]
    assert schema["description"] == "a number"
    assert schema["minimum"] == 0
    assert schema["maximum"] == 10


def test_every_public_export_resolves() -> None:
    """Each name in ``lovia.__all__`` must exist (guards ``import *``)."""
    import lovia

    missing = [name for name in lovia.__all__ if not hasattr(lovia, name)]
    assert missing == []


def test_loviaerror_hint_appears_in_str() -> None:
    exc = LoviaError("something broke", hint="try again with --verbose")
    s = str(exc)
    assert "something broke" in s
    assert "hint:" in s
    assert "try again with --verbose" in s


class _Out(BaseModel):
    n: int


def _probe_agent(captured: dict, script, **agent_kwargs) -> Agent:
    """An agent whose first turn calls a ``probe`` tool that snapshots the ctx."""

    @tool
    def probe(ctx: RunContext) -> str:
        captured["deps"] = ctx.deps
        captured["run_id"] = ctx.run_id
        captured["turn"] = ctx.turn
        captured["budget"] = ctx.budget
        captured["system_prompt"] = ctx.system_prompt
        captured["run_entries"] = ctx.run_entries
        return "probed"

    return Agent(model=ScriptedProvider(script), tools=[probe], **agent_kwargs)


@pytest.mark.asyncio
async def test_run_context_exposes_deps_turn_and_system_prompt() -> None:
    captured: dict = {}
    agent = _probe_agent(
        captured,
        [call("probe", {}), text("done")],
        name="a",
        instructions="You are a careful calculator.",
    )
    deps = {"db": object()}
    result = await Runner.run(agent, "go", deps=deps)

    assert result.output == "done"
    assert captured["deps"] is deps
    # turn is 1-based and set before the tool runs on the first turn.
    assert captured["turn"] == 1
    # system_prompt is the rendered leading system text.
    assert "careful calculator" in captured["system_prompt"]
    # No checkpoint, yet the run still has an id; no budget configured.
    assert isinstance(captured["run_id"], str) and captured["run_id"]
    assert captured["budget"] is None


@pytest.mark.asyncio
async def test_run_context_run_id_from_checkpoint() -> None:
    captured: dict = {}
    agent = _probe_agent(captured, [call("probe", {}), text("ok")], name="a")
    cp = InMemoryCheckpointer()
    await Runner.run(agent, "go", checkpoint=CheckpointOptions(cp, "run-42"))
    assert captured["run_id"] == "run-42"


@pytest.mark.asyncio
async def test_a_run_without_checkpoint_has_one_id_everywhere() -> None:
    # The context, the session segment and the run span name the run alike.
    session = InMemorySession()
    tracer = InMemoryTracer()
    ids = []
    for _ in range(2):
        captured: dict = {}
        agent = _probe_agent(captured, [call("probe", {}), text("ok")], name="a")
        await Runner.run(agent, "go", session=session, session_id="s", tracer=tracer)
        ids.append(captured["run_id"])

    assert ids[0] != ids[1]
    assert [seg.run_id for seg in await session.segments("s")] == ids
    run_spans = [s for s in tracer.spans if s.name == "run"]
    assert [s.attrs["run_id"] for s in run_spans] == ids


@pytest.mark.asyncio
async def test_run_entries_are_what_the_session_segment_holds() -> None:
    # A tool names an entry by its run and its place there, as a search does.
    session = InMemorySession()
    agent = _probe_agent({}, [text("first")], name="a", instructions="Be brief.")
    await Runner.run(agent, "earlier", session=session, session_id="s")
    captured: dict = {}
    agent = _probe_agent(
        captured, [call("probe", {}), text("ok")], name="a", instructions="Be brief."
    )
    await Runner.run(agent, "now", session=session, session_id="s")

    seen = captured["run_entries"]
    # No system prompt, no history: from this run's input up to the call.
    assert [type(e).__name__ for e in seen] == ["InputEntry", "ToolCallEntry"]
    assert seen[0].content == "now"
    segment = (await session.segments("s"))[-1]
    assert segment.run_id == captured["run_id"]
    assert segment.entries[: len(seen)] == seen


@pytest.mark.asyncio
async def test_run_entries_hold_after_a_resume() -> None:
    # A resumed run rebuilds its prefix: its own entries start after it again.
    session = InMemorySession()
    await session.append("s", [InputEntry(role="user", content="earlier")], run_id="r1")
    cp = InMemoryCheckpointer()
    await cp.append(
        "r2",
        [InputEntry(role="user", content="now")],
        RunHead(agent_name="a", usage=Usage(), turns=0, status="interrupted"),
    )
    captured: dict = {}
    agent = _probe_agent(
        captured, [call("probe", {}), text("ok")], name="a", instructions="Be brief."
    )
    await Runner.run(
        agent,
        [],
        session=session,
        session_id="s",
        checkpoint=CheckpointOptions(cp, "r2"),
    )
    seen = captured["run_entries"]
    assert [type(e).__name__ for e in seen] == ["InputEntry", "ToolCallEntry"]
    assert seen[0].content == "now"
    assert (await session.segments("s"))[-1].entries[: len(seen)] == seen


@pytest.mark.asyncio
async def test_run_context_exposes_budget_instance() -> None:
    captured: dict = {}
    agent = _probe_agent(captured, [call("probe", {}), text("ok")], name="a")
    budget = RunBudget(max_tool_calls=10)
    await Runner.run(agent, "go", budget=budget)
    assert captured["budget"] is budget


def test_a_function_without_the_tool_decorator_is_named() -> None:
    def lookup(x: str) -> str:
        return x

    agent = Agent(name="a", model=ScriptedProvider([text("ok")]), tools=[lookup])  # type: ignore[list-item]
    with pytest.raises(UserError, match="lookup in agent.tools is not a Tool") as exc:
        agent.run_sync("hi")
    assert "@tool" in (exc.value.hint or "")


def test_a_plugin_class_in_place_of_an_instance_is_named() -> None:
    agent = Agent(name="a", model=ScriptedProvider([text("ok")]), plugins=[Todo])  # type: ignore[list-item]
    with pytest.raises(UserError, match="Plugin Todo on agent 'a' is a class") as exc:
        agent.run_sync("hi")
    assert "plugins=[Todo(...)]" in (exc.value.hint or "")


def test_run_result_repr_is_compact() -> None:
    provider = ScriptedProvider([text("a short answer")])
    agent = Agent(name="a", model=provider)
    result = Runner.run_sync(agent, "hi")
    r = repr(result)
    assert "RunResult(" in r
    assert "turns=" in r and "tokens=" in r
    # The noisy ``entries`` list must not be dumped into the repr.
    assert "entries=" not in r


@pytest.mark.asyncio
async def test_output_validation_error_carries_raw_and_hint() -> None:
    """Failed parse should attach raw text and a helpful hint."""
    provider = ScriptedProvider([text("not json"), text("not json again")])
    agent = Agent(name="a", model=provider, output_type=_Out, output_repair=False)
    with pytest.raises(OutputValidationError) as exc_info:
        await Runner.run(agent, "give me a number")
    err = exc_info.value
    assert err.hint and "output_repair" in err.hint
    assert err.raw and "not json" in err.raw
    assert err.output_type_name == "_Out"
