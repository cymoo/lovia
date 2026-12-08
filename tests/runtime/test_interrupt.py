"""Mailbox.interrupt(): a queued message asks to be read now, without waiting
for the tool calls of the current batch (design:
docs/design/web-steer-and-send-now.md, section 2.3).

The batch stops starting calls and cuts the running ones; every call of it
left without a result gets one, and the run goes on to a turn that reads the
mailbox. Each test checks what the model saw next, not only the transcript.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, AsyncIterator

import pytest

from lovia import (
    Agent,
    AgentHooks,
    BudgetExceeded,
    CancelToken,
    MaxTurnsExceeded,
    RunBudget,
    RunCancelled,
    RunContext,
    Runner,
    events,
    tool,
)
from lovia.checkpointer import CheckpointOptions, RunSnapshot
from lovia.messages import Message, ToolCall, Usage
from lovia.runtime.loop import pending_tool_calls
from lovia.runtime.tool_calls import (
    CUT_FOR_MESSAGE,
    INTERRUPTED,
    NOT_RUN_FOR_MESSAGE,
)
from lovia.steering import Mailbox
from lovia.stores import InMemoryCheckpointer
from lovia.transcript import (
    InputEntry,
    ToolCallEntry,
    ToolResultEntry,
    TranscriptEntry,
)

from ..scripted_provider import ScriptedProvider, batch, call, text

CUT, NOT_RUN = CUT_FOR_MESSAGE, NOT_RUN_FOR_MESSAGE


def _results(entries: list[TranscriptEntry]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for e in entries:
        if isinstance(e, ToolResultEntry):
            out.setdefault(e.call_id, []).append(str(e.output))
    return out


def _seen(messages: list[Message]) -> tuple[dict[str, list[str]], list[str]]:
    """What a model call was given: tool results by call id, user messages."""
    results: dict[str, list[str]] = {}
    users: list[str] = []
    for m in messages:
        if m.role == "tool":
            results.setdefault(m.tool_call_id or "", []).append(str(m.content))
        elif m.role == "user":
            users.append(str(m.content))
    return results, users


class _Tools:
    """Tools that count their runs; ``block`` makes one wait until released.
    ``cut`` lists the blocked ones that were cancelled."""

    def __init__(self) -> None:
        self.runs: list[str] = []
        self.cut: list[str] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    def make(self, name: str, *, block: bool = False, **kw: Any) -> Any:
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

        return tool(body, name=name, **kw)


class _Held(ScriptedProvider):
    """Holds reply number ``hold`` after its first delta until ``go``."""

    def __init__(self, script: list[Any], hold: int = 0) -> None:
        super().__init__(script)
        self.hold = hold
        self.writing = asyncio.Event()
        self.go = asyncio.Event()

    async def stream(self, entries: Any, **kw: Any) -> AsyncIterator[Any]:  # type: ignore[override]
        n = len(self.calls)
        held = False
        async for delta in super().stream(entries, **kw):
            yield delta
            if n == self.hold and not held:
                held = True
                self.writing.set()
                await self.go.wait()


def _snapshot(*calls: tuple[str, str], in_flight: list[str] | None) -> RunSnapshot:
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
        tool_calls=len(calls),
        in_flight=in_flight,
    )


async def _bounded(aw: Any) -> Any:
    # A regression that waits on a blocked tool would otherwise hang.
    return await asyncio.wait_for(aw, timeout=3)


# --------------------------------------------------------------------------- #
# The main path
# --------------------------------------------------------------------------- #


async def test_an_interrupt_reads_the_messages_without_waiting_for_the_tools() -> None:
    t = _Tools()
    model = ScriptedProvider(
        [
            batch(("stuck", {}, "c1"), ("sibling", {}, "c2"), ("later", {}, "c3")),
            text("ok"),
        ]
    )
    agent = Agent(
        name="a",
        model=model,
        tools=[
            t.make("stuck", block=True),
            t.make("sibling"),
            t.make("later", parallel=False),
        ],
    )
    mb = Mailbox()
    task = asyncio.create_task(Runner.run(agent, "go", mailbox=mb))
    await _bounded(t.started.wait())
    mb.push("first")
    assert mb.interrupt(mb.push("second"))
    result = await _bounded(task)

    assert not t.release.is_set() and t.cut == ["stuck"]  # never let go
    assert t.runs == ["stuck", "sibling"]
    results, users = _seen(model.calls[1])
    assert results == {"c1": [CUT], "c2": ["sibling done"], "c3": [NOT_RUN]}
    assert users == ["go", "first", "second"]
    assert result.output == "ok" and not mb


async def test_an_interrupt_reports_each_cut_call_once() -> None:
    t = _Tools()
    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("stuck", {}, "c1"), ("later", {}, "c2")), text("ok")]
        ),
        tools=[t.make("stuck", block=True), t.make("later", parallel=False)],
    )
    mb = Mailbox()
    completed: list[events.ToolCallCompleted] = []

    async def consume() -> None:
        async for ev in Runner.stream(agent, "go", mailbox=mb):
            if isinstance(ev, events.ToolCallCompleted):
                completed.append(ev)
            elif isinstance(ev, events.ToolCallStarted):
                assert mb.interrupt(mb.push("now"))

    await _bounded(consume())
    assert [
        (ev.call.id, ev.output, ev.interrupted, ev.is_error) for ev in completed
    ] == [
        ("c1", CUT, True, True),
        ("c2", NOT_RUN, True, True),
    ]


# --------------------------------------------------------------------------- #
# Calls that reuse an id, tasks cut before they start, results already queued
# --------------------------------------------------------------------------- #


async def test_calls_that_reuse_an_id_are_settled_each_once() -> None:
    runs: list[int] = []
    started = asyncio.Event()

    @tool
    async def job(n: int) -> str:
        runs.append(n)
        started.set()
        await asyncio.sleep(30)
        return f"job {n} done"

    model = ScriptedProvider(
        [batch(("job", {"n": 1}, "x"), ("job", {"n": 2}, "x")), text("ok")]
    )
    mb = Mailbox()
    task = asyncio.create_task(
        Runner.run(Agent(name="a", model=model, tools=[job]), "go", mailbox=mb)
    )
    await _bounded(started.wait())
    assert mb.interrupt(mb.push("now"))
    result = await _bounded(task)
    assert runs == [1]
    assert _results(result.entries)["x"] == [CUT, NOT_RUN]


async def test_a_task_cut_before_its_first_step_does_not_hang_the_batch() -> None:
    # The next call's guardrail asks while the first call's task has not run
    # a step yet: it leaves no end marker, and is settled all the same.
    t = _Tools()

    async def guard(c: ToolCall, args: dict[str, Any], ctx: Any) -> None:
        if c.name == "second":
            ctx.mailbox.interrupt(ctx.mailbox.push("now"))

    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("first", {}, "c1"), ("second", {}, "c2")), text("ok")]
        ),
        tools=[t.make("first"), t.make("second")],
        tool_guardrails=[guard],
    )
    result = await _bounded(Runner.run(agent, "go"))
    assert t.runs == []
    assert _results(result.entries) == {"c1": [NOT_RUN], "c2": [NOT_RUN]}


async def test_a_result_already_queued_is_announced_once() -> None:
    judging, judged = asyncio.Event(), asyncio.Event()

    async def slow_guard(c: ToolCall, args: dict[str, Any], ctx: Any) -> None:
        if c.name == "second":
            judging.set()
            await judged.wait()

    t = _Tools()
    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("first", {}, "c1"), ("second", {}, "c2")), text("ok")]
        ),
        tools=[t.make("first"), t.make("second")],
        tool_guardrails=[slow_guard],
    )
    mb = Mailbox()
    completed: list[tuple[str, str, bool]] = []
    entries: list[TranscriptEntry] = []

    async def consume() -> None:
        async for ev in Runner.stream(agent, "go", mailbox=mb):
            if isinstance(ev, events.ToolCallCompleted):
                completed.append((ev.call.id, ev.output, ev.interrupted))
            elif isinstance(ev, events.RunCompleted):
                entries.extend(ev.result.entries)

    task = asyncio.create_task(consume())
    await _bounded(judging.wait())
    await asyncio.sleep(0.01)  # "first" lands; its completion waits in the queue
    assert t.runs == ["first"]
    assert mb.interrupt(mb.push("now"))
    judged.set()
    await _bounded(task)
    assert completed == [("c1", "first done", False), ("c2", NOT_RUN, True)]
    assert _results(entries) == {"c1": ["first done"], "c2": [NOT_RUN]}


# --------------------------------------------------------------------------- #
# A tool that asks for its own message to be read
# --------------------------------------------------------------------------- #


async def test_a_tool_that_interrupts_and_returns_keeps_its_result() -> None:
    t = _Tools()

    @tool
    async def nudge(ctx: RunContext[Any]) -> str:
        ctx.mailbox.interrupt(ctx.mailbox.push("look at the logs"))
        return "nudged"

    model = ScriptedProvider(
        [batch(("nudge", {}, "c1"), ("later", {}, "c2")), text("ok")]
    )
    agent = Agent(name="a", model=model, tools=[nudge, t.make("later", parallel=False)])
    await _bounded(Runner.run(agent, "go"))
    results, users = _seen(model.calls[1])
    assert results == {"c1": ["nudged"], "c2": [NOT_RUN]}
    assert users == ["go", "look at the logs"]


async def test_a_parallel_sibling_queued_behind_the_interrupt_never_starts() -> None:
    # Both tasks are ready before either runs: the sibling's first step comes
    # ahead of the waker, and must still not start the call.
    t = _Tools()

    @tool
    async def nudge(ctx: RunContext[Any]) -> str:
        ctx.mailbox.interrupt(ctx.mailbox.push("now"))
        return "nudged"

    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("nudge", {}, "c1"), ("sibling", {}, "c2")), text("ok")]
        ),
        tools=[nudge, t.make("sibling")],
    )
    result = await _bounded(Runner.run(agent, "go"))
    assert t.runs == []
    assert _results(result.entries) == {"c1": ["nudged"], "c2": [NOT_RUN]}


async def test_a_tool_cut_while_its_result_renders_is_in_doubt() -> None:
    async def slow_render(result: Any, ctx: Any) -> str:
        await asyncio.sleep(30)
        return str(result)

    async def body(ctx: RunContext[Any]) -> str:
        ctx.mailbox.interrupt(ctx.mailbox.push("now"))
        return "nudged"

    nudge = tool(body, name="nudge", result_renderer=slow_render)
    model = ScriptedProvider([call("nudge", {}, call_id="c1"), text("ok")])
    result = await _bounded(
        Runner.run(Agent(name="a", model=model, tools=[nudge]), "go")
    )
    assert _results(result.entries) == {"c1": [CUT]}


# --------------------------------------------------------------------------- #
# Requests outside a batch: during the model reply, a guardrail check
# --------------------------------------------------------------------------- #


async def test_an_interrupt_while_the_model_writes_runs_none_of_its_calls() -> None:
    t = _Tools()
    model = _Held([batch(("job", {}, "c1"), ("other", {}, "c2")), text("ok")])
    agent = Agent(name="a", model=model, tools=[t.make("job"), t.make("other")])
    mb = Mailbox()
    task = asyncio.create_task(Runner.run(agent, "go", mailbox=mb))
    await _bounded(model.writing.wait())
    assert mb.interrupt(mb.push("steer"))
    model.go.set()
    result = await _bounded(task)
    assert t.runs == []
    # The reply was finished: its calls are in the transcript, settled.
    assert [e.call_id for e in result.entries if isinstance(e, ToolCallEntry)] == [
        "c1",
        "c2",
    ]
    results, users = _seen(model.calls[1])
    assert results == {"c1": [NOT_RUN], "c2": [NOT_RUN]}
    assert users == ["go", "steer"]


@pytest.mark.parametrize("accepted", [True, False])
async def test_a_message_taken_while_it_is_checked_ends_the_request(
    accepted: bool,
) -> None:
    checking, decided = asyncio.Event(), asyncio.Event()

    async def guard(message: Message, ctx: Any) -> str | None:
        if message.content == "steer":
            checking.set()
            await decided.wait()
            return None if accepted else "not now"
        return None

    @tool
    async def relay(ctx: RunContext[Any]) -> str:
        ctx.mailbox.push("steer", token="m1")
        return "relayed"

    t = _Tools()
    model = ScriptedProvider(
        [call("relay", {}, call_id="c1"), call("job", {}, call_id="c2"), text("ok")]
    )
    agent = Agent(
        name="a", model=model, tools=[relay, t.make("job")], input_guardrails=[guard]
    )
    mb = Mailbox()
    task = asyncio.create_task(Runner.run(agent, "go", mailbox=mb))
    await _bounded(checking.wait())
    assert mb.interrupt("m1")
    decided.set()
    result = await _bounded(task)
    assert t.runs == ["job"]
    assert _results(result.entries)["c2"] == ["job done"]


async def test_an_unknown_or_withdrawn_message_leaves_later_batches_alone() -> None:
    t = _Tools()
    model = _Held([call("job", {}, call_id="c1"), text("ok")])
    agent = Agent(name="a", model=model, tools=[t.make("job")])
    mb = Mailbox()
    task = asyncio.create_task(Runner.run(agent, "go", mailbox=mb))
    await _bounded(model.writing.wait())
    assert not mb.interrupt("never-pushed")
    token = mb.push("steer")
    assert mb.interrupt(token)
    assert mb.remove(token)
    model.go.set()
    result = await _bounded(task)
    assert t.runs == ["job"]
    assert _results(result.entries) == {"c1": ["job done"]}


# --------------------------------------------------------------------------- #
# After a resume: a call in doubt is cut, not "not run"
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("calls", "in_flight", "expected"),
    [
        ((("c1", "job"),), None, {"c1": [CUT]}),
        ((("c1", "job"),), [], {"c1": [NOT_RUN]}),
        ((("x", "job"), ("x", "job")), ["x"], {"x": [CUT, NOT_RUN]}),
    ],
)
async def test_a_resumed_call_in_doubt_is_reported_cut(
    calls: tuple[tuple[str, str], ...],
    in_flight: list[str] | None,
    expected: dict[str, list[str]],
) -> None:
    t = _Tools()
    hooks = AgentHooks()

    @hooks.on(events.TurnStarted)
    async def steer(ev: events.TurnStarted, ctx: Any) -> None:
        if ev.turn == 1:  # the resumed turn, before its calls run
            ctx.mailbox.interrupt(ctx.mailbox.push("steer"))

    cp = InMemoryCheckpointer()
    crashed = _snapshot(*calls, in_flight=in_flight)
    await cp.append("r", crashed.entries, crashed.head)
    model = ScriptedProvider([text("ok")])
    agent = Agent(
        name="a", model=model, tools=[t.make("job", idempotent=True)], hooks=hooks
    )
    result = await _bounded(
        Runner.run(agent, [], checkpoint=CheckpointOptions(cp, "r"))
    )
    assert t.runs == []  # idempotent, yet not rerun: the message comes first
    assert _results(result.entries) == expected
    assert _seen(model.calls[0])[1] == ["go", "steer"]


# --------------------------------------------------------------------------- #
# The budget counts every call once, interrupted or not
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("when", ["never", "writing", "running", "resumed"])
async def test_every_call_counts_once_toward_the_budget(when: str) -> None:
    t = _Tools()
    script = [
        batch(("stuck", {}, "c1"), ("fast", {}, "c2"), ("later", {}, "c3")),
        text("ok"),
    ]
    model = _Held(script, hold=0 if when == "writing" else -1)
    hooks = AgentHooks()
    snaps: list[RunSnapshot | None] = []
    cp = InMemoryCheckpointer()

    @hooks.on(events.ToolCallCompleted)
    async def capture(ev: events.ToolCallCompleted, ctx: Any) -> None:
        if ev.interrupted and not snaps:
            snaps.append(await cp.load("r"))

    agent = Agent(
        name="a",
        model=model,
        tools=[
            t.make("stuck", block=True),
            t.make("fast"),
            t.make("later", parallel=False),
        ],
        hooks=hooks,
    )
    budget = RunBudget(max_tool_calls=100)
    mb = Mailbox()
    if when == "never":
        t.release.set()
    task = asyncio.create_task(
        Runner.run(
            agent,
            "go",
            mailbox=mb,
            budget=budget,
            checkpoint=CheckpointOptions(cp, "r"),
        )
    )
    if when == "writing":
        await _bounded(model.writing.wait())
        assert mb.interrupt(mb.push("now"))
        model.go.set()
    elif when != "never":
        await _bounded(t.started.wait())
        assert mb.interrupt(mb.push("now"))
    await _bounded(task)
    assert budget._tool_calls == 3
    if when == "resumed":
        snap = snaps[0]
        assert snap is not None
        # What a resume from the saved results would count.
        assert snap.tool_calls - len(pending_tool_calls(snap.entries)) == 3


async def test_calls_not_run_are_checked_against_the_cap_as_preflight_would() -> None:
    # The cap is hit while the unstarted calls are counted: BudgetExceeded,
    # not the turn limit the next turn would have hit first.
    t = _Tools()
    model = _Held([batch(("a", {}, "c1"), ("b", {}, "c2"), ("c", {}, "c3"))])
    agent = Agent(name="a", model=model, tools=[t.make(n) for n in "abc"])
    mb = Mailbox()
    task = asyncio.create_task(
        Runner.run(
            agent, "go", mailbox=mb, max_turns=1, budget=RunBudget(max_tool_calls=2)
        )
    )
    await _bounded(model.writing.wait())
    assert mb.interrupt(mb.push("now"))
    model.go.set()
    with pytest.raises(BudgetExceeded):
        await _bounded(task)
    assert t.runs == []


# --------------------------------------------------------------------------- #
# What a crash leaves: results saved before they are announced
# --------------------------------------------------------------------------- #


async def test_a_crash_before_the_settle_replays_by_the_old_rules() -> None:
    t = _Tools()
    hooks = AgentHooks()
    cp = InMemoryCheckpointer()
    before: list[RunSnapshot | None] = []
    after: list[RunSnapshot | None] = []

    @hooks.on(events.ToolCallStarted)
    async def at_start(ev: events.ToolCallStarted, ctx: Any) -> None:
        before.append(await cp.load("r"))

    @hooks.on(events.ToolCallCompleted)
    async def at_settle(ev: events.ToolCallCompleted, ctx: Any) -> None:
        if ev.interrupted and not after:
            after.append(await cp.load("r"))

    agent = Agent(
        name="a",
        model=ScriptedProvider([call("stuck", {}, call_id="c1"), text("ok")]),
        tools=[t.make("stuck", block=True)],
        hooks=hooks,
    )
    mb = Mailbox()
    task = asyncio.create_task(
        Runner.run(agent, "go", mailbox=mb, checkpoint=CheckpointOptions(cp, "r"))
    )
    await _bounded(t.started.wait())
    assert mb.interrupt(mb.push("now"))
    await _bounded(task)

    for snap, expected in ((before[0], INTERRUPTED), (after[0], CUT)):
        assert snap is not None
        fresh = _Tools()
        fresh.release.set()
        cp2 = InMemoryCheckpointer()
        await cp2.append("r", snap.entries, snap.head)
        resumed = Agent(
            name="a",
            model=ScriptedProvider([text("ok")]),
            tools=[fresh.make("stuck", block=True)],
        )
        result = await _bounded(
            Runner.run(
                resumed, [], mailbox=Mailbox(), checkpoint=CheckpointOptions(cp2, "r")
            )
        )
        assert fresh.runs == []
        assert _results(result.entries) == {"c1": [expected]}


async def test_a_stop_while_the_settled_results_go_out_keeps_them_all() -> None:
    t = _Tools()
    hooks = AgentHooks()
    token = CancelToken()

    @hooks.on(events.ToolCallCompleted)
    async def stop(ev: events.ToolCallCompleted, ctx: Any) -> None:
        if ev.interrupted:
            token.cancel("stop")

    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("stuck", {}, "c1"), ("later", {}, "c2")), text("ok")]
        ),
        tools=[t.make("stuck", block=True), t.make("later", parallel=False)],
        hooks=hooks,
    )
    mb = Mailbox()
    task = asyncio.create_task(
        Runner.run(
            agent,
            "go",
            mailbox=mb,
            cancel_token=token,
            checkpoint=CheckpointOptions(cp, "r"),
        )
    )
    await _bounded(t.started.wait())
    assert mb.interrupt(mb.push("now"))
    with pytest.raises(RunCancelled):
        await _bounded(task)
    snap = await cp.load("r")
    assert snap is not None and snap.in_flight == []
    assert _results(snap.entries) == {"c1": [CUT], "c2": [NOT_RUN]}


# --------------------------------------------------------------------------- #
# When no turn follows, the message stays queued
# --------------------------------------------------------------------------- #


async def test_a_final_answer_leaves_the_message_queued() -> None:
    model = _Held([text("done")])
    mb = Mailbox()
    task = asyncio.create_task(
        Runner.run(Agent(name="a", model=model), "go", mailbox=mb)
    )
    await _bounded(model.writing.wait())
    token = mb.push("steer")
    assert mb.interrupt(token)
    model.go.set()
    result = await _bounded(task)
    assert result.output == "done"
    assert [m.token for m in mb.pending()] == [token]
    assert not mb.interrupt(token)  # no run reads it now


async def test_a_direct_answer_that_landed_ends_the_run() -> None:
    async def body(ctx: RunContext[Any]) -> str:
        ctx.mailbox.interrupt(ctx.mailbox.push("steer"))
        return "final"

    finish = tool(body, name="finish", return_direct=True)
    mb = Mailbox()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("finish", {}, call_id="c1")]),
        tools=[finish],
    )
    result = await _bounded(Runner.run(agent, "go", mailbox=mb))
    assert result.output == "final"
    assert [m.content for m in mb.pending()] == ["steer"]


async def test_a_run_out_of_turns_leaves_the_message_queued() -> None:
    t = _Tools()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("stuck", {}, call_id="c1"), text("ok")]),
        tools=[t.make("stuck", block=True)],
    )
    mb = Mailbox()
    task = asyncio.create_task(Runner.run(agent, "go", mailbox=mb, max_turns=1))
    await _bounded(t.started.wait())
    assert mb.interrupt(mb.push("steer"))
    with pytest.raises(MaxTurnsExceeded):
        await _bounded(task)
    assert t.cut == ["stuck"]
    assert [m.content for m in mb.pending()] == ["steer"]


# --------------------------------------------------------------------------- #
# Retries, threads, sub-runs, stops
# --------------------------------------------------------------------------- #


async def test_an_interrupt_during_a_retry_backoff_ends_the_retries() -> None:
    attempts: list[int] = []

    async def body(ctx: RunContext[Any]) -> str:
        attempts.append(1)
        if len(attempts) == 1:
            ctx.mailbox.interrupt(ctx.mailbox.push("steer"))
            raise RuntimeError("try again")
        return "ok"

    flaky = tool(body, name="flaky", retries=3)
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("flaky", {}, call_id="c1"), text("ok")]),
        tools=[flaky],
    )
    result = await _bounded(Runner.run(agent, "go"))
    assert attempts == [1]
    assert _results(result.entries) == {"c1": [CUT]}


async def test_the_run_goes_on_while_a_sync_tool_keeps_its_thread() -> None:
    gate, finished = threading.Event(), threading.Event()
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()

    @tool
    def write_db() -> str:
        loop.call_soon_threadsafe(entered.set)
        gate.wait(5)
        finished.set()
        return "written"

    mb = Mailbox()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("write_db", {}, call_id="c1"), text("ok")]),
        tools=[write_db],
    )
    try:
        task = asyncio.create_task(Runner.run(agent, "go", mailbox=mb))
        await _bounded(entered.wait())
        assert mb.interrupt(mb.push("steer"))
        result = await _bounded(task)
        assert not finished.is_set()  # answered while the thread still runs
        assert _results(result.entries) == {"c1": [CUT]}
    finally:
        gate.set()
    assert await asyncio.to_thread(finished.wait, 5)


async def test_an_interrupt_cuts_an_agent_tool_and_counts_its_usage() -> None:
    t = _Tools()
    child = Agent(
        name="child",
        model=ScriptedProvider([call("dig", {}, call_id="k1"), text("found")]),
        tools=[t.make("dig", block=True)],
    )
    parent = Agent(
        name="a",
        model=ScriptedProvider([call("helper", {}, call_id="c1"), text("ok")]),
        tools=[child.as_tool(name="helper", description="Ask the child.")],
    )
    token, mb = CancelToken(), Mailbox()
    task = asyncio.create_task(Runner.run(parent, "go", mailbox=mb, cancel_token=token))
    await _bounded(t.started.wait())
    assert mb.interrupt(mb.push("steer"))
    result = await _bounded(task)
    assert t.cut == ["dig"] and not token.is_cancelled
    assert _results(result.entries) == {"c1": [CUT]}
    assert result.usage.input_tokens == 3  # two parent calls, one child call


async def test_a_stop_wins_over_an_interrupt() -> None:
    t = _Tools()
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("stuck", {}, call_id="c1"), text("ok")]),
        tools=[t.make("stuck", block=True)],
    )
    token, mb = CancelToken(), Mailbox()
    task = asyncio.create_task(Runner.run(agent, "go", mailbox=mb, cancel_token=token))
    await _bounded(t.started.wait())
    steer = mb.push("steer")
    assert mb.interrupt(steer)
    token.cancel("stop")
    with pytest.raises(RunCancelled):
        await _bounded(task)
    assert [m.token for m in mb.pending()] == [steer]
    assert not mb.interrupt(steer)  # the run is over


# --------------------------------------------------------------------------- #
# The mailbox itself
# --------------------------------------------------------------------------- #


def test_a_request_lasts_while_its_message_is_queued_and_read() -> None:
    mb = Mailbox()
    first = mb.push("first")
    assert not mb.interrupt(first)  # no run reads it
    done = mb._read()
    woken: list[str] = []

    def broken() -> None:
        raise RuntimeError("waker bug")

    mb._on_interrupt(broken)
    remove = mb._on_interrupt(lambda: woken.append("w"))
    assert mb.interrupt(first) and woken == ["w"]  # a broken waker is logged
    late: list[str] = []
    mb._on_interrupt(lambda: late.append("late"))  # a request stands: at once
    assert late == ["late"]
    assert mb.remove(first) and not mb._interrupting()
    remove()
    second = mb.push("second")
    assert mb.interrupt(second) and woken == ["w"]
    mb.drain()
    assert not mb._interrupting()
    third = mb.push("third")
    assert mb.interrupt(third)
    done()
    assert not mb._interrupting() and not mb.interrupt(third)
