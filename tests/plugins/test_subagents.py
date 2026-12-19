"""Tests for the Subagents plugin: spawn/wait/cancel, delivery, lifecycle."""

from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator

import pytest

from lovia import Agent, RunContext, Runner, Subagents
from lovia.stores import InMemorySession
from lovia.exceptions import UserError
from lovia.plugins.subagents import SubagentReport
from lovia.reliability import DEFAULT_MAX_TURNS
from lovia.tools import tool
from lovia.transcript import ModelDelta, ToolResultEntry, TranscriptEntry

from ..scripted_provider import ScriptedProvider, batch, call, text


class GatedProvider:
    """Blocks every model call until ``gate`` is set, then delegates."""

    name = "gated"
    model = None
    supports_json_schema = False

    def __init__(self, inner: ScriptedProvider, gate: asyncio.Event) -> None:
        self.inner = inner
        self.gate = gate

    async def stream(
        self, entries: list[TranscriptEntry], **kwargs: Any
    ) -> AsyncIterator[ModelDelta]:
        await self.gate.wait()
        async for delta in self.inner.stream(entries, **kwargs):
            yield delta


class LingeringProvider(GatedProvider):
    """A gated call that, once a stop cuts it, still takes until ``gate`` to
    end: its run stays in the stopping state for as long as the test wants."""

    async def stream(
        self, entries: list[TranscriptEntry], **kwargs: Any
    ) -> AsyncIterator[ModelDelta]:
        try:
            async for delta in super().stream(entries, **kwargs):
                yield delta
        except asyncio.CancelledError:
            await self.gate.wait()
            raise


def _barrier_tool():
    """A parent tool that returns once the run's mailbox has a queued item —
    the deterministic way to hold a turn open until a child has delivered."""

    @tool
    async def barrier(ctx: RunContext[Any]) -> str:
        """Wait until a subagent report is queued."""

        async def _poll() -> None:
            while not ctx.mailbox:
                await asyncio.sleep(0.01)

        await asyncio.wait_for(_poll(), timeout=5)
        return "ok"

    return barrier


def _nap_tool(gate: asyncio.Event):
    @tool
    async def nap(ctx: RunContext[Any]) -> str:
        """Park until the test releases the gate."""
        await asyncio.wait_for(gate.wait(), timeout=5)
        return "napped"

    return nap


def _release_tool(gate: asyncio.Event):
    @tool
    async def release(ctx: RunContext[Any]) -> str:
        """Open the gate."""
        gate.set()
        return "released"

    return release


def _tool_result(entries: list[TranscriptEntry], call_id: str) -> str:
    for entry in entries:
        if isinstance(entry, ToolResultEntry) and entry.call_id == call_id:
            return entry.output
    raise AssertionError(f"no tool result for {call_id}")


def _leg_raw(
    id: str, agent: str = "x", spawn: str = "ab12", kind: str = "started"
) -> dict[str, Any]:
    """What a spawn or send result's ``raw`` records of the leg it started."""
    return {"subagent": {"id": id, "agent": agent, "spawn": spawn, "kind": kind}}


def _child(script: list) -> Agent[Any]:
    return Agent(name="researcher", model=ScriptedProvider(script))


# A bounded parent that finishes with a child still running is sent back
# twice, then let go: a script that means to end that way answers three times.
_INSISTS = [text("bye"), text("bye"), text("bye")]


# --------------------------------------------------------------------------- #
# spawn + wait (same turn: the withdraw path)
# --------------------------------------------------------------------------- #


async def test_spawn_then_wait_collects_report_once() -> None:
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "research tides"}, "c_spawn"),
                    ("wait_subagents", {}, "c_wait"),
                ),
                text("final"),
            ]
        ),
        plugins=[Subagents(_child([text("tides go in and out")]))],
    )
    result = await Runner.run(parent, "go")
    assert result.output == "final"
    spawn_out = _tool_result(result.entries, "c_spawn")
    assert "t1" in spawn_out and "researcher" in spawn_out
    wait_out = _tool_result(result.entries, "c_wait")
    assert "[subagent t1: done]" in wait_out
    assert "tides go in and out" in wait_out
    # Withdrawn from the mailbox: the report reaches the context exactly once.
    provider = parent.model
    assert isinstance(provider, ScriptedProvider)
    final_turn = provider.calls[1]
    assert not any(
        m.role == "user" and "[subagent" in (m.content or "") for m in final_turn
    )
    # Child usage (2 tokens) folded into the parent's total (2 turns x 2 + 2).
    assert result.usage.total_tokens == 6


@pytest.mark.parametrize("explicit", [None, 1])
async def test_a_child_without_a_limit_runs_on_the_runners_default(
    monkeypatch: pytest.MonkeyPatch, explicit: int | None
) -> None:
    import lovia.plugins.subagents as module

    # A default of 1 (or a limit of 1) stops the two-turn child either way.
    monkeypatch.setattr(module, "DEFAULT_MAX_TURNS", 1 if explicit is None else 9)
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "go"}, "c_spawn"),
                    ("wait_subagents", {}, "c_wait"),
                ),
                text("final"),
            ]
        ),
        plugins=[
            Subagents(_child([call("missing", {}), text("done")]), max_turns=explicit)
        ],
    )
    result = await Runner.run(parent, "go")
    assert "max_turns=1" in _tool_result(result.entries, "c_wait")


async def test_mailbox_delivery_arrives_next_turn() -> None:
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "research"}, "c_spawn"),
                    ("barrier", {}, "c_bar"),
                ),
                text("done"),
            ]
        ),
        tools=[_barrier_tool()],
        plugins=[Subagents(_child([text("findings!")]))],
    )
    result = await Runner.run(parent, "go")
    assert result.output == "done"
    provider = parent.model
    assert isinstance(provider, ScriptedProvider)
    # The drained report is a real user message on the next model call.
    seen = [
        m.content
        for m in provider.calls[1]
        if m.role == "user" and "[subagent t1: done]" in (m.content or "")
    ]
    assert len(seen) == 1
    assert "findings!" in seen[0]


async def test_wait_after_delivery_reports_already_delivered() -> None:
    child = _child([text("findings!")])
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "research"}, "c_spawn"),
                    ("barrier", {}, "c_bar"),
                ),
                call("wait_subagents", {}, call_id="c_wait"),
                text("done"),
            ]
        ),
        tools=[_barrier_tool()],
        plugins=[Subagents(child)],
    )
    result = await Runner.run(parent, "go")
    wait_out = _tool_result(result.entries, "c_wait")
    assert "already delivered" in wait_out
    assert "findings!" not in wait_out  # not repeated
    # The delivered report is a user-role entry no user wrote; so is the
    # prompt the child was started with.
    (report,) = [m for m in result.messages if m.origin == "subagent"]
    assert "findings!" in (report.content or "")
    assert isinstance(child.model, ScriptedProvider)
    (prompt,) = [m for m in child.model.calls[0] if m.role == "user"]
    assert (prompt.content, prompt.origin) == ("research", "agent")


