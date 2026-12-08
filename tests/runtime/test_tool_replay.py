"""Resume replay: a call that may already have run is repeated only if its
tool is idempotent (``Tool.idempotent``; design: docs/design/tool-replay.md).

Every test counts how often each tool body really ran, and checks which
result each call got — not just that the transcript stays pair-valid.
"""

from __future__ import annotations

import asyncio
import gc
import threading
from contextlib import aclosing
from typing import Any

import pytest

from lovia import (
    Agent,
    AgentHooks,
    Approval,
    CancelToken,
    RunBudget,
    RunCancelled,
    RunContext,
    Runner,
    RunSuspended,
    events,
    tool,
)
from lovia.checkpointer import CheckpointOptions, RunHead, RunSnapshot
from lovia.messages import ToolCall, Usage
from lovia.plugins.mcp import _idempotent
from lovia.runtime.tool_calls import INTERRUPTED
from lovia.stores import InMemoryCheckpointer
from lovia.stores.checkpointer import SQLiteCheckpointer
from lovia.tools import progress_reporter
from lovia.transcript import (
    InputEntry,
    ToolCallEntry,
    ToolResultEntry,
    TranscriptEntry,
)

from ..scripted_provider import ScriptedProvider, batch, call, text


def _results(entries: list[TranscriptEntry]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for e in entries:
        if isinstance(e, ToolResultEntry):
            out.setdefault(e.call_id, []).append(str(e.output))
    return out


def _snapshot(
    *calls: tuple[str, str], in_flight: list[str] | None, tool_calls: int = 0
) -> RunSnapshot:
    """A run cut in its first turn, with ``calls`` (id, tool) pending."""
    return RunSnapshot(
        run_id="r",
        agent_name="a",
        entries=[
            InputEntry(role="user", content="go"),
            *(ToolCallEntry(call_id=i, name=n, arguments="{}") for i, n in calls),
        ],
        usage=Usage(),
        turns=1,
        tool_calls=tool_calls,
        in_flight=in_flight,
    )


class _Counting:
    """Tools that count their runs; ``block`` makes one wait until released.
    ``cut`` lists the blocked ones that were cancelled."""

    def __init__(self) -> None:
        self.runs: list[str] = []
        self.cut: list[str] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    def make(
        self, name: str, *, idempotent: bool = False, block: bool = False, **kw: Any
    ) -> Any:
        async def body() -> str:
            self.runs.append(name)
            if block:
                self.started.set()
                try:
                    await self.release.wait()
                except asyncio.CancelledError:
                    self.cut.append(name)
                    raise
            return f"{name} done"

        return tool(body, name=name, idempotent=idempotent, **kw)


async def _cut(agent: Agent[Any], cp: Any, started: asyncio.Event) -> None:
    """Run until a blocking tool starts, then stop the run (a clean stop:
    the terminal save is written)."""
    task = asyncio.create_task(
        Runner.run(agent, "go", checkpoint=CheckpointOptions(cp, "r"))
    )
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def _resume(agent: Agent[Any], cp: Any) -> Any:
    # Bounded: a regression that reruns a blocking tool would otherwise hang.
    return await asyncio.wait_for(
        Runner.run(agent, [], checkpoint=CheckpointOptions(cp, "r")), timeout=5
    )


# --------------------------------------------------------------------------- #
# A clean stop: the terminal save says exactly which calls were running
# --------------------------------------------------------------------------- #


async def test_a_call_cut_while_running_is_not_repeated() -> None:
    t = _Counting()
    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("charge", {}, call_id="c1"), text("ok")]),
        tools=[t.make("charge", block=True)],
    )
    await _cut(agent, cp, t.started)
    snap = await cp.load("r")
    assert snap is not None and snap.status == "interrupted"
    assert snap.in_flight == ["c1"]

    result = await _resume(agent, cp)
    assert t.runs == ["charge"]  # once, before the cut
    assert _results(result.entries)["c1"] == [INTERRUPTED]
    assert result.output == "ok"


