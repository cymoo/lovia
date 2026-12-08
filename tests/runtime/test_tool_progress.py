"""Tool progress: a running call's ToolCallProgress events.

Delivered through the same queue for barrier and parallel calls, throttled
where they are dispatched, never past the call's result, and never kept in
the transcript or the checkpoint.
"""

from __future__ import annotations

import asyncio
import time
from contextlib import aclosing
from dataclasses import replace
from typing import Any

import pytest

from lovia import AgentHooks, Agent, RunContext, RunSuspended, Runner, events, tool
from lovia.stores import InMemoryCheckpointer
from lovia.checkpointer import CheckpointOptions
from lovia.tools import progress_reporter
from lovia.tools.progress import PROGRESS_CAP, PROGRESS_INTERVAL, _capped, _number

from ..scripted_provider import ScriptedProvider, batch, call, text


def _tool_events(seen: list[events.Event], call_id: str) -> list[str]:
    out = []
    for ev in seen:
        if isinstance(ev, events.ToolEvent) and getattr(ev, "call", None) is not None:
            if ev.call.id != call_id:
                continue
            if isinstance(ev, events.ToolCallProgress):
                out.append(f"progress:{ev.message}")
            else:
                out.append(type(ev).__name__)
    return out


async def _stream(agent: Agent[Any], *, timeout: float = 5) -> list[events.Event]:
    async def run() -> list[events.Event]:
        return [ev async for ev in Runner.stream(agent, "go")]

    return await asyncio.wait_for(run(), timeout)


@tool
async def counting() -> str:
    report = progress_reporter()
    report("one", 1, 2)
    await asyncio.sleep(PROGRESS_INTERVAL + 0.1)
    report("two", 2, 2)
    await asyncio.sleep(PROGRESS_INTERVAL + 0.1)
    return "counted"


@pytest.mark.parametrize("parallel", [True, False])
async def test_progress_comes_between_start_and_result(parallel: bool) -> None:
    reporting = counting if parallel else replace(counting, parallel=False)
    agent = Agent(
        name="p",
        model=ScriptedProvider([call("counting", {}, call_id="c1"), text("done")]),
        tools=[reporting],
    )
    seen = await _stream(agent)
    assert _tool_events(seen, "c1") == [
        "ToolCallStarted",
        "progress:one",
        "progress:two",
        "ToolCallCompleted",
    ]
    progress = [ev for ev in seen if isinstance(ev, events.ToolCallProgress)]
    assert (progress[0].progress, progress[0].total) == (1, 2)


async def test_a_barrier_and_a_parallel_call_both_report_in_one_turn() -> None:
    agent = Agent(
        name="p",
        model=ScriptedProvider([batch(("counting", {}), ("serial", {})), text("done")]),
        tools=[counting, replace(counting, name="serial", parallel=False)],
    )
    seen = await _stream(agent)
    ids = [ev.call.id for ev in seen if isinstance(ev, events.ToolCallStarted)]
    for call_id in ids:
        assert _tool_events(seen, call_id)[1:3] == ["progress:one", "progress:two"]
        assert _tool_events(seen, call_id)[-1] == "ToolCallCompleted"


async def test_reports_within_an_interval_merge_into_the_latest() -> None:
    @tool
    async def chatty() -> str:
        report = progress_reporter()
        for i in range(50):
            report(f"step {i}")
        await asyncio.sleep(PROGRESS_INTERVAL + 0.15)
        return "ok"

    agent = Agent(
        name="p",
        model=ScriptedProvider([call("chatty", {}, call_id="c1"), text("done")]),
        tools=[chatty],
    )
    seen = await _stream(agent)
    # The first goes out at once with what was there; the rest of the burst
    # becomes one event carrying its last report.
    messages = [e for e in _tool_events(seen, "c1") if e.startswith("progress:")]
    assert messages[-1] == "progress:step 49"
    assert len(messages) <= 2


async def test_the_throttle_counts_from_when_an_event_was_sent() -> None:
    # A sibling's approval holds the stream; the reporting call's queued
    # wake goes out only when it is answered. A report right after must then
    # wait a full interval from that send, not from when it was queued.
    hooks = AgentHooks()
    sent: list[tuple[float, str]] = []

    @hooks.on(events.ToolCallProgress)
    def note(ev: events.ToolCallProgress, ctx: RunContext[Any]) -> None:
        sent.append((time.monotonic(), ev.message))

    @tool
    async def busy() -> str:
        report = progress_reporter()
        report("1")
        await asyncio.sleep(0.8)
        report("2")
        await asyncio.sleep(0.05)
        report("3")
        await asyncio.sleep(0.6)
        return "ok"

    @tool(permission="ask")
    async def gated() -> str:
        return "ok"

    agent = Agent(
        name="p",
        model=ScriptedProvider([batch(("busy", {}), ("gated", {})), text("done")]),
        tools=[busy, gated],
        hooks=hooks,
    )

    async def run() -> None:
        async for ev in Runner.stream(agent, "go"):
            if isinstance(ev, events.ApprovalRequired):
                await asyncio.sleep(0.6)
                ev.approve()

    await asyncio.wait_for(run(), 5)
    assert [m for _, m in sent][-1] == "3"
    gaps = [b - a for (a, _), (b, _) in zip(sent, sent[1:])]
    assert all(gap >= PROGRESS_INTERVAL - 0.02 for gap in gaps), sent


