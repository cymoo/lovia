"""Tests for the tracer Protocol and bundled implementations."""

from __future__ import annotations

import contextvars
import logging

import pytest

from lovia import Agent, Runner, tool
from lovia.tracing import InMemoryTracer
from lovia.tracing import ConsoleTracer, NoopTracer

from .scripted_provider import ScriptedProvider, call, text


@tool
async def add(a: int, b: int) -> int:
    return a + b


@pytest.mark.asyncio
async def test_in_memory_tracer_records_spans() -> None:
    tracer = InMemoryTracer()
    provider = ScriptedProvider(
        [
            call("add", {"a": 1, "b": 2}, call_id="c1"),
            text("3"),
        ]
    )
    agent = Agent(name="t", model=provider, tools=[add])

    result = await Runner.run(agent, "go", tracer=tracer)
    assert result.output == "3"

    names = [s.name for s in tracer.spans]
    # We expect exactly one run, two model_calls (one per turn), one tool call.
    assert names.count("run") == 1
    assert names.count("model_call") == 2
    assert names.count("tool_call") == 1

    run_span = next(s for s in tracer.spans if s.name == "run")
    assert run_span.attrs["agent"] == "t"
    assert run_span.attrs["turns"] == 2

    tool_span = next(s for s in tracer.spans if s.name == "tool_call")
    assert tool_span.attrs["name"] == "add"
    assert tool_span.exception is None


@pytest.mark.asyncio
async def test_console_tracer_emits_log_lines(caplog: pytest.LogCaptureFixture) -> None:
    tracer = ConsoleTracer(logger=logging.getLogger("lovia.trace.test"))
    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="t", model=provider)

    with caplog.at_level(logging.INFO, logger="lovia.trace.test"):
        await Runner.run(agent, "go", tracer=tracer)

    # At least the run + one model_call line.
    messages = [r.message for r in caplog.records]
    assert any("run" in m for m in messages)
    assert any("model_call" in m for m in messages)


@pytest.mark.asyncio
async def test_noop_tracer_runs_cleanly() -> None:
    # The runner falls back to NoopTracer when no ``tracer=`` is passed;
    # NoopTracer should also be explicitly assignable.
    provider = ScriptedProvider([text("ok")])
    agent = Agent(name="t", model=provider)
    result = await Runner.run(agent, "go", tracer=NoopTracer())
    assert result.output == "ok"


@pytest.mark.asyncio
async def test_tool_span_records_exception() -> None:
    @tool
    async def boom() -> str:
        raise RuntimeError("kaboom")

    tracer = InMemoryTracer()
    provider = ScriptedProvider(
        [
            call("boom", {}, call_id="c1"),
            text("done"),
        ]
    )
    agent = Agent(name="t", model=provider, tools=[boom])
    await Runner.run(agent, "go", tracer=tracer)

    tool_span = next(s for s in tracer.spans if s.name == "tool_call")
    assert tool_span.exception is not None
    assert "kaboom" in str(tool_span.exception)


def test_a_console_span_left_from_another_context_still_closes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A run collected mid-way is torn down from a task of its own: its run
    # span is left from a context other than the one it was entered in.
    tracer = ConsoleTracer()
    span = tracer.span("run")
    span.__enter__()
    with caplog.at_level(logging.INFO, logger="lovia.trace"):
        contextvars.copy_context().run(span.__exit__, None, None, None)
    assert any(r.getMessage().startswith("run (") for r in caplog.records)