async def test_an_idempotent_call_cut_while_running_runs_again() -> None:
    t = _Counting()
    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("look", {}, call_id="c1"), text("ok")]),
        tools=[t.make("look", idempotent=True, block=True)],
    )
    await _cut(agent, cp, t.started)
    t.release.set()

    result = await _resume(agent, cp)
    assert t.runs == ["look", "look"]
    assert _results(result.entries)["c1"] == ["look done"]


async def test_calls_queued_behind_a_barrier_still_run() -> None:
    # The barrier is cut mid-run; the call behind it never started, so the
    # resume runs it even though its tool is not idempotent.
    t = _Counting()
    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [
                batch(("deploy", {}, "c1"), ("notify", {}, "c2")),
                text("ok"),
            ]
        ),
        tools=[t.make("deploy", block=True, parallel=False), t.make("notify")],
    )
    await _cut(agent, cp, t.started)
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == ["c1"]

    result = await _resume(agent, cp)
    assert t.runs == ["deploy", "notify"]
    assert _results(result.entries) == {"c1": [INTERRUPTED], "c2": ["notify done"]}


async def test_closing_the_stream_mid_call_saves_what_was_running() -> None:
    # A consumer that stops reading mid-call (here, on the call's progress)
    # stops the run as a cancel does: the save names the cut call, so the
    # resume still runs the one queued behind it.
    t = _Counting()
    cp = InMemoryCheckpointer()

    async def deploy() -> str:
        t.runs.append("deploy")
        progress_reporter()("deploying")
        await asyncio.sleep(60)
        return "deployed"

    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("deploy", {}, "c1"), ("notify", {}, "c2")), text("ok")]
        ),
        tools=[tool(deploy, parallel=False), t.make("notify")],
    )
    handle = Runner.stream(agent, "go", checkpoint=CheckpointOptions(cp, "r"))
    async with aclosing(aiter(handle)) as stream:
        async for ev in stream:
            if isinstance(ev, events.ToolCallProgress):
                break
    snap = await cp.load("r")
    assert snap is not None and snap.status == "interrupted"
    assert snap.in_flight == ["c1"]

    result = await _resume(agent, cp)
    assert t.runs == ["deploy", "notify"]
    assert _results(result.entries) == {"c1": [INTERRUPTED], "c2": ["notify done"]}


async def test_closing_the_stream_at_a_turn_start_does_not_spend_the_turn() -> None:
    cp = InMemoryCheckpointer()
    agent = Agent(name="a", model=ScriptedProvider([text("ok")]))
    opts = CheckpointOptions(cp, "r")
    async with aclosing(
        aiter(Runner.stream(agent, "go", max_turns=1, checkpoint=opts))
    ) as stream:
        async for ev in stream:
            if isinstance(ev, events.TurnStarted):
                break
    snap = await cp.load("r")
    assert snap is not None and snap.status == "interrupted" and snap.turns == 0

    result = await asyncio.wait_for(
        Runner.run(agent, [], max_turns=1, checkpoint=opts), timeout=5
    )
    assert result.output == "ok"


async def test_a_stream_collected_mid_call_writes_nothing() -> None:
    # A bare break leaves the run open; collecting it finalizes it from a task
    # of its own, which must not write over the checkpoint: a newer leg of
    # the run_id may own it by then.
    cp = InMemoryCheckpointer()
    stopped = asyncio.Event()

    async def deploy() -> str:
        progress_reporter()("deploying")
        try:
            await asyncio.sleep(60)
        finally:
            stopped.set()
        return "deployed"

    agent = Agent(
        name="a",
        model=ScriptedProvider([call("deploy", {}, call_id="c1"), text("ok")]),
        tools=[tool(deploy, parallel=False)],
    )
    handle = Runner.stream(agent, "go", checkpoint=CheckpointOptions(cp, "r"))
    async for ev in handle:
        if isinstance(ev, events.ToolCallProgress):
            break
    del handle
    gc.collect()
    await asyncio.wait_for(stopped.wait(), timeout=2)  # torn down all the same
    # Past the rest of the teardown, where a terminal save would land.
    while len(asyncio.all_tasks()) > 1:
        await asyncio.sleep(0.01)
    snap = await cp.load("r")
    assert snap is not None and snap.status == "running"