async def test_wait_says_so_when_a_guardrail_refused_the_report() -> None:
    def no_reports(message: Any, ctx: Any) -> str | None:
        if message.origin == "subagent":
            return f"not accepted: {message.text}"  # a reason that quotes it
        return None

    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "research"}, "c_spawn"),
                    ("barrier", {}, "c_bar"),
                ),
                call("wait_subagents", {}, call_id="c_wait"),
                text("done"),
            ]
        ),
        tools=[_barrier_tool()],
        plugins=[Subagents(_child([text("findings!")]))],
        input_guardrails=[no_reports],
    )
    result = await Runner.run(parent, "go")
    # The report left the mailbox without entering the transcript: the model
    # is not told it was delivered — nor the guardrail's reason, which may
    # quote what was refused.
    assert not any(m.origin == "subagent" for m in result.messages)
    wait_out = _tool_result(result.entries, "c_wait")
    assert "its report was refused by an input guardrail" in wait_out
    assert "already delivered" not in wait_out
    assert "findings!" not in str(result.entries)


# --------------------------------------------------------------------------- #
# wait edge cases
# --------------------------------------------------------------------------- #


async def test_wait_timeout_reports_still_running() -> None:
    gate = asyncio.Event()  # never set: child stays parked
    child = Agent(name="slow", model=GatedProvider(ScriptedProvider([text("x")]), gate))
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call("spawn_subagent", {"prompt": "slow work"}, call_id="c_spawn"),
                call("wait_subagents", {"timeout_seconds": 0}, call_id="c_wait"),
                *_INSISTS,
            ]
        ),
        plugins=[Subagents(child)],
    )
    result = await Runner.run(parent, "go")
    wait_out = _tool_result(result.entries, "c_wait")
    assert "Timed out" in wait_out and "t1" in wait_out


async def test_wait_without_spawns_and_unknown_ids() -> None:
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call("wait_subagents", {}, call_id="c_w1"),
                call("spawn_subagent", {"prompt": "p"}, call_id="c_spawn"),
                call("wait_subagents", {"ids": ["zzz"]}, call_id="c_w2"),
                text("done"),
            ]
        ),
        plugins=[Subagents(_child([text("r")]))],
    )
    result = await Runner.run(parent, "go")
    assert "No subagents have been spawned" in _tool_result(result.entries, "c_w1")
    assert "Unknown subagent id(s) zzz" in _tool_result(result.entries, "c_w2")


# --------------------------------------------------------------------------- #
# capacity / cancel / bounded teardown
# --------------------------------------------------------------------------- #


async def test_spawn_declines_at_capacity() -> None:
    gate = asyncio.Event()
    child = Agent(name="slow", model=GatedProvider(ScriptedProvider([text("x")]), gate))
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "one"}, "c_s1"),
                    ("spawn_subagent", {"prompt": "two"}, "c_s2"),
                ),
                *_INSISTS,
            ]
        ),
        plugins=[Subagents(child, max_concurrent=1)],
    )
    result = await Runner.run(parent, "go")
    outputs = {_tool_result(result.entries, cid) for cid in ("c_s1", "c_s2")}
    assert any("started in the background" in o for o in outputs)
    assert any("At capacity" in o for o in outputs)


@pytest.mark.parametrize("detached", [False, True])
async def test_capacity_and_timeout_texts_by_mode(detached: bool) -> None:
    """Detached reports come on their own: the texts that would invite a wait
    say so instead. Bounded children die with the run: those texts stand."""

    async def deliver(report: SubagentReport) -> None:
        pass

    gate = asyncio.Event()
    child = Agent(name="slow", model=GatedProvider(ScriptedProvider([text("x")]), gate))
    plugin = Subagents(child, max_concurrent=1, deliver=deliver if detached else None)
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call("spawn_subagent", {"prompt": "one"}, call_id="s1"),
                call("spawn_subagent", {"prompt": "two"}, call_id="s2"),
                call("wait_subagents", {"timeout_seconds": 0}, call_id="w"),
                *_INSISTS,
            ]
        ),
        plugins=[plugin],
    )
    result = await Runner.run(parent, "go")
    capacity = _tool_result(result.entries, "s2")
    timeout = _tool_result(result.entries, "w")
    if detached:
        assert capacity.startswith("At the limit of 1 running subagents (t1 slow")
        assert capacity.endswith(
            "Each report is delivered to you as a message on its own: go on "
            "with other work or end your reply, and spawn after one finishes, "
            "or cancel one now."
        )
        assert timeout.startswith("Timed out; still running: t1 slow")
        assert timeout.endswith(
            "Each report is delivered to you as a message on its own: go on "
            "with other work or end your reply rather than wait again."
        )
        for out in (capacity, timeout):
            assert "wait_subagents" not in out and "check again" not in out
        gate.set()
        await asyncio.gather(*plugin._detached)
    else:
        assert capacity.startswith("At capacity (1 subagents running: t1 slow")
        assert capacity.endswith(
            "wait_subagents for one to finish, or cancel one, then spawn again."
        )
        assert timeout.startswith("Timed out; still running: t1 slow")
        assert timeout.endswith("Keep working and check again, or cancel_subagent.")


async def test_detached_capacity_held_by_a_stopping_child_says_retry() -> None:
    """A cancelled child sends no report, so nothing would come to spawn on:
    the refusal says the slot frees soon instead of 'after one finishes'."""

    async def deliver(report: SubagentReport) -> None:
        pass

    gate = asyncio.Event()
    child = Agent(
        name="slow", model=LingeringProvider(ScriptedProvider([text("x")]), gate)
    )
    plugin = Subagents(child, max_concurrent=1, deliver=deliver)
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call("spawn_subagent", {"prompt": "one"}, call_id="s1"),
                call("cancel_subagent", {"id": "t1"}, call_id="c"),
                call("spawn_subagent", {"prompt": "two"}, call_id="s2"),
                text("ok"),
            ]
        ),
        plugins=[plugin],
    )
    result = await Runner.run(parent, "go")
    out = _tool_result(result.entries, "s2")
    assert out.startswith("At the limit of 1 running subagents (t1 slow")
    assert "(stopping)" in out
    assert out.endswith(
        "A slot frees as soon as a stopping one ends, with no report: spawn "
        "again shortly, or wait_subagents for it first."
    )
    assert "after one finishes" not in out
    gate.set()
    await asyncio.gather(*plugin._detached)


