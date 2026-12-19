"""Tests for the subscriber-style AgentHooks."""

from __future__ import annotations

import asyncio
from contextlib import aclosing

import anyio
import pytest

from lovia import Agent, AgentHooks, CheckpointOptions, RunContext, Runner, events, tool
from lovia.exceptions import RunCancelled
from lovia.stores import InMemoryCheckpointer

from .scripted_provider import ScriptedProvider, call, text


@tool
async def echo(value: str) -> str:
    return value


@tool
async def hang() -> str:
    await asyncio.Event().wait()
    return "never"


def _ends(hooks: AgentHooks) -> list[events.RunEvent]:
    """The terminal events the hooks get, in a list that fills as they come."""
    ends: list[events.RunEvent] = []

    @hooks.on((events.RunCompleted, events.RunFailed))
    async def end(ev, ctx) -> None:
        await asyncio.sleep(0)  # an async handler runs to its end here too
        ends.append(ev)

    return ends


async def test_hooks_hear_the_end_of_a_run_whose_task_is_cancelled() -> None:
    hooks = AgentHooks()
    ends = _ends(hooks)
    agent = Agent(
        name="t", model=ScriptedProvider([call("hang", {})]), tools=[hang], hooks=hooks
    )
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(Runner.run(agent, "go"), 0.05)
    (end,) = ends
    assert isinstance(end, events.RunFailed)
    assert isinstance(end.error, RunCancelled)
    assert isinstance(end.error.__cause__, asyncio.CancelledError)


async def test_hooks_hear_the_end_of_a_run_whose_stream_is_closed() -> None:
    hooks = AgentHooks()
    ends = _ends(hooks)
    agent = Agent(
        name="t", model=ScriptedProvider([call("hang", {})]), tools=[hang], hooks=hooks
    )
    async with aclosing(aiter(Runner.stream(agent, "go"))) as stream:  # type: ignore[type-var]
        async for ev in stream:
            if isinstance(ev, events.ToolCallStarted):
                break
    (end,) = ends
    assert isinstance(end, events.RunFailed)
    assert isinstance(end.error, RunCancelled)
    assert isinstance(end.error.__cause__, GeneratorExit)


async def test_hooks_get_one_end_when_the_stream_is_closed_at_its_last_event() -> None:
    hooks = AgentHooks()
    ends = _ends(hooks)
    agent = Agent(name="t", model=ScriptedProvider([text("ok")]), hooks=hooks)
    async with aclosing(aiter(Runner.stream(agent, "go"))) as stream:  # type: ignore[type-var]
        async for ev in stream:
            if isinstance(ev, events.RunCompleted):
                break
    assert [type(end) for end in ends] == [events.RunCompleted]


async def test_a_hook_cancelled_at_the_end_leaves_the_run_cancelled() -> None:
    hooks = AgentHooks()

    @hooks.on(events.RunFailed)
    async def cut_again(ev, ctx) -> None:
        raise asyncio.CancelledError("again")

    agent = Agent(
        name="t", model=ScriptedProvider([call("hang", {})]), tools=[hang], hooks=hooks
    )
    task = asyncio.ensure_future(Runner.run(agent, "go"))
    await asyncio.sleep(0.05)
    task.cancel("first")
    with pytest.raises(asyncio.CancelledError) as info:
        await task
    assert info.value.args in (("first",), ())  # 3.10 drops the message


async def test_hooks_hear_the_end_of_a_run_closed_at_its_first_event() -> None:
    hooks = AgentHooks()
    ends = _ends(hooks)
    agent = Agent(name="t", model=ScriptedProvider([text("ok")]), hooks=hooks)
    async with aclosing(aiter(Runner.stream(agent, "go"))) as stream:  # type: ignore[type-var]
        async for ev in stream:
            assert isinstance(ev, events.RunStarted)
            break
    assert [type(end) for end in ends] == [events.RunFailed]


async def test_hooks_hear_the_end_of_a_run_an_anyio_scope_cuts() -> None:
    """Such a scope cancels again at every await of the run's ending."""
    hooks = AgentHooks()
    ends: list[events.Event] = []
    hooks.on((events.RunCompleted, events.RunFailed))(lambda ev, ctx: ends.append(ev))
    agent = Agent(
        name="t", model=ScriptedProvider([call("hang", {})]), tools=[hang], hooks=hooks
    )
    with anyio.move_on_after(0.05) as scope:
        await Runner.run(agent, "go")
    assert scope.cancelled_caught
    assert [type(end) for end in ends] == [events.RunFailed]