async def test_parallel_calls_settle_by_their_own_tool() -> None:
    t = _Counting()
    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("post", {}, "c1"), ("look", {}, "c2")), text("ok")]
        ),
        tools=[t.make("post", block=True), t.make("look", idempotent=True, block=True)],
    )
    task = asyncio.create_task(
        Runner.run(agent, "go", checkpoint=CheckpointOptions(cp, "r"))
    )

    async def both_started() -> None:
        while len(t.runs) < 2:
            await asyncio.sleep(0.01)

    try:
        await asyncio.wait_for(both_started(), timeout=2)  # parallel, not serial
    finally:
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == ["c1", "c2"]

    t.release.set()
    result = await _resume(agent, cp)
    assert sorted(t.runs) == ["look", "look", "post"]
    assert _results(result.entries) == {"c1": [INTERRUPTED], "c2": ["look done"]}


async def test_a_sync_tool_left_running_on_its_thread_stays_in_doubt() -> None:
    gate = threading.Event()
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    runs: list[str] = []

    @tool
    def write_db() -> str:
        runs.append("write_db")
        loop.call_soon_threadsafe(entered.set)
        gate.wait(5)
        return "written"

    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("write_db", {}, call_id="c1"), text("ok")]),
        tools=[write_db],
    )
    try:
        await _cut(agent, cp, entered)
    finally:
        gate.set()  # the thread finishes regardless; its result is lost
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == ["c1"]


async def test_a_stop_in_a_barriers_start_hook_runs_nothing() -> None:
    # A barrier's ToolCallStarted reaches hooks before its body runs; a stop
    # there leaves the call clean, and the resume runs it.
    t = _Counting()
    hooked = asyncio.Event()
    hooks = AgentHooks()

    @hooks.on(events.ToolCallStarted)
    async def hold(ev: events.ToolCallStarted, ctx: Any) -> None:
        if not hooked.is_set():
            hooked.set()
            await asyncio.sleep(30)

    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("deploy", {}, call_id="c1"), text("ok")]),
        tools=[t.make("deploy", parallel=False)],
        hooks=hooks,
    )
    await _cut(agent, cp, hooked)
    assert t.runs == []
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == []

    result = await _resume(agent, cp)
    assert t.runs == ["deploy"]
    assert _results(result.entries)["c1"] == ["deploy done"]


# --------------------------------------------------------------------------- #
# A cancelled token cuts what is running (design: stop-cuts-running-tools.md)
# --------------------------------------------------------------------------- #


async def _stop(
    agent: Agent[Any], cp: Any, started: asyncio.Event, *, resume: bool = False
) -> None:
    """Run (or resume) until ``started``, then cancel the token: the run must
    end with RunCancelled although nothing releases the tool."""
    token = CancelToken()
    task = asyncio.create_task(
        Runner.run(
            agent,
            [] if resume else "go",
            cancel_token=token,
            checkpoint=CheckpointOptions(cp, "r"),
        )
    )
    await asyncio.wait_for(started.wait(), timeout=2)
    token.cancel("stop")
    with pytest.raises(RunCancelled):
        await asyncio.wait_for(task, timeout=2)


@pytest.mark.parametrize("parallel", [True, False])
@pytest.mark.parametrize("idempotent", [False, True])
async def test_a_cancel_cuts_a_call_running_alone(
    parallel: bool, idempotent: bool
) -> None:
    t = _Counting()
    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("job", {}, call_id="c1"), text("ok")]),
        tools=[t.make("job", block=True, idempotent=idempotent, parallel=parallel)],
    )
    await _stop(agent, cp, t.started)
    assert t.cut == ["job"]
    snap = await cp.load("r")
    assert snap is not None and snap.status == "interrupted"
    assert snap.in_flight == ["c1"]

    t.release.set()
    result = await _resume(agent, cp)
    if idempotent:
        assert t.runs == ["job", "job"]
        assert _results(result.entries)["c1"] == ["job done"]
    else:
        assert t.runs == ["job"]
        assert _results(result.entries)["c1"] == [INTERRUPTED]