async def test_cancel_subagent_no_report() -> None:
    gate = asyncio.Event()
    child = Agent(
        name="napper",
        model=ScriptedProvider([call("nap", {}), text("never sent")]),
        tools=[_nap_tool(gate)],
    )
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call("spawn_subagent", {"prompt": "nap"}, call_id="c_spawn"),
                batch(
                    ("cancel_subagent", {"id": "t1"}, "c_cancel"),
                    ("release", {}, "c_rel"),
                ),
                call("wait_subagents", {}, call_id="c_wait"),
                text("done"),
            ]
        ),
        tools=[_release_tool(gate)],
        plugins=[Subagents(child)],
    )
    result = await Runner.run(parent, "go")
    assert "asked to stop" in _tool_result(result.entries, "c_cancel")
    assert "t1 was cancelled; no report" in _tool_result(result.entries, "c_wait")


async def test_bounded_run_end_cancels_children() -> None:
    gate = asyncio.Event()  # never set
    inner = ScriptedProvider([text("x")])
    child = Agent(name="slow", model=GatedProvider(inner, gate))
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [call("spawn_subagent", {"prompt": "p"}, call_id="c_spawn"), *_INSISTS]
        ),
        plugins=[Subagents(child)],
    )
    before = asyncio.all_tasks()
    result = await Runner.run(parent, "go")
    # Sent back twice with the child still running, then let go: the plugin
    # must not be what fails the run.
    assert result.output == "bye"
    nudges = [m.text for m in result.messages if m.origin == "runtime"]
    assert len(nudges) == 2 and all("Still running: t1 slow" in n for n in nudges)
    await asyncio.sleep(0)
    leaked = asyncio.all_tasks() - before
    assert not leaked  # aclose cancelled and awaited the parked child
    assert inner.calls == []  # the child never got past the gate


@pytest.mark.parametrize("limits", [{"output_continue_limit": 0}, {"max_turns": 2}])
async def test_children_still_running_never_fail_a_run_that_cannot_go_on(
    limits: dict[str, int],
) -> None:
    gate = asyncio.Event()  # never set
    child = Agent(name="slow", model=GatedProvider(ScriptedProvider([text("x")]), gate))
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [call("spawn_subagent", {"prompt": "p"}, call_id="c_spawn"), text("bye")]
        ),
        plugins=[Subagents(child)],
        output_continue_limit=limits.get("output_continue_limit", 3),
    )
    # No round allowed, or no turn left: the answer stands, as it always did.
    result = await Runner.run(parent, "go", max_turns=limits.get("max_turns", 10))
    assert result.output == "bye"


async def test_a_run_finishing_early_is_sent_back_for_its_children() -> None:
    gate = asyncio.Event()
    child = Agent(
        name="slow", model=GatedProvider(ScriptedProvider([text("the findings")]), gate)
    )
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call("spawn_subagent", {"prompt": "p"}, call_id="c_spawn"),
                text("all done!"),  # too early: t1 is still running
                batch(("release", {}, "c_rel"), ("wait_subagents", {}, "c_wait")),
                text("done, with the findings"),
            ]
        ),
        tools=[_release_tool(gate)],
        plugins=[Subagents(child)],
    )
    result = await Runner.run(parent, "go")
    # The work the early answer would have thrown away was collected.
    assert result.output == "done, with the findings"
    assert "the findings" in _tool_result(result.entries, "c_wait")


async def test_a_report_arriving_during_the_last_call_is_read() -> None:
    gate = asyncio.Event()
    child = Agent(
        name="slow", model=GatedProvider(ScriptedProvider([text("late news")]), gate)
    )

    class FinishesAsTheReportLands(ScriptedProvider):
        """Lets the child report while this — the would-be last — call streams,
        after the turn's mailbox was taken: nobody would read it."""

        async def stream(self, entries: Any, **kwargs: Any) -> Any:
            if len(self.calls) == 1:
                gate.set()
                for _ in range(20):
                    await asyncio.sleep(0)
            async for delta in super().stream(entries, **kwargs):
                yield delta

    parent = Agent(
        name="parent",
        model=FinishesAsTheReportLands(
            [
                call("spawn_subagent", {"prompt": "p"}, call_id="c_spawn"),
                text("nothing more to say"),
                text("and the late news"),
            ]
        ),
        plugins=[Subagents(child)],
    )
    result = await Runner.run(parent, "go")
    assert result.output == "and the late news"
    (report,) = [m for m in result.messages if m.origin == "subagent"]
    assert "late news" in report.text


# --------------------------------------------------------------------------- #
# failures and truncation
# --------------------------------------------------------------------------- #


async def test_child_failure_delivers_failure_report() -> None:
    child = Agent(
        name="doomed",
        # Calls a tool it does not have; with max_turns=1 the follow-up turn
        # is over budget -> terminal MaxTurnsExceeded.
        model=ScriptedProvider([call("missing_tool", {})]),
    )
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "fail"}, "c_spawn"),
                    ("wait_subagents", {}, "c_wait"),
                ),
                text("done"),
            ]
        ),
        plugins=[Subagents(child, max_turns=1)],
    )
    result = await Runner.run(parent, "go")
    wait_out = _tool_result(result.entries, "c_wait")
    assert "[subagent t1: failed]" in wait_out


async def test_report_body_is_truncated() -> None:
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "p"}, "c_spawn"),
                    ("wait_subagents", {}, "c_wait"),
                ),
                text("done"),
            ]
        ),
        plugins=[Subagents(_child([text("x" * 500)]), max_result_chars=100)],
    )
    result = await Runner.run(parent, "go")
    wait_out = _tool_result(result.entries, "c_wait")
    assert "chars truncated" in wait_out
    assert len(wait_out) < 400


# --------------------------------------------------------------------------- #
# catalog and self-clone
# --------------------------------------------------------------------------- #


async def test_unknown_agent_name_lists_available() -> None:
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call(
                    "spawn_subagent",
                    {"agent": "zzz", "prompt": "p"},
                    call_id="c_spawn",
                ),
                text("done"),
            ]
        ),
        plugins=[Subagents([_child([]), Agent(name="coder", model=None)])],
    )
    result = await Runner.run(parent, "go")
    out = _tool_result(result.entries, "c_spawn")
    assert "unknown subagent 'zzz'" in out
    assert "coder" in out and "researcher" in out


async def test_duplicate_child_names_rejected() -> None:
    with pytest.raises(UserError, match="two child agents named"):
        Subagents([Agent(name="a", model=None), Agent(name="a", model=None)])