async def test_the_throttle_counts_past_a_slow_hook() -> None:
    # The first event's hook is slow; the next report is queued meanwhile.
    # The consumer must still see the two a full interval apart.
    hooks = AgentHooks()

    @hooks.on(events.ToolCallProgress)
    async def slow(ev: events.ToolCallProgress, ctx: RunContext[Any]) -> None:
        if ev.message == "1":
            await asyncio.sleep(0.4)

    @tool
    async def busy() -> str:
        report = progress_reporter()
        report("1")
        await asyncio.sleep(0.1)
        report("2")
        await asyncio.sleep(1)
        return "ok"

    agent = Agent(
        name="p",
        model=ScriptedProvider([call("busy", {}), text("done")]),
        tools=[busy],
        hooks=hooks,
    )
    seen: list[tuple[float, str]] = []

    async def run() -> None:
        async for ev in Runner.stream(agent, "go"):
            if isinstance(ev, events.ToolCallProgress):
                seen.append((time.monotonic(), ev.message))

    await asyncio.wait_for(run(), 5)
    assert [m for _, m in seen] == ["1", "2"]
    assert seen[1][0] - seen[0][0] >= PROGRESS_INTERVAL - 0.02, seen


async def test_a_reporting_call_does_not_hold_off_the_next_call() -> None:
    # ``a`` reports steadily and can only end once ``b`` has run; a slow
    # progress hook keeps a report waiting at every look. The sweep between
    # calls takes only what was queued when it began, so ``b`` still starts.
    hooks = AgentHooks()
    b_ran = asyncio.Event()

    @hooks.on(events.ToolCallProgress)
    async def slow(ev: events.ToolCallProgress, ctx: RunContext[Any]) -> None:
        await asyncio.sleep(PROGRESS_INTERVAL + 0.05)

    @tool
    async def a() -> str:
        report = progress_reporter()
        n = 0
        while not b_ran.is_set():
            n += 1
            report(f"tick {n}")
            await asyncio.sleep(0.02)
        return "a"

    async def slow_verdict(args: dict[str, Any], ctx: RunContext[Any]) -> str:
        await asyncio.sleep(0.2)  # lets ``a`` start and report first
        return "allow"

    @tool(permission=slow_verdict)
    async def x() -> str:
        return "x"

    @tool
    async def b() -> str:
        b_ran.set()
        return "b"

    agent = Agent(
        name="p",
        model=ScriptedProvider([batch(("a", {}), ("x", {}), ("b", {})), text("done")]),
        tools=[a, x, b],
        hooks=hooks,
    )
    result = await asyncio.wait_for(Runner.run(agent, "go"), timeout=5)
    assert result.output == "done"


async def test_closing_a_retained_stream_stops_a_running_barrier_tool() -> None:
    ended = asyncio.Event()

    @tool(parallel=False)
    async def forever() -> str:
        progress_reporter()("working")
        try:
            await asyncio.sleep(60)
        finally:
            ended.set()
        return "never"

    agent = Agent(
        name="p",
        model=ScriptedProvider([call("forever", {}, call_id="c1"), text("done")]),
        tools=[forever],
    )

    async def read_then_close() -> None:
        # Closed by the task that read it (wait_for on Python < 3.12 would
        # close it from a task of its own, which leaves the run open).
        stream = aiter(Runner.stream(agent, "go"))
        async for ev in stream:
            if isinstance(ev, events.ToolCallProgress):
                break
        await stream.aclose()

    await asyncio.wait_for(asyncio.create_task(read_then_close()), 2)
    assert ended.is_set()


async def test_aclosing_the_handle_stops_a_running_parallel_tool() -> None:
    ended = asyncio.Event()

    @tool
    async def forever() -> str:
        progress_reporter()("working")
        try:
            await asyncio.sleep(60)
        finally:
            ended.set()
        return "never"

    agent = Agent(
        name="p",
        model=ScriptedProvider([call("forever", {}, call_id="c1"), text("done")]),
        tools=[forever],
    )
    async with aclosing(aiter(Runner.stream(agent, "go"))) as stream:
        async for ev in stream:
            if isinstance(ev, events.ToolCallProgress):
                break
    assert ended.is_set()