async def test_a_cancel_cuts_a_running_call_while_a_guardrail_judges_the_next():
    # The loop is parked on the next call's guardrail, not on the batch's
    # queue: the cut still reaches the running call at once.
    t = _Counting()
    judging, judged = asyncio.Event(), asyncio.Event()

    async def slow_guard(c: ToolCall, args: dict[str, Any], ctx: Any) -> None:
        if c.name == "second":
            judging.set()
            await judged.wait()

    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("first", {}, "c1"), ("second", {}, "c2")), text("ok")]
        ),
        tools=[t.make("first", block=True), t.make("second")],
        tool_guardrails=[slow_guard],
    )
    token = CancelToken()
    task = asyncio.create_task(Runner.run(agent, "go", cancel_token=token))
    await asyncio.wait_for(judging.wait(), timeout=2)
    await asyncio.wait_for(t.started.wait(), timeout=2)
    token.cancel()
    for _ in range(200):
        if t.cut:
            break
        await asyncio.sleep(0.01)
    assert t.cut == ["first"]  # before the guardrail answered
    judged.set()
    with pytest.raises(RunCancelled):
        await asyncio.wait_for(task, timeout=2)
    assert t.runs == ["first"]


async def test_a_cut_tool_can_finish_a_step_before_it_goes() -> None:
    # Cancelled once: the teardown after the cut must not cancel it again
    # while it awaits its cleanup.
    started = asyncio.Event()
    cleaned: list[str] = []

    @tool
    async def migrate() -> str:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)  # the step that must finish
            cleaned.append("rolled back")
            raise
        return "migrated"

    agent = Agent(
        name="a",
        model=ScriptedProvider([call("migrate", {}, call_id="c1"), text("ok")]),
        tools=[migrate],
    )
    await _stop(agent, InMemoryCheckpointer(), started)
    assert cleaned == ["rolled back"]


async def test_a_tool_that_stops_its_run_and_returns_keeps_its_result() -> None:
    # The cut is bounded by the transcript append, not the cancel() call: a
    # tool that returns right after it still lands its result.
    @tool
    async def wrap_up(ctx: RunContext[Any]) -> str:
        ctx.cancel_token.cancel("finished early")
        return "wrapped"

    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("wrap_up", {}, call_id="c1"), text("ok")]),
        tools=[wrap_up],
    )
    with pytest.raises(RunCancelled):
        await Runner.run(agent, "go", checkpoint=CheckpointOptions(cp, "r"))
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == []
    assert _results(snap.entries) == {"c1": ["wrapped"]}


async def test_a_cancel_from_a_tool_thread_cuts_its_sibling() -> None:
    t = _Counting()
    gate = threading.Event()

    @tool
    def stop_from_thread(ctx: RunContext[Any]) -> str:
        ctx.cancel_token.cancel("from a thread")
        gate.wait(5)  # still busy: only the callback can cut the sibling now
        return "late"

    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("first", {}, "c1"), ("stop_from_thread", {}, "c2")), text("ok")]
        ),
        tools=[t.make("first", block=True), stop_from_thread],
    )
    try:
        with pytest.raises(RunCancelled):
            await asyncio.wait_for(Runner.run(agent, "go"), timeout=2)
    finally:
        gate.set()
    assert t.cut == ["first"]