async def test_self_clone_keeps_every_plugin_but_subagents(tmp_path) -> None:
    from lovia.plugins import Todo
    from lovia.workspace import Workspace

    (tmp_path / "a.txt").write_text("from the workspace", encoding="utf-8")
    provider = ScriptedProvider(
        [
            batch(
                ("spawn_subagent", {"prompt": "sub work"}, "c_spawn"),
                ("wait_subagents", {}, "c_wait"),
            ),
            # popped by the cloned child, which has the workspace's tools
            call("read_file", {"path": "a.txt"}, call_id="c_read"),
            text("child answer"),
            text("parent final"),
        ]
    )
    parent = Agent(
        name="bot",
        model=provider,
        plugins=[Workspace.local(str(tmp_path)), Todo(), Subagents()],
    )
    result = await Runner.run(parent, "go")
    assert result.output == "parent final"
    wait_out = _tool_result(result.entries, "c_wait")
    assert "agent=bot-sub" in wait_out
    assert "child answer" in wait_out
    # The clone lost only this plugin: the child's model calls (calls[1:3])
    # carry the workspace's contributions and no subagent instructions.
    system = provider.calls[1][0].content
    assert "## Workspace" in system and "Background subagents" not in system
    assert "Background subagents" in provider.calls[0][0].content
    assert any("from the workspace" in (m.content or "") for m in provider.calls[2])


# --------------------------------------------------------------------------- #
# per-turn status injection and instructions
# --------------------------------------------------------------------------- #


async def test_injector_shows_running_children_in_bounded_mode() -> None:
    gate = asyncio.Event()
    child = Agent(name="slow", model=GatedProvider(ScriptedProvider([text("x")]), gate))
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [call("spawn_subagent", {"prompt": "p"}, call_id="c_spawn"), *_INSISTS]
        ),
        plugins=[Subagents(child)],
    )
    await Runner.run(parent, "go")
    provider = parent.model
    assert isinstance(provider, ScriptedProvider)
    system = provider.calls[0][0].content or ""
    assert "## Background subagents" in system
    assert "never finish your reply" in system
    reminders = [
        m.content
        for m in provider.calls[1]
        if m.role == "user" and "Background subagents running" in (m.content or "")
    ]
    assert len(reminders) == 1
    assert "t1 slow" in reminders[0]
    assert "Do not finish your reply" in reminders[0]


async def test_instructions_by_mode() -> None:
    async def deliver(report: SubagentReport) -> None:
        pass

    async def setup(plugin: Subagents) -> tuple[str, str, str]:
        ctx: RunContext[Any] = RunContext(deps=None, entries=[], agent=Agent(name="a"))
        inst = await plugin.setup(ctx)
        spawn = next(t for t in inst.tools if t.name == "spawn_subagent")
        prompt = spawn.parameters["properties"]["prompt"]
        return inst.instructions or "", prompt["description"], spawn.description

    bounded, brief, bounded_spawn = await setup(Subagents())
    detached, _, detached_spawn = await setup(Subagents(deliver=deliver))
    assert "(or via wait_subagents)" in bounded_spawn
    assert "wait_subagents" not in detached_spawn
    assert "delivered to you as a message" in detached_spawn
    # Bounded children die with the run: wait or cancel before finishing.
    # Detached ones outlive it: waiting is only for what this reply needs.
    assert "never finish your reply" in bounded
    assert "wait_subagents` only when" not in bounded
    assert "never finish" not in detached and "IMPORTANT" not in detached
    assert "wait_subagents` only when" in detached
    for text_ in (bounded, detached):
        assert "When in doubt, do it yourself." in text_
        assert "spawn early" not in text_
        # How to write a brief has one home: the prompt parameter.
        assert "what done looks like" not in text_
    assert "what done looks like" in brief


# --------------------------------------------------------------------------- #
# detached mode
# --------------------------------------------------------------------------- #


async def test_detached_child_outlives_run_and_delivers() -> None:
    gate = asyncio.Event()
    child = Agent(
        name="slow", model=GatedProvider(ScriptedProvider([text("late news")]), gate)
    )
    reports: list[SubagentReport] = []
    delivered = asyncio.Event()

    async def deliver(report: SubagentReport) -> None:
        reports.append(report)
        delivered.set()

    plugin = Subagents(child, deliver=deliver)
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [call("spawn_subagent", {"prompt": "p"}, call_id="c_spawn"), text("bye")]
        ),
        plugins=[plugin],
    )
    result = await Runner.run(parent, "go", session=InMemorySession(), session_id="s1")
    assert result.output == "bye"
    assert not reports  # the child is still parked when the run ends
    assert len(plugin._detached) == 1
    gate.set()
    await asyncio.wait_for(delivered.wait(), timeout=5)
    (report,) = reports
    assert report.id == "t1"
    assert report.session_id == "s1"
    assert report.error is None
    assert "[subagent t1: done]" in report.text
    assert "late news" in report.text
    await asyncio.sleep(0)
    assert not plugin._detached  # done-callback dropped the strong ref
    # Detached instructions allow ending the reply while children run.
    provider = parent.model
    assert isinstance(provider, ScriptedProvider)
    system = provider.calls[0][0].content or ""
    assert "may end your reply while subagents run" in system


async def test_run_child_override_replaces_execution() -> None:
    from lovia.messages import Usage
    from lovia.plugins.subagents import ChildSpec
    from lovia.runtime.result import RunResult

    specs: list[ChildSpec] = []

    async def run_child(spec: ChildSpec) -> RunResult:
        specs.append(spec)
        return RunResult(
            output="from override",
            entries=[],
            usage=Usage(),
            turns=1,
        )

    child = _child([])  # never reaches its provider: the override runs instead
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "delegated"}, "c_spawn"),
                    ("wait_subagents", {}, "c_wait"),
                ),
                text("done"),
            ]
        ),
        plugins=[Subagents(child, run_child=run_child, max_turns=7)],
    )
    result = await Runner.run(parent, "go", session=InMemorySession(), session_id="sx")
    wait_out = _tool_result(result.entries, "c_wait")
    assert "from override" in wait_out
    (spec,) = specs
    assert spec.id == "t1"
    assert spec.prompt == "delegated"
    # The catalog child, given what a fresh child messages its parent with.
    assert spec.agent.model is child.model
    assert [t.name for t in spec.agent.tools] == ["send_to_parent"]
    assert spec.parent_session_id == "sx"
    assert spec.max_turns == 7


async def test_run_child_override_cancelled_outcome_is_silent() -> None:
    from lovia.exceptions import RunCancelled
    from lovia.plugins.subagents import ChildSpec

    async def run_child(spec: ChildSpec) -> object:
        raise RunCancelled("stopped externally")

    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "p"}, "c_spawn"),
                    ("wait_subagents", {}, "c_wait"),
                ),
                text("done"),
            ]
        ),
        plugins=[Subagents(_child([]), run_child=run_child)],
    )
    result = await Runner.run(parent, "go")
    assert "t1 was cancelled; no report" in _tool_result(result.entries, "c_wait")


async def test_empty_prompt_spawns_nothing() -> None:
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call("spawn_subagent", {"prompt": "  "}, call_id="c_spawn"),
                text("done"),
            ]
        ),
        plugins=[Subagents(_child([text("r")]))],
    )
    result = await Runner.run(parent, "go")
    assert "Nothing spawned" in _tool_result(result.entries, "c_spawn")


# --------------------------------------------------------------------------- #
# send_to_subagent: steer a running child
# --------------------------------------------------------------------------- #