async def test_a_cancel_while_hooks_hear_of_a_closed_stream_is_kept() -> None:
    hooks = AgentHooks()
    hearing = asyncio.Event()

    @hooks.on(events.RunFailed)
    async def slow(ev, ctx) -> None:
        hearing.set()
        await asyncio.Event().wait()

    agent = Agent(name="t", model=ScriptedProvider([text("ok")]), hooks=hooks)

    async def consume() -> None:
        async with aclosing(aiter(Runner.stream(agent, "go"))) as stream:  # type: ignore[type-var]
            async for ev in stream:
                if isinstance(ev, events.TurnStarted):
                    break

    task = asyncio.ensure_future(consume())
    await hearing.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_cancel_while_a_failed_run_is_saved_is_kept() -> None:
    """Hooks hear why the run failed; its caller gets the cancel."""
    hooks = AgentHooks()
    ends = _ends(hooks)
    saving, go_on = asyncio.Event(), asyncio.Event()

    class Slow(InMemoryCheckpointer):
        async def append(self, run_id, entries, head) -> None:  # type: ignore[no-untyped-def]
            if head.status == "failed":
                saving.set()
                await go_on.wait()
            await super().append(run_id, entries, head)

    store = Slow()
    agent = Agent(name="t", model=ScriptedProvider([ValueError("broken")]), hooks=hooks)
    task = asyncio.ensure_future(
        Runner.run(
            agent, "go", checkpoint=CheckpointOptions(checkpointer=store, run_id="r")
        )
    )
    await saving.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (end,) = ends
    assert isinstance(end, events.RunFailed) and isinstance(end.error, ValueError)
    go_on.set()


@pytest.mark.asyncio
async def test_on_decorator_routes_specific_event_type() -> None:
    hooks = AgentHooks()
    captured: list[str] = []

    @hooks.on(events.ToolCallStarted)
    async def _(ev: events.ToolCallStarted, ctx: RunContext) -> None:
        captured.append(f"start:{ev.call.name}")

    @hooks.on(events.ToolCallCompleted)
    def sync_handler(ev: events.ToolCallCompleted, ctx: RunContext) -> None:
        captured.append(f"end:{ev.call.name}")

    provider = ScriptedProvider(
        [
            call("echo", {"value": "hi"}, call_id="c1"),
            text("done"),
        ]
    )
    agent = Agent(name="t", model=provider, tools=[echo], hooks=hooks)
    await Runner.run(agent, "go")

    assert captured == ["start:echo", "end:echo"]


@pytest.mark.asyncio
async def test_on_tuple_of_types_fires_on_either() -> None:
    hooks = AgentHooks()
    seen: list[str] = []

    @hooks.on((events.RunStarted, events.RunCompleted))
    def watch(ev: events.Event, ctx: RunContext) -> None:
        seen.append(type(ev).__name__)

    provider = ScriptedProvider([text("ok")])
    agent = Agent(name="t", model=provider, hooks=hooks)
    await Runner.run(agent, "go")

    # RunStarted is currently not emitted by the runner; if added later, this
    # test still asserts that RunCompleted reaches the handler.
    assert "RunCompleted" in seen


@pytest.mark.asyncio
async def test_on_any_receives_every_event() -> None:
    hooks = AgentHooks()
    names: list[str] = []

    @hooks.on_any
    def watch(ev: events.Event, ctx: RunContext) -> None:
        names.append(type(ev).__name__)

    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="t", model=provider, hooks=hooks)
    await Runner.run(agent, "go")

    # We should see at least Turn + ModelCallCompleted + RunCompleted.
    assert "RunCompleted" in names
    assert "ModelCallCompleted" in names


@pytest.mark.asyncio
async def test_multiple_handlers_same_event_type_run_in_order() -> None:
    hooks = AgentHooks()
    order: list[int] = []

    @hooks.on(events.RunCompleted)
    def first(ev: events.RunCompleted, ctx: RunContext) -> None:
        order.append(1)

    @hooks.on(events.RunCompleted)
    def second(ev: events.RunCompleted, ctx: RunContext) -> None:
        order.append(2)

    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="t", model=provider, hooks=hooks)
    await Runner.run(agent, "go")

    assert order == [1, 2]


@pytest.mark.asyncio
async def test_handler_exception_is_logged_and_swallowed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    hooks = AgentHooks()
    seen: list[str] = []

    @hooks.on(events.RunCompleted)
    def boom(ev: events.RunCompleted, ctx: RunContext) -> None:
        raise RuntimeError("observer crashed")

    @hooks.on(events.RunCompleted)
    def later(ev: events.RunCompleted, ctx: RunContext) -> None:
        seen.append("later")

    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="t", model=provider, hooks=hooks)
    with caplog.at_level("WARNING", logger="lovia.hooks"):
        result = await Runner.run(agent, "go")

    # The run completes, subsequent handlers still fire, and the failure is
    # logged at WARNING (fail-open: the run is unaffected) with its traceback.
    assert result.output == "hi"
    assert seen == ["later"]
    assert any(r.levelname == "WARNING" and r.exc_info for r in caplog.records)


@pytest.mark.asyncio
async def test_handler_receives_run_context() -> None:
    hooks = AgentHooks()
    seen: list[tuple[str, str | None]] = []

    @hooks.on(events.RunCompleted)
    async def _(ev: events.RunCompleted, ctx: RunContext) -> None:
        # Every handler is handed the live context as its second argument.
        seen.append((ctx.agent.name, ctx.session_id))

    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="ctxagent", model=provider, hooks=hooks)
    await Runner.run(agent, "go", session_id="s1")

    # The handler saw the active agent and the run's session key.
    assert seen == [("ctxagent", "s1")]


@pytest.mark.asyncio
async def test_on_any_handler_receives_ctx() -> None:
    hooks = AgentHooks()
    agents: set[str] = set()

    @hooks.on_any
    def _(ev: events.Event, ctx: RunContext) -> None:
        agents.add(ctx.agent.name)

    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="anyagent", model=provider, hooks=hooks)
    await Runner.run(agent, "go")

    assert agents == {"anyagent"}