@pytest.mark.parametrize("held", [False, True])
async def test_a_cancel_in_a_barriers_start_hook_runs_nothing(held: bool) -> None:
    # The hook is not cut; once it returns, the barrier is not spawned. A call
    # a resume reran (held) keeps the mark it came in with.
    t = _Counting()
    hooked, unhook = asyncio.Event(), asyncio.Event()
    hooks = AgentHooks()

    @hooks.on(events.ToolCallStarted)
    async def hold(ev: events.ToolCallStarted, ctx: Any) -> None:
        hooked.set()
        await unhook.wait()

    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("deploy", {}, call_id="c1"), text("ok")]),
        tools=[t.make("deploy", parallel=False, idempotent=held)],
        hooks=hooks,
    )
    if held:
        crashed = _snapshot(("c1", "deploy"), in_flight=["c1"])
        await cp.append("r", crashed.entries, crashed.head)
    token = CancelToken()
    task = asyncio.create_task(
        Runner.run(
            agent,
            [] if held else "go",
            cancel_token=token,
            checkpoint=CheckpointOptions(cp, "r"),
        )
    )
    await asyncio.wait_for(hooked.wait(), timeout=2)
    token.cancel()
    unhook.set()
    with pytest.raises(RunCancelled):
        await asyncio.wait_for(task, timeout=2)
    assert t.runs == []
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == (["c1"] if held else [])


async def test_a_cut_call_with_a_reused_id_keeps_results_in_request_order() -> None:
    runs: list[int] = []
    started = asyncio.Event()

    @tool
    async def job(n: int) -> str:
        runs.append(n)
        if n == 1 and len(runs) == 1:
            started.set()
            await asyncio.sleep(30)
        return f"job {n} done"

    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("job", {"n": 1}, "x"), ("job", {"n": 2}, "x")), text("ok")]
        ),
        tools=[job],
    )
    await _stop(agent, cp, started)
    result = await _resume(agent, cp)
    assert runs == [1, 2]
    assert _results(result.entries)["x"] == [INTERRUPTED, "job 2 done"]


async def test_a_cancel_cuts_a_call_inside_an_agent_tool() -> None:
    t = _Counting()
    child = Agent(
        name="child",
        model=ScriptedProvider([call("dig", {}, call_id="k1"), text("found")]),
        tools=[t.make("dig", block=True)],
    )
    cp = InMemoryCheckpointer()
    parent = Agent(
        name="a",
        model=ScriptedProvider([call("helper", {}, call_id="c1"), text("ok")]),
        tools=[child.as_tool(name="helper", description="Ask the child.")],
    )
    await _stop(parent, cp, t.started)
    assert t.cut == ["dig"]
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == ["c1"]


async def test_a_cancel_ends_the_run_while_a_sync_tool_keeps_its_thread() -> None:
    gate = threading.Event()
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()

    @tool
    def write_db() -> str:
        loop.call_soon_threadsafe(entered.set)
        gate.wait(5)
        return "written"

    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("write_db", {}, call_id="c1"), text("ok")]),
        tools=[write_db],
    )
    try:
        await _stop(agent, cp, entered)
    finally:
        gate.set()
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == ["c1"]


def test_cancel_callbacks_fire_once_late_and_survive_failures() -> None:
    token = CancelToken()
    seen: list[str] = []

    def broken() -> None:
        raise RuntimeError("listener bug")

    token._on_cancel(broken)
    remove = token._on_cancel(lambda: seen.append("removed"))
    token._on_cancel(lambda: seen.append("a"))
    remove()
    token.cancel("one")
    token.cancel("two")  # notified once; the reason still updates
    assert seen == ["a"] and token.reason == "two"
    token._on_cancel(lambda: seen.append("late"))  # already cancelled: at once
    assert seen == ["a", "late"]


# --------------------------------------------------------------------------- #
# A hard crash: the last head was written while the run was live
# --------------------------------------------------------------------------- #


async def test_after_a_crash_only_idempotent_calls_run_again() -> None:
    t = _Counting()
    agent = Agent(
        name="a",
        model=ScriptedProvider([text("ok")]),
        tools=[t.make("post"), t.make("look", idempotent=True)],
    )
    snap = _snapshot(("c1", "post"), ("c2", "look"), in_flight=None)
    result = await Runner.run(agent, [], checkpoint=CheckpointOptions(resume_from=snap))
    assert t.runs == ["look"]
    assert _results(result.entries) == {"c1": [INTERRUPTED], "c2": ["look done"]}