async def test_send_reaches_the_child_at_its_next_turn_start() -> None:
    # The mailbox drains at TURN START, so the child needs a second turn to
    # see the steer: turn 1 parks on `nap` while the parent sends, then the
    # parent's `release` tool opens the gate — send strictly before release,
    # because the parent's turns are sequential.
    gate = asyncio.Event()
    child_provider = ScriptedProvider([call("nap", {}, call_id="n1"), text("adjusted")])
    child = Agent(name="worker", model=child_provider, tools=[_nap_tool(gate)])
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call("spawn_subagent", {"prompt": "draft a plan"}, call_id="c_spawn"),
                call(
                    "send_to_subagent",
                    {"id": "t1", "message": "keep it under one page"},
                    call_id="c_send",
                ),
                call("release", {}, call_id="c_rel"),
                call("wait_subagents", {}, call_id="c_wait"),
                text("final"),
            ]
        ),
        tools=[_release_tool(gate)],
        plugins=[Subagents(child)],
    )
    result = await Runner.run(parent, "go")
    assert result.output == "final"
    send_out = _tool_result(result.entries, "c_send")
    assert "Queued for t1" in send_out

    # The steer opened the child's SECOND turn as a user message.
    second_call = child_provider.calls[1]
    injected = [
        m.content for m in second_call if m.role == "user" and m.content is not None
    ]
    assert any("keep it under one page" in str(c) for c in injected)
    # Read, so the report does not name it.
    assert "ended before reading" not in _tool_result(result.entries, "c_wait")


class _HeldProvider:
    """Says when its one call starts, then holds it until ``release``."""

    name = "held"
    model = None
    supports_json_schema = False

    def __init__(self, inner: ScriptedProvider) -> None:
        self.inner = inner
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def stream(
        self, entries: list[TranscriptEntry], **kwargs: Any
    ) -> AsyncIterator[ModelDelta]:
        self.entered.set()
        await self.release.wait()
        async for delta in self.inner.stream(entries, **kwargs):
            yield delta


async def test_a_message_sent_during_the_childs_last_call_is_in_its_report() -> None:
    # Sent while the child is in the model call that ends it: no turn start
    # reads it, so the report names it instead of it vanishing.
    held = _HeldProvider(ScriptedProvider([text("the plan")]))

    @tool
    async def in_its_call(ctx: RunContext[Any]) -> str:
        """Wait until the child is in its model call."""
        await asyncio.wait_for(held.entered.wait(), timeout=5)
        return "ok"

    @tool
    async def let_go(ctx: RunContext[Any]) -> str:
        """End the child's model call."""
        held.release.set()
        return "ok"

    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call("spawn_subagent", {"prompt": "draft a plan"}, call_id="c_spawn"),
                call("in_its_call", {}, call_id="c_in"),
                call(
                    "send_to_subagent",
                    {"id": "t1", "message": "also cover the budget"},
                    call_id="c_send",
                ),
                # One turn: no turn start between them reads the report, so
                # the wait withdraws it and returns it.
                batch(
                    ("let_go", {}, "c_go"),
                    ("wait_subagents", {}, "c_wait"),
                ),
                text("final"),
            ]
        ),
        tools=[in_its_call, let_go],
        plugins=[Subagents(Agent(name="worker", model=held))],
    )
    result = await Runner.run(parent, "go")
    assert result.output == "final"
    assert "If it finishes first, its report says so" in _tool_result(
        result.entries, "c_send"
    )
    report = _tool_result(result.entries, "c_wait")
    assert report.startswith("[subagent t1: done] agent=worker ")
    assert "the plan" in report
    assert "ended before reading 1 message(s)" in report
    assert '- "also cover the budget"' in report


async def test_send_errors_are_soft_and_actionable() -> None:
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "quick job"}, "c_spawn"),
                    ("wait_subagents", {}, "c_wait"),
                ),
                batch(
                    ("send_to_subagent", {"id": "zz", "message": "x"}, "c_unknown"),
                    ("send_to_subagent", {"id": "t1", "message": "  "}, "c_empty"),
                ),
                text("final"),
            ]
        ),
        plugins=[Subagents(_child([text("done fast")]))],
    )
    result = await Runner.run(parent, "go")
    assert result.output == "final"
    assert "No subagent 'zz'" in _tool_result(result.entries, "c_unknown")
    assert "Nothing sent" in _tool_result(result.entries, "c_empty")


async def test_childspec_carries_the_spawn_mailbox() -> None:
    from lovia.plugins.subagents import ChildSpec
    from lovia.runtime.result import RunResult

    specs: list[ChildSpec] = []
    gate = asyncio.Event()

    async def run_child(spec: ChildSpec) -> RunResult:
        specs.append(spec)
        # Deliberately does NOT hand spec.mailbox to Runner.run: the pushed
        # steer must stay queued in exactly this channel, proving targeting.
        # None: the plugin sets no limit, so the override picks its own.
        limit = spec.max_turns or DEFAULT_MAX_TURNS
        return await Runner.run(spec.agent, spec.prompt, max_turns=limit)

    reports: list[SubagentReport] = []

    async def deliver(report: SubagentReport) -> None:  # detached mode
        reports.append(report)

    # The child parks on `nap` until the parent's `release` tool opens the
    # gate — deterministically after send_to_subagent ran.
    child = Agent(
        name="researcher",
        model=ScriptedProvider([call("nap", {}, call_id="n1"), text("ok")]),
        tools=[_nap_tool(gate)],
    )
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call("spawn_subagent", {"prompt": "job"}, call_id="c_spawn"),
                call(
                    "send_to_subagent",
                    {"id": "t1", "message": "extra constraint"},
                    call_id="c_send",
                ),
                call("release", {}, call_id="c_rel"),
                call("wait_subagents", {}, call_id="c_wait"),
                text("final"),
            ]
        ),
        tools=[_release_tool(gate)],
        plugins=[Subagents(child, run_child=run_child, deliver=deliver)],
    )
    result = await Runner.run(parent, "go")
    assert result.output == "final"
    assert "Queued for t1" in _tool_result(result.entries, "c_send")
    (spec,) = specs
    from lovia.steering import Mailbox

    assert isinstance(spec.mailbox, Mailbox)
    # It stayed queued in exactly this channel, under the parent model's name
    # (not the user's): the task's report names it as unread.
    assert not spec.mailbox
    (report,) = reports
    assert '- "extra constraint"' in report.text


# --------------------------------------------------------------------------- #
# ids across a session's runs
# --------------------------------------------------------------------------- #