async def test_a_reporting_barrier_tool_suspends_as_before() -> None:
    @tool(parallel=False)
    async def waits() -> str:
        progress_reporter()("asking the CI")
        await asyncio.sleep(PROGRESS_INTERVAL)
        raise RunSuspended("waiting for the CI")

    cp = InMemoryCheckpointer()
    agent = Agent(
        name="p",
        model=ScriptedProvider([call("waits", {}, call_id="c1"), text("done")]),
        tools=[waits],
    )
    handle = Runner.stream(agent, "go", checkpoint=CheckpointOptions(cp, run_id="r1"))
    seen = [ev async for ev in handle]
    with pytest.raises(RunSuspended) as info:
        await handle.result()
    assert info.value.call is not None and info.value.call.id == "c1"
    assert _tool_events(seen, "c1") == ["ToolCallStarted", "progress:asking the CI"]
    snapshot = await cp.load("r1")
    assert snapshot is not None
    # Kept for a resume to run again, and nothing of the progress was saved.
    assert "asking the CI" not in repr(snapshot.entries)
    assert not snapshot.in_flight


async def test_a_sync_tool_reports_from_its_thread() -> None:
    @tool
    def blocking() -> str:
        report = progress_reporter()
        report("from a thread")
        time.sleep(PROGRESS_INTERVAL + 0.1)
        return "ok"

    agent = Agent(
        name="p",
        model=ScriptedProvider([call("blocking", {}, call_id="c1"), text("done")]),
        tools=[blocking],
    )
    seen = await _stream(agent)
    assert "progress:from a thread" in _tool_events(seen, "c1")


async def test_a_report_after_the_call_ended_does_nothing() -> None:
    kept: list[Any] = []

    @tool
    async def first() -> str:
        kept.append(progress_reporter())
        return "ok"

    @tool
    async def second() -> str:
        kept[0]("too late")  # the first call's reporter, from another call
        await asyncio.sleep(PROGRESS_INTERVAL + 0.1)
        return "ok"

    agent = Agent(
        name="p",
        model=ScriptedProvider(
            [
                call("first", {}, call_id="c1"),
                call("second", {}, call_id="c2"),
                text("done"),
            ]
        ),
        tools=[first, second],
    )
    seen = await _stream(agent)
    assert not [ev for ev in seen if isinstance(ev, events.ToolCallProgress)]
    kept[0]("after the run")  # no error either


async def test_progress_stays_out_of_the_transcript() -> None:
    agent = Agent(
        name="p",
        model=ScriptedProvider([call("counting", {}, call_id="c1"), text("done")]),
        tools=[counting],
    )
    result = await asyncio.wait_for(Runner.run(agent, "go"), 5)
    assert "two" not in repr(result.entries)


def test_outside_a_run_the_reporter_does_nothing() -> None:
    report = progress_reporter()
    report("nobody listens", 1, 2)


def test_the_cap_keeps_the_tail_from_a_line_start() -> None:
    lines = "\n".join(f"line {i:05d}" for i in range(5000))
    capped = _capped(lines)
    assert len(capped) <= PROGRESS_CAP
    assert capped.startswith("line ") and capped.endswith("line 04999")
    # One long line has no line start to cut at: its tail stays whole.
    long_line = "x" * (PROGRESS_CAP + 100) + "end"
    assert _capped(long_line) == long_line[-PROGRESS_CAP:]
    # A newline at the very end leaves nothing after it: no cut there.
    trailing = "y" * (PROGRESS_CAP * 2) + "\n"
    assert _capped(trailing) == trailing[-PROGRESS_CAP:]
    # A cut right after a newline splits no line: the first one stays.
    first = "a" * (PROGRESS_CAP - 10)
    exact = "z" * 50 + "\n" + first + "\n" + "b" * 9
    assert _capped(exact) == first + "\n" + "b" * 9


def test_the_message_is_valid_utf8() -> None:
    # Output decoded with surrogateescape: the SSE frame must still encode.
    raw = b"built \xff ok".decode("utf-8", "surrogateescape")
    assert _capped(raw) == "built ? ok"
    _capped(raw).encode("utf-8")


def test_counts_that_are_not_finite_numbers_are_dropped() -> None:
    assert _number(float("nan")) is None
    assert _number(float("inf")) is None
    assert _number(10**400) is None
    assert _number(True) is None
    assert _number("3") == 3.0
    assert _number(2) == 2.0