async def test_an_older_snapshot_runs_its_pending_calls_as_before() -> None:
    head = RunHead.from_dict({"agent_name": "a", "status": "interrupted"})
    assert head.in_flight == []
    assert RunHead.from_dict({**head.to_dict(), "in_flight": None}).in_flight is None


async def test_a_resumed_leg_saves_an_unknown_head_before_running_anything() -> None:
    # Answered approval → the resume runs the call. Had the process died
    # inside it, the stored head must not still be the suspension's exact
    # one, which called the call clean.
    cp = InMemoryCheckpointer()
    answers: dict[str, Approval] = {}
    seen: list[RunSnapshot] = []

    @tool(permission="ask")
    async def push() -> str:
        snap = await cp.load("r")
        assert snap is not None
        seen.append(snap)
        return "pushed"

    def handler(request: events.ApprovalRequired, ctx: Any) -> Any:
        if (answer := answers.pop(request.call.id, None)) is not None:
            return answer
        request.suspend()

    agent = Agent(
        name="a",
        model=ScriptedProvider([call("push", {}, call_id="c1"), text("ok")]),
        tools=[push],
        approval_handler=handler,
    )
    with pytest.raises(RunSuspended):
        await Runner.run(agent, "go", checkpoint=CheckpointOptions(cp, "r"))
    suspended = await cp.load("r")
    assert suspended is not None and suspended.in_flight == []

    answers["c1"] = Approval(True)
    result = await _resume(agent, cp)
    assert _results(result.entries)["c1"] == ["pushed"]
    assert len(seen) == 1 and seen[0].in_flight is None

    # The crash that head is for: resumed from it, push is not run again.
    rerun = Agent(name="a", model=ScriptedProvider([text("ok")]), tools=[push])
    crashed = await Runner.run(
        rerun, [], checkpoint=CheckpointOptions(resume_from=seen[0])
    )
    assert len(seen) == 1
    assert _results(crashed.entries)["c1"] == [INTERRUPTED]


async def test_a_stop_during_a_resume_keeps_what_the_last_leg_left_in_doubt() -> None:
    # c0 never started; c1 was cut. This leg is stopped inside c0, before it
    # reaches c1: the next resume must still find c1 in doubt.
    t = _Counting()
    cp = InMemoryCheckpointer()
    await cp.append(
        "r",
        _snapshot(("c0", "deploy"), ("c1", "post"), in_flight=["c1"]).entries,
        _snapshot(("c0", "deploy"), ("c1", "post"), in_flight=["c1"]).head,
    )
    agent = Agent(
        name="a",
        model=ScriptedProvider([text("ok")]),
        tools=[t.make("deploy", block=True, parallel=False), t.make("post")],
    )
    task = asyncio.create_task(_resume(agent, cp))
    await asyncio.wait_for(t.started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == ["c0", "c1"]

    result = await _resume(agent, cp)
    assert t.runs == ["deploy"]
    assert _results(result.entries) == {"c0": [INTERRUPTED], "c1": [INTERRUPTED]}


# --------------------------------------------------------------------------- #
# Edges
# --------------------------------------------------------------------------- #


async def test_a_batch_that_reuses_a_call_id_runs_serially() -> None:
    spans: list[tuple[str, str]] = []

    @tool(idempotent=True)
    async def step(name: str) -> str:
        spans.append(("start", name))
        await asyncio.sleep(0.02 if name == "a" else 0)
        spans.append(("end", name))
        return name

    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [
                batch(("step", {"name": "a"}, "x"), ("step", {"name": "b"}, "x")),
                text("ok"),
            ]
        ),
        tools=[step],
    )
    result = await Runner.run(agent, "go")
    assert spans == [("start", "a"), ("end", "a"), ("start", "b"), ("end", "b")]
    assert _results(result.entries)["x"] == ["a", "b"]  # in request order