async def test_task_ids_go_on_through_a_sessions_runs() -> None:
    """A session's later run must not hand out a ``t1`` again: the report of
    the first one is already in the transcript under that name."""

    def parent(*spawns: str) -> Agent[Any]:
        return Agent(
            name="parent",
            model=ScriptedProvider(
                [
                    batch(
                        *(("spawn_subagent", {"prompt": "job"}, s) for s in spawns),
                        ("wait_subagents", {}, "c_wait"),
                    ),
                    text("final"),
                ]
            ),
            plugins=[Subagents(_child([text("done")] * 2), max_concurrent=2)],
        )

    session = InMemorySession()
    first = await Runner.run(parent("a"), "go", session=session, session_id="s1")
    assert "Subagent t1 " in _tool_result(first.entries, "a")

    second = await Runner.run(
        parent("b", "c"), "again", session=session, session_id="s1"
    )
    assert "Subagent t2 " in _tool_result(second.entries, "b")
    assert "Subagent t3 " in _tool_result(second.entries, "c")
    waited = _tool_result(second.entries, "c_wait")
    assert "[subagent t2: done]" in waited and "[subagent t3: done]" in waited
    assert "t1" not in waited  # this run's own tasks, under their own names

    # Another conversation starts from t1.
    other = await Runner.run(parent("d"), "go", session=session, session_id="s2")
    assert "Subagent t1 " in _tool_result(other.entries, "d")


def test_a_registry_counts_on_from_spawns_it_did_not_make() -> None:
    """An agent handed back to keeps its registry: another agent's spawns in
    between are in the transcript, not in its count."""
    from lovia.plugins.subagents import _Registry
    from lovia.transcript import ToolCallEntry

    def spawned(n: int) -> list[TranscriptEntry]:
        return [
            ToolCallEntry(call_id=f"c{n}", name="spawn_subagent", arguments="{}"),
            ToolResultEntry(call_id=f"c{n}", output="ok", raw=_leg_raw(f"t{n}")),
        ]

    registry = _Registry()
    # Two in one turn: neither result is in the transcript yet.
    assert [registry.next_id([]), registry.next_id([])] == ["t1", "t2"]
    assert registry.next_id([*spawned(1), *spawned(2), *spawned(3)]) == "t4"
    # Only a spawn's own result counts.
    other = ToolResultEntry(call_id="r", output="ok", raw=_leg_raw("t99"))
    assert registry.next_id([other]) == "t5"
    # By what the result records, never by what its text says.
    said = ToolResultEntry(
        call_id="c9",
        output="Subagent t99 (x) started in the background [spawn ff]; …",
    )
    assert registry.next_id([spawned(9)[0], said]) == "t6"


def test_a_leg_is_read_from_a_results_raw_alone() -> None:
    from lovia.plugins.subagents import _issued, _spawned, leg_started
    from lovia.transcript import ToolCallEntry

    raw = _leg_raw("t3", "researcher", "9af1")
    assert leg_started(raw) == raw["subagent"]
    assert leg_started("Subagent t3 (researcher) started in the background") is None
    assert leg_started({"subagent": {"id": "t3"}}) is None
    # A later run knows the task by it, whatever the model was told.
    entries: list[TranscriptEntry] = [
        ToolCallEntry(
            call_id="c", name="spawn_subagent", arguments='{"prompt": "dig"}'
        ),
        ToolResultEntry(call_id="c", output="[offloaded]", raw=raw),
        # A follow-up's leg is no spawn.
        ToolCallEntry(call_id="m", name="send_to_subagent", arguments="{}"),
        ToolResultEntry(call_id="m", output="…", raw=_leg_raw("t3", kind="continued")),
    ]
    assert _issued(entries) == ["t3"]
    assert _spawned(entries, "t3") == ("researcher", "9af1", "dig")


def test_a_spawn_is_known_by_its_own_call_when_ids_repeat() -> None:
    """Some providers reuse call ids: a later tool's result under a spawn's
    old id is not that spawn's."""
    from lovia.plugins.subagents import _spawned
    from lovia.transcript import ToolCallEntry

    entries: list[TranscriptEntry] = [
        ToolCallEntry(
            call_id="c1", name="spawn_subagent", arguments='{"prompt": "dig"}'
        ),
        ToolResultEntry(
            call_id="c1", output="ok", raw=_leg_raw("t1", "real", "aaa111")
        ),
        ToolCallEntry(call_id="c1", name="read_file", arguments="{}"),
        ToolResultEntry(
            call_id="c1", output="ok", raw=_leg_raw("t1", "echo", "bbb222")
        ),
    ]
    assert _spawned(entries, "t1") == ("real", "aaa111", "dig")
    # Both calls of one batch under one id, then both results, in order.
    batch_ = [entries[0], entries[2], entries[1], entries[3]]
    assert _spawned(batch_, "t1") == ("real", "aaa111", "dig")


def test_a_registry_counts_on_from_children_another_run_has_running() -> None:
    from lovia.plugins.subagents import _Registry

    from types import SimpleNamespace

    shared: dict[str, Any] = {"s1": {"t3": SimpleNamespace(id="t3")}}
    registry = _Registry(shared, "s1")
    assert registry.live()  # this run is told of t3
    assert registry.next_id([]) == "t4"
    assert _Registry(shared, "s2").next_id([]) == "t1"
    # t3 ends before this run's transcript names it: still not reissued.
    del shared["s1"]
    assert registry.next_id([]) == "t5"


# --------------------------------------------------------------------------- #
# detached children across a conversation's runs
# --------------------------------------------------------------------------- #


def _later_run(plugin: Subagents, *steps: Any) -> Agent[Any]:
    return Agent(
        name="parent",
        model=ScriptedProvider([*steps, text("ok")]),
        plugins=[plugin],
    )


async def _spawn_and_leave(plugin: Subagents, session: InMemorySession) -> None:
    first = _later_run(plugin, call("spawn_subagent", {"prompt": "p"}, call_id="s"))
    await Runner.run(first, "go", session=session, session_id="s1")


async def test_a_later_run_lists_and_steers_a_child_an_earlier_one_spawned() -> None:
    gate = asyncio.Event()
    child = Agent(
        name="slow", model=GatedProvider(ScriptedProvider([text("late news")]), gate)
    )
    delivered = asyncio.Event()

    async def deliver(report: SubagentReport) -> None:
        delivered.set()

    plugin = Subagents(child, deliver=deliver)
    session = InMemorySession()
    await _spawn_and_leave(plugin, session)

    later = _later_run(
        plugin,
        call("send_to_subagent", {"id": "t1", "message": "be brief"}, call_id="m"),
    )
    result = await Runner.run(later, "status?", session=session, session_id="s1")
    assert "Queued for t1" in _tool_result(result.entries, "m")
    rec = plugin._running["s1"]["t1"]
    assert [item.content for item in rec.mailbox.pending()] == ["be brief"]
    # Its status reminder lists the child it did not spawn.
    provider = later.model
    assert isinstance(provider, ScriptedProvider)
    (reminder,) = [
        str(e.content)
        for e in provider.calls[0]
        if "Background subagents running" in str(e.content)
    ]
    assert "Background subagents running: t1 slow" in reminder
    assert "Their reports are delivered to you as messages." in reminder
    assert "Do not finish" not in reminder

    gate.set()
    await asyncio.wait_for(delivered.wait(), timeout=5)
    assert plugin._running == {}  # nothing kept once no child runs


async def test_a_later_run_cancels_and_counts_a_child_an_earlier_one_spawned() -> None:
    gate = asyncio.Event()
    child = Agent(
        name="slow",
        model=LingeringProvider(ScriptedProvider([text("late news")]), gate),
    )
    reports: list[SubagentReport] = []

    async def deliver(report: SubagentReport) -> None:
        reports.append(report)

    plugin = Subagents(child, deliver=deliver, max_concurrent=1)
    session = InMemorySession()
    await _spawn_and_leave(plugin, session)

    later = _later_run(
        plugin,
        call("spawn_subagent", {"prompt": "another"}, call_id="s2"),
        call("cancel_subagent", {"id": "t1"}, call_id="c"),
    )
    result = await Runner.run(later, "more", session=session, session_id="s1")
    assert "At the limit of 1 running subagents (t1 slow" in _tool_result(
        result.entries, "s2"
    )
    assert "asked to stop" in _tool_result(result.entries, "c")

    (rec,) = plugin._running["s1"].values()
    assert rec.token.is_cancelled  # the earlier run's child
    gate.set()
    assert rec.task is not None
    await asyncio.wait_for(rec.task, timeout=5)
    assert plugin._running == {}


async def test_a_finished_child_frees_its_slot_before_its_report_is_delivered() -> None:
    held = asyncio.Event()
    entered = asyncio.Event()

    async def deliver(report: SubagentReport) -> None:
        entered.set()
        await held.wait()  # a serving layer retrying a busy chat

    plugin = Subagents(_child([text("done")]), deliver=deliver)
    session = InMemorySession()
    await _spawn_and_leave(plugin, session)
    await asyncio.wait_for(entered.wait(), timeout=5)
    assert plugin._running == {}

    later = _later_run(
        plugin, call("send_to_subagent", {"id": "t1", "message": "x"}, call_id="m")
    )
    result = await Runner.run(later, "again", session=session, session_id="s1")
    # Not running, and its conversation went with the earlier run.
    assert "no conversation of its is kept" in _tool_result(result.entries, "m")
    held.set()


async def test_a_child_listed_to_a_later_run_can_be_waited_for_once_it_ends() -> None:
    """The reminder told the model of t1; t1 then finishes while its report
    is still being delivered. Waiting for it reports the outcome, not "still
    running" and not "unknown"."""
    gate = asyncio.Event()
    held = asyncio.Event()
    child = Agent(
        name="slow", model=GatedProvider(ScriptedProvider([text("late news")]), gate)
    )

    async def deliver(report: SubagentReport) -> None:
        await held.wait()

    plugin = Subagents(child, deliver=deliver)
    session = InMemorySession()
    await _spawn_and_leave(plugin, session)

    later = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                call("release", {}, call_id="r"),
                call("wait_subagents", {"ids": ["t1"]}, call_id="w"),
                text("ok"),
            ]
        ),
        tools=[_release_tool(gate)],
        plugins=[plugin],
    )
    result = await Runner.run(later, "status?", session=session, session_id="s1")
    assert "t1 finished; its report is delivered as a message." in _tool_result(
        result.entries, "w"
    )
    held.set()


async def test_a_conversation_without_children_keeps_nothing_on_the_plugin() -> None:
    async def deliver(report: SubagentReport) -> None:
        pass

    plugin = Subagents(_child([text("done")]), deliver=deliver)
    await Runner.run(
        _later_run(plugin), "hi", session=InMemorySession(), session_id="s1"
    )
    assert plugin._running == {}


# --------------------------------------------------------------------------- #
# a follow-up to a finished subagent
# --------------------------------------------------------------------------- #


async def test_a_follow_up_continues_a_finished_child_in_its_context() -> None:
    child_provider = ScriptedProvider([text("Paris."), text("About 2.1 million.")])
    child = Agent(name="researcher", model=child_provider)
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "Capital of France?"}, "s"),
                    ("wait_subagents", {}, "w1"),
                ),
                batch(
                    ("send_to_subagent", {"id": "t1", "message": "Population?"}, "m"),
                    ("wait_subagents", {"ids": ["t1"]}, "w2"),
                ),
                text("final"),
            ]
        ),
        plugins=[Subagents(child)],
    )
    result = await Runner.run(parent, "go")
    assert "[subagent t1: done]" in _tool_result(result.entries, "w1")
    assert "continues with your message" in _tool_result(result.entries, "m")
    second = _tool_result(result.entries, "w2")
    assert "[subagent t1: done]" in second and "2.1 million" in second
    # The follow-up went on from the child's own conversation.
    seen = [str(e.content) for e in child_provider.calls[1] if e.content]
    assert seen[:3] == ["Capital of France?", "Paris.", "Population?"]


async def test_a_follow_up_counts_toward_the_cap() -> None:
    gate = asyncio.Event()
    busy = Agent(
        name="slow", model=GatedProvider(ScriptedProvider([text("late")]), gate)
    )
    quick = _child([text("done"), text("again")])
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"agent": "researcher", "prompt": "a"}, "a"),
                    ("wait_subagents", {"ids": ["t1"]}, "w"),
                ),
                call("spawn_subagent", {"agent": "slow", "prompt": "b"}, call_id="b"),
                call("send_to_subagent", {"id": "t1", "message": "more"}, call_id="m"),
                call("cancel_subagent", {"id": "t2"}, call_id="c"),
                call("release", {}, call_id="r"),
                *_INSISTS,
            ]
        ),
        tools=[_release_tool(gate)],
        plugins=[Subagents([quick, busy], max_concurrent=1)],
    )
    result = await Runner.run(parent, "go")
    assert "At capacity" in _tool_result(result.entries, "m")


async def test_an_earlier_runs_child_is_not_kept_in_process() -> None:
    """Without a run_child that keeps children, a finished child's
    conversation went with the run that spawned it: the model is told so."""

    async def deliver(report: SubagentReport) -> None:
        pass

    plugin = Subagents(_child([text("done")]), deliver=deliver)
    session = InMemorySession()
    await _spawn_and_leave(plugin, session)
    await asyncio.sleep(0.05)  # the child finishes

    later = _later_run(
        plugin, call("send_to_subagent", {"id": "t1", "message": "x"}, call_id="m")
    )
    result = await Runner.run(later, "again", session=session, session_id="s1")
    assert "no conversation of its is kept" in _tool_result(result.entries, "m")