async def test_a_tool_that_suspends_itself_is_called_again() -> None:
    runs: list[str] = []
    ready: list[bool] = []

    @tool
    async def wait_ci() -> str:
        runs.append("wait_ci")
        if not ready:
            raise RunSuspended("waiting for the CI")
        return "green"

    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("wait_ci", {}, call_id="c1"), text("ok")]),
        tools=[wait_ci],
    )
    with pytest.raises(RunSuspended):
        await Runner.run(agent, "go", checkpoint=CheckpointOptions(cp, "r"))
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == []

    ready.append(True)
    result = await _resume(agent, cp)
    assert runs == ["wait_ci", "wait_ci"]
    assert _results(result.entries)["c1"] == ["green"]


async def test_a_settled_call_counts_once_toward_the_budget() -> None:
    t = _Counting()
    agent = Agent(
        name="a", model=ScriptedProvider([text("ok")]), tools=[t.make("post")]
    )
    snap = _snapshot(("c1", "post"), in_flight=["c1"], tool_calls=1)
    result = await Runner.run(
        agent,
        [],
        budget=RunBudget(max_tool_calls=1),
        checkpoint=CheckpointOptions(resume_from=snap),
    )
    assert result.output == "ok"
    assert t.runs == []


async def test_of_two_calls_sharing_an_id_only_the_cut_one_is_in_doubt() -> None:
    t = _Counting()
    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("post", {}, "x"), ("notify", {}, "x")), text("ok")]
        ),
        tools=[t.make("post", block=True), t.make("notify")],
    )
    await _cut(agent, cp, t.started)
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == ["x"]  # one call, not both

    result = await _resume(agent, cp)
    assert t.runs == ["post", "notify"]
    assert _results(result.entries)["x"] == [INTERRUPTED, "notify done"]


async def test_a_call_whose_tool_is_gone_is_still_reported_in_doubt() -> None:
    agent = Agent(name="a", model=ScriptedProvider([text("ok")]))
    snap = _snapshot(("c1", "post"), in_flight=["c1"])
    result = await Runner.run(agent, [], checkpoint=CheckpointOptions(resume_from=snap))
    assert _results(result.entries)["c1"] == [INTERRUPTED]


async def test_the_session_history_is_not_drained() -> None:
    # A finished run in the Session left a call without a result; it is
    # history, not this run's to resume, and must not take this run's mark.
    from lovia.stores import InMemorySession

    session = InMemorySession()
    await session.append(
        "s1",
        [
            InputEntry(role="user", content="earlier"),
            ToolCallEntry(call_id="x", name="post", arguments="{}"),
        ],
        run_id="old",
    )
    t = _Counting()
    agent = Agent(
        name="a", model=ScriptedProvider([text("ok")]), tools=[t.make("post")]
    )
    snap = _snapshot(("x", "post"), in_flight=["x"])
    result = await Runner.run(
        agent,
        [],
        session=session,
        session_id="s1",
        checkpoint=CheckpointOptions(resume_from=snap),
    )
    assert t.runs == []
    own = result.entries[-3:]
    assert [e.output for e in own if isinstance(e, ToolResultEntry)] == [INTERRUPTED]


async def test_a_rejected_rerun_does_not_take_a_same_id_calls_mark() -> None:
    # After a crash both calls with id x are in doubt. The first (a read) is
    # released to run again, then denied; the second (a write) must still be
    # settled, not run as though it never started.
    t = _Counting()
    agent = Agent(
        name="a",
        model=ScriptedProvider([text("ok")]),
        tools=[t.make("look", idempotent=True, permission="deny"), t.make("post")],
    )
    snap = _snapshot(("x", "look"), ("x", "post"), in_flight=None)
    result = await Runner.run(agent, [], checkpoint=CheckpointOptions(resume_from=snap))
    assert t.runs == []
    assert _results(result.entries)["x"][1] == INTERRUPTED