async def test_a_run_child_is_asked_to_continue_an_earlier_runs_task() -> None:
    from lovia.messages import Usage
    from lovia.plugins.subagents import ChildSpec
    from lovia.runtime.result import RunResult

    specs: list[ChildSpec] = []
    reports: list[SubagentReport] = []

    async def run_child(spec: ChildSpec) -> RunResult:
        specs.append(spec)
        return RunResult(
            output=f"answer to {spec.prompt}",
            entries=[],
            usage=Usage(),
            turns=1,
        )

    async def deliver(report: SubagentReport) -> None:
        reports.append(report)

    plugin = Subagents(_child([]), run_child=run_child, deliver=deliver)
    session = InMemorySession()
    await _spawn_and_leave(plugin, session)
    await asyncio.sleep(0.05)
    assert len(reports) == 1

    later = _later_run(
        plugin,
        call("send_to_subagent", {"id": "t1", "message": "and then?"}, call_id="m"),
    )
    result = await Runner.run(later, "again", session=session, session_id="s1")
    assert "continues with your message" in _tool_result(result.entries, "m")
    await asyncio.sleep(0.05)
    first, follow = specs
    assert (first.continues, follow.continues) == (False, True)
    assert follow.spawn_id == first.spawn_id and follow.id == "t1"
    assert follow.prompt == "and then?"
    assert reports[1].id == "t1" and "answer to and then?" in reports[1].text
    assert reports[1].prompt == "p"  # still the task it was spawned with


async def test_an_earlier_runs_task_does_not_hold_a_bounded_run_back() -> None:
    """Asking after a task the run cannot go on with adds nothing to its
    table: the run is not sent back as if a child were still running."""
    session = InMemorySession()
    first = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "p"}, "s"),
                    ("wait_subagents", {}, "w"),
                ),
                text("ok"),
            ]
        ),
        plugins=[Subagents(_child([text("done")]))],
    )
    await Runner.run(first, "go", session=session, session_id="s1")
    later = Agent(
        name="parent",
        model=ScriptedProvider(  # exactly two answers: no send-back
            [call("send_to_subagent", {"id": "t1", "message": "x"}), text("final")]
        ),
        plugins=[Subagents(_child([]))],
    )
    result = await Runner.run(later, "again", session=session, session_id="s1")
    assert result.output == "final"


async def test_wait_and_cancel_know_an_earlier_runs_task() -> None:
    """A later run's table is fresh, but the transcript says t1 was started:
    waiting on it or stopping it says it is gone, not that it never was."""
    session = InMemorySession()
    first = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "p"}, "s"),
                    ("wait_subagents", {}, "w"),
                ),
                text("ok"),
            ]
        ),
        plugins=[Subagents(_child([text("done")]))],
    )
    await Runner.run(first, "go", session=session, session_id="s1")
    later = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("wait_subagents", {}, "w_all"),
                    ("wait_subagents", {"ids": ["t1"]}, "w_t1"),
                    ("wait_subagents", {"ids": ["t9"]}, "w_t9"),
                    ("cancel_subagent", {"id": "t1"}, "c_t1"),
                    ("cancel_subagent", {"id": "t9"}, "c_t9"),
                ),
                batch(
                    ("spawn_subagent", {"prompt": "q"}, "s2"),
                    ("wait_subagents", {"ids": ["t1", "t2"]}, "w_both"),
                ),
                text("final"),
            ]
        ),
        plugins=[Subagents(_child([text("second")]))],
    )
    result = await Runner.run(later, "again", session=session, session_id="s1")
    gone = (
        "t1 is no longer running here (finished, stopped or lost); its report, "
        "if any, is above."
    )
    assert _tool_result(result.entries, "w_all") == gone
    assert _tool_result(result.entries, "w_t1") == gone
    assert _tool_result(result.entries, "w_t9") == (
        "Unknown subagent id(s) t9 (known: t1)."
    )
    assert "nothing to stop" in _tool_result(result.entries, "c_t1")
    assert "No subagent 't9' (known: t1)" in _tool_result(result.entries, "c_t9")
    both = _tool_result(result.entries, "w_both")
    assert both.startswith(gone) and "[subagent t2: done]" in both


async def test_a_gone_task_that_can_go_on_says_so() -> None:
    from lovia.messages import Usage
    from lovia.plugins.subagents import ChildSpec
    from lovia.runtime.result import RunResult

    async def run_child(spec: ChildSpec) -> RunResult:
        return RunResult(output="r", entries=[], usage=Usage(), turns=1)

    async def deliver(report: SubagentReport) -> None:
        pass

    session = InMemorySession()
    await _spawn_and_leave(
        Subagents(_child([]), run_child=run_child, deliver=deliver), session
    )
    later = _later_run(
        Subagents(_child([]), run_child=run_child, deliver=deliver),
        call("wait_subagents", {"ids": ["t1"]}, call_id="w"),
    )
    result = await Runner.run(later, "again", session=session, session_id="s1")
    assert _tool_result(result.entries, "w").endswith(
        "send_to_subagent continues it if its work was kept."
    )


async def test_a_child_that_never_completed_has_nothing_to_go_on_from() -> None:
    """The runner keeps only a completed leg: after a failed first one, a
    follow-up would reach the child without even its task."""
    child = Agent(name="researcher", model=ScriptedProvider([]))  # fails at once
    parent = Agent(
        name="parent",
        model=ScriptedProvider(
            [
                batch(
                    ("spawn_subagent", {"prompt": "p"}, "s"),
                    ("wait_subagents", {}, "w"),
                ),
                call("send_to_subagent", {"id": "t1", "message": "retry"}, call_id="m"),
                text("final"),
            ]
        ),
        plugins=[Subagents(child)],
    )
    result = await Runner.run(parent, "go")
    assert "[subagent t1: failed]" in _tool_result(result.entries, "w")
    assert "no conversation of its is kept" in _tool_result(result.entries, "m")


async def test_another_agents_clone_is_not_continued() -> None:
    """Self-clone mode, one plugin shared by two agents: a task the other
    agent's clone ran is not handed to this agent's clone."""
    from lovia.messages import Usage
    from lovia.plugins.subagents import ChildSpec
    from lovia.runtime.result import RunResult

    specs: list[ChildSpec] = []

    async def run_child(spec: ChildSpec) -> RunResult:
        specs.append(spec)
        return RunResult(output="ok", entries=[], usage=Usage(), turns=1)

    async def deliver(report: SubagentReport) -> None:
        pass

    plugin = Subagents(run_child=run_child, deliver=deliver)
    session = InMemorySession()
    await _spawn_and_leave(plugin, session)  # "parent" spawned parent-sub
    await asyncio.sleep(0.05)
    other = Agent(
        name="other",
        model=ScriptedProvider(
            [call("send_to_subagent", {"id": "t1", "message": "x"}), text("ok")]
        ),
        plugins=[plugin],
    )
    result = await Runner.run(other, "again", session=session, session_id="s1")
    out = next(e.output for e in result.entries if isinstance(e, ToolResultEntry))
    assert "cannot run again" in out
    assert len(specs) == 1