async def test_a_mark_held_through_a_suspension_stays_with_its_call() -> None:
    # After a crash both calls with id x are in doubt. The read may rerun but
    # waits on an approval that suspends: both marks must survive that stop,
    # or the next resume settles the read and runs the write.
    t = _Counting()
    answers: list[Approval] = []

    def handler(request: events.ApprovalRequired, ctx: Any) -> Any:
        if answers:
            return answers.pop()
        request.suspend()

    agent = Agent(
        name="a",
        model=ScriptedProvider([text("ok")]),
        tools=[t.make("look", idempotent=True, permission="ask"), t.make("post")],
        approval_handler=handler,
    )
    cp = InMemoryCheckpointer()
    crashed = _snapshot(("x", "look"), ("x", "post"), in_flight=None)
    await cp.append("r", crashed.entries, crashed.head)
    with pytest.raises(RunSuspended):
        await _resume(agent, cp)
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == ["x", "x"]

    answers.append(Approval(True))
    result = await _resume(agent, cp)
    assert t.runs == ["look"]
    assert _results(result.entries)["x"] == ["look done", INTERRUPTED]


async def test_a_rejected_rerun_releases_its_mark_before_the_event() -> None:
    # The denied read's result is written; a stop in the hook that sees it
    # must not leave its mark behind for the never-started write with the
    # same id (in doubt only because of the crash before).
    t = _Counting()
    hooks = AgentHooks()

    @hooks.on(events.ToolCallCompleted)
    async def stop_here(ev: events.ToolCallCompleted, ctx: Any) -> None:
        await asyncio.sleep(30)

    agent = Agent(
        name="a",
        model=ScriptedProvider([text("ok")]),
        tools=[t.make("look", idempotent=True, permission="deny"), t.make("post")],
        hooks=hooks,
    )
    cp = InMemoryCheckpointer()
    crashed = _snapshot(("x", "look"), ("x", "post"), in_flight=["x"])
    await cp.append("r", crashed.entries, crashed.head)
    task = asyncio.create_task(_resume(agent, cp))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == []

    agent = Agent(name="a", model=ScriptedProvider([text("ok")]), tools=agent.tools)
    await _resume(agent, cp)
    assert t.runs == ["post"]


async def test_a_loaded_snapshot_does_not_alias_the_store() -> None:
    cp = InMemoryCheckpointer()
    snap = _snapshot(("c1", "post"), in_flight=["c1"])
    head = snap.head
    await cp.append("r", snap.entries, head)
    assert head.in_flight is not None
    head.in_flight.clear()
    loaded = await cp.load("r")
    assert loaded is not None and loaded.in_flight == ["c1"]
    assert loaded.in_flight is not None
    loaded.in_flight.clear()
    again = await cp.load("r")
    assert again is not None and again.in_flight == ["c1"]


class _Ann:
    def __init__(self, **hints: bool) -> None:
        self.readOnlyHint = hints.get("ro")
        self.idempotentHint = hints.get("idem")


class _Entry:
    def __init__(self, annotations: _Ann | None) -> None:
        self.annotations = annotations


@pytest.mark.parametrize(
    ("annotations", "expected"),
    [
        (None, False),
        (_Ann(), False),
        (_Ann(ro=True), True),
        (_Ann(idem=True), True),
        (_Ann(ro=False, idem=False), False),
    ],
)
def test_mcp_tools_follow_their_hints(annotations: _Ann | None, expected: bool) -> None:
    assert _idempotent(_Entry(annotations)) is expected


async def test_in_flight_survives_the_sqlite_store(tmp_path: Any) -> None:
    for in_flight in ([], ["c1", "c2"], None):
        cp = SQLiteCheckpointer(str(tmp_path / f"{in_flight!r}.db"))
        snap = _snapshot(("c1", "post"), in_flight=in_flight)
        await cp.append("r", snap.entries, snap.head)
        loaded = await cp.load("r")
        assert loaded is not None and loaded.in_flight == in_flight


def test_workspace_tools_that_a_resume_may_repeat() -> None:
    import lovia.workspace.tools as ws
    from lovia.tools import Tool

    flags = {v.name: v.idempotent for v in vars(ws).values() if isinstance(v, Tool)}
    assert flags == {
        "read_file": True,
        "view_image": True,
        "list_files": True,
        "grep_files": True,
        "kill_process": False,  # the first kill takes the unread output
        "shell": False,
        "write_file": False,
        "edit_file": False,
        "read_process_output": False,  # a second read gets none of the output
    }
