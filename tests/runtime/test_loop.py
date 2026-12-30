"""Entry-point / bootstrap behaviours of ``lovia.runtime.loop.RunLoop``.

The bulk of the loop is exercised by ``tests/runtime/test_runtime.py`` and the
end-to-end runner tests; this file pins the input-handling edges those don't:
session-id validation and seeding the transcript from a ``list[Message]``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import pytest

from lovia import Agent, CheckpointOptions, RetryPolicy, Runner, events, tool
from lovia.checkpointer import RunSnapshot
from lovia.exceptions import MaxTurnsExceeded, UserError
from lovia.messages import AssistantTurn, Message, Usage
from lovia.runtime.loop import _CUT_PROMPT
from lovia.session import CUT_META_KEY
from lovia.stores import InMemoryCheckpointer, InMemorySession
from lovia.transcript import (
    AssistantTextEntry,
    EntryCompletedDelta,
    InputEntry,
    ReasoningEntry,
    UsageDelta,
)

from ..scripted_provider import ScriptedProvider, call, text


def _record(judged: list[object]) -> Any:
    def guardrail(output: object, ctx: Any) -> None:
        judged.append(output)

    return guardrail


def _options(cp: InMemoryCheckpointer) -> CheckpointOptions:
    return CheckpointOptions(cp, "r1")


async def test_session_without_session_id_is_rejected() -> None:
    agent = Agent(name="a", model=ScriptedProvider([text("hi")]))
    with pytest.raises(UserError, match="session_id is required"):
        await Runner.run(agent, "go", session=InMemorySession())


async def test_list_of_messages_seeds_the_transcript() -> None:
    provider = ScriptedProvider([text("answer")])
    agent = Agent(name="a", model=provider)
    result = await Runner.run(
        agent,
        [
            Message(role="system", content="be terse"),
            Message(role="user", content="hello there"),
        ],
    )
    assert result.output == "answer"
    # The seeded user message reached the model.
    assert any(
        m.role == "user" and m.content == "hello there" for m in provider.calls[0]
    )


async def test_model_call_is_bracketed_by_start_and_done(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Symmetric with tool.start/tool.done: every model call logs a start and a
    # done (with token cost and duration) at INFO.
    agent = Agent(name="a", model=ScriptedProvider([text("hi")]))
    with caplog.at_level(logging.INFO, logger="lovia.runtime.loop"):
        await Runner.run(agent, "go")
    msgs = [r.message for r in caplog.records]
    assert any(m.startswith("model.start:") for m in msgs)
    done = [m for m in msgs if m.startswith("model.done:")]
    assert done and "tokens=" in done[0] and "dur=" in done[0]


async def test_max_turns_is_logged_once_at_the_boundary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The run.interrupted boundary log is the single record for max-turns; the
    # old per-check run.max_turns line was redundant and removed.
    @tool
    async def noop() -> str:
        return "ok"

    agent = Agent(name="a", model=ScriptedProvider([call("noop", {})]), tools=[noop])
    with caplog.at_level(logging.WARNING, logger="lovia.runtime.loop"):
        with pytest.raises(MaxTurnsExceeded):
            await Runner.run(agent, "go", max_turns=1)
    msgs = [r.message for r in caplog.records]
    assert not any(m.startswith("run.max_turns:") for m in msgs)
    assert sum(m.startswith("run.interrupted:") for m in msgs) == 1


async def test_empty_final_message_completes_with_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # No content and no tool calls still completes the run (output "") once the
    # retries are spent — but that is almost always a provider hiccup or
    # max_tokens truncation, so a run.empty_output warning must be left behind.
    from lovia.messages import AssistantTurn, Usage

    empty = AssistantTurn(content=None, usage=Usage(input_tokens=1, output_tokens=0))
    provider = ScriptedProvider([empty] * 3)
    agent = Agent(
        name="a", model=provider, retry=RetryPolicy(max_attempts=3, backoff_base=0)
    )
    with caplog.at_level(logging.WARNING, logger="lovia.runtime.loop"):
        result = await Runner.run(agent, "go")
    assert result.output == ""
    assert len(provider.calls) == 3
    assert sum(r.message.startswith("run.empty_output:") for r in caplog.records) == 1


@pytest.mark.parametrize("restart_on_partial", [True, False])
async def test_an_empty_reply_is_asked_for_again(restart_on_partial: bool) -> None:
    # Mid-task, after a tool: the hiccup must not end the run as if it were done.
    from lovia.messages import AssistantTurn, Usage

    @tool
    def look() -> str:
        """Look."""
        return "seen"

    empty = AssistantTurn(
        content=None, usage=Usage(input_tokens=9), finish_reason="stop"
    )
    provider = ScriptedProvider([call("look", {}), empty, text("done")])
    retry = RetryPolicy(backoff_base=0, restart_on_partial=restart_on_partial)
    agent = Agent(name="a", model=provider, tools=[look], retry=retry)
    handle = Runner.stream(agent, "go")
    seen = [ev async for ev in handle]
    result = await handle.result()

    assert result.output == "done"
    assert provider.entries[1] == provider.entries[2]  # the same request again
    retries = [ev for ev in seen if isinstance(ev, events.ModelCallRetrying)]
    assert [(ev.turn, ev.attempt) for ev in retries] == [(2, 1)]
    assert "empty reply" in str(retries[0].error)
    # Nothing had been shown, and nothing of it is kept.
    assert not any(isinstance(ev, events.OutputDiscarded) for ev in seen)
    assert result.turns == 2


async def test_finish_reason_surfaces_on_the_result() -> None:
    from lovia.messages import AssistantTurn, Usage

    turn = AssistantTurn(
        content="cut off mid-",
        usage=Usage(input_tokens=1, output_tokens=1),
        finish_reason="length",
    )
    agent = Agent(name="a", model=ScriptedProvider([turn]))
    result = await Runner.run(agent, "go")
    assert result.output == "cut off mid-"
    assert result.finish_reason == "length"


# ---------------------------------------------------------------------------
# A reply cut at the output limit before any text or tool call
# ---------------------------------------------------------------------------


def _cut() -> AssistantTurn:
    turn = text("", reasoning="still thinking")
    turn.finish_reason = "length"
    return turn


async def test_a_reply_cut_while_reasoning_is_sent_back() -> None:
    judged: list[object] = []
    provider = ScriptedProvider([_cut(), text("done")])
    agent = Agent(name="a", model=provider, output_guardrails=[_record(judged)])
    seen = [ev async for ev in Runner.stream(agent, "go")]

    result = seen[-1].result  # type: ignore[union-attr]
    assert result.output == "done" and result.finish_reason is None
    assert judged == ["done"]  # the cut reply was no answer to judge
    # The model is told, by the runner, and the cut reasoning stays on record.
    kinds = [type(e).__name__ for e in result.entries]
    assert kinds == ["InputEntry", "ReasoningEntry", "InputEntry", "AssistantTextEntry"]
    sent = provider.entries[1][-1]
    assert isinstance(sent, InputEntry) and sent.origin == "runtime"
    assert "output token limit" in sent.content
    injected = [ev for ev in seen if isinstance(ev, events.InputInjected)]
    assert [(ev.origin, ev.turn) for ev in injected] == [("runtime", 1)]


async def test_a_reply_always_cut_ends_empty_after_a_bounded_number_of_calls(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = ScriptedProvider([_cut() for _ in range(6)])
    agent = Agent(name="a", model=provider)
    with caplog.at_level(logging.WARNING, logger="lovia.runtime.loop"):
        result = await Runner.run(agent, "go")
    assert result.output == "" and result.finish_reason == "length"
    assert len(provider.calls) == 3
    assert sum(r.message.startswith("run.empty_output:") for r in caplog.records) == 1


class _EmptyTextProvider(ScriptedProvider):
    """Completes each reply with a text entry that holds nothing."""

    async def stream(self, entries: Any, **kwargs: Any) -> Any:
        async for delta in super().stream(entries, **kwargs):
            if isinstance(delta, UsageDelta):
                yield EntryCompletedDelta(AssistantTextEntry(content=""))
            yield delta


async def test_an_empty_text_entry_does_not_hide_earlier_cuts() -> None:
    provider = _EmptyTextProvider([_cut() for _ in range(6)])
    result = await Runner.run(Agent(name="a", model=provider), "go")
    assert result.output == "" and len(provider.calls) == 3
    assert any(isinstance(e, AssistantTextEntry) for e in result.entries)


async def test_a_users_own_copy_of_the_prompt_is_not_counted() -> None:
    typed = Message(role="user", content=_CUT_PROMPT)
    provider = ScriptedProvider([_cut() for _ in range(6)])
    result = await Runner.run(Agent(name="a", model=provider), [typed])
    assert result.output == "" and len(provider.calls) == 3


async def test_cuts_are_counted_in_a_row_only() -> None:
    @tool
    async def noop() -> str:
        return "ok"

    script = [_cut(), _cut(), call("noop", {}), _cut(), _cut(), text("done")]
    provider = ScriptedProvider(script)
    result = await Runner.run(Agent(name="a", model=provider, tools=[noop]), "go")
    assert result.output == "done" and len(provider.calls) == 6


async def test_a_cut_reply_with_no_turn_left_ends_the_run_empty() -> None:
    provider = ScriptedProvider([_cut(), text("never asked")])
    result = await Runner.run(Agent(name="a", model=provider), "go", max_turns=1)
    assert result.output == "" and result.finish_reason == "length"
    assert len(provider.calls) == 1


class _LosesFirstAppend(InMemorySession):
    lost = False

    async def append(self, session_id, entries, *, run_id=None, meta=None):  # type: ignore[override]
        if not self.lost:
            self.lost = True
            raise ConnectionError("session store down")
        return await super().append(session_id, entries, run_id=run_id, meta=meta)


async def test_the_session_marks_a_run_that_ended_on_a_cut_reply() -> None:
    session = InMemorySession()
    partial = text("Half an")
    partial.finish_reason = "length"
    provider = ScriptedProvider([partial, _cut(), text("done")])
    agent = Agent(name="a", model=provider)
    await Runner.run(agent, "go", session=session, session_id="s")
    await Runner.run(agent, "again", session=session, session_id="s")  # recovers
    marks = [(s.meta or {}).get(CUT_META_KEY) for s in await session.segments("s")]
    assert marks == [True, None]


async def test_a_segment_written_from_a_completed_checkpoint_keeps_the_mark() -> None:
    session = _LosesFirstAppend()
    partial = text("Half an")
    partial.finish_reason = "length"
    agent = Agent(name="a", model=ScriptedProvider([partial]))
    opts: dict[str, Any] = {
        "checkpoint": _options(InMemoryCheckpointer()),
        "session": session,
        "session_id": "s",
    }
    with pytest.raises(ConnectionError):
        await Runner.run(agent, "go", **opts)
    await Runner.run(agent, "go", **opts)
    [seg] = await session.segments("s")
    assert (seg.meta or {})[CUT_META_KEY] is True


_SENT_BACK = InputEntry(role="user", content=_CUT_PROMPT, origin="runtime")
_THOUGHT = ReasoningEntry(content="still thinking", provider="scripted")


@pytest.mark.parametrize(
    ("earlier", "script", "output"),
    [([], [text("done")], "done"), ([_THOUGHT, _SENT_BACK] * 2, [], "")],
    ids=["sent back", "bound already reached"],
)
async def test_a_resume_settles_a_saved_cut_reply(
    earlier: list[Any], script: list[AssistantTurn], output: str
) -> None:
    # Saved with its turn and not yet settled, as 1.5.1 would also have left
    # it: the head holds no count, the entries say how many came before.
    entries = [InputEntry(role="user", content="go"), *earlier, _THOUGHT]
    snap = RunSnapshot(
        run_id="r1",
        agent_name="a",
        entries=entries,
        usage=Usage(input_tokens=1, output_tokens=1),
        turns=1 + len(earlier) // 2,
        output_step={"candidate": len(entries) - 1, "finish": "length"},
    )
    cp = InMemoryCheckpointer()
    await cp.append(snap.run_id, snap.entries, snap.head)
    provider = ScriptedProvider(script)
    agent = Agent(name="a", model=provider)

    seen = [ev async for ev in Runner.stream(agent, [], checkpoint=_options(cp))]

    assert seen[-1].result.output == output  # type: ignore[union-attr]
    assert len(provider.calls) == len(script)
    kinds = [type(ev).__name__ for ev in seen]
    assert kinds.count("InputInjected") == len(script)
    assert kinds.count("TurnEnded") == 1 + len(script)


async def test_a_cut_reply_under_structured_output_goes_to_repair() -> None:
    @dataclass
    class Out:
        n: int

    provider = ScriptedProvider([_cut(), text('{"n": 1}')])
    result = await Runner.run(Agent(name="a", model=provider, output_type=Out), "go")
    assert result.output == Out(n=1)
    assert provider.entries[1][-1].content != _CUT_PROMPT  # type: ignore[union-attr]


async def test_policy_mutating_request_entries_cannot_corrupt_the_transcript() -> None:
    # The context policy receives a defensive snapshot: a misbehaving policy
    # that mutates req.entries in place must not damage the live transcript
    # the Session and checkpoint persist.
    from lovia.context.policy import CompactionRequest, ContextResult

    class VandalPolicy:
        async def compact(self, req: CompactionRequest) -> ContextResult:
            req.entries.clear()  # contract violation, deliberately
            return ContextResult(entries=req.entries, changed=False)

    provider = ScriptedProvider([text("intact")])
    agent = Agent(name="a", model=provider)
    result = await Runner.run(agent, "hello", context_policy=VandalPolicy())

    assert result.output == "intact"
    # The model still saw the real transcript (changed=False -> live view)...
    assert any(m.role == "user" and m.content == "hello" for m in provider.calls[0])
    # ...and the run's own entries survived the vandalism.
    assert [type(e).__name__ for e in result.entries] == [
        "InputEntry",
        "AssistantTextEntry",
    ]


async def test_current_agent_tag_set_during_run_and_restored() -> None:
    """The loop tags its task context with the running agent's name for log
    attribution, and restores the previous tag when the run ends."""
    from lovia.log_config import CURRENT_AGENT

    seen: list[str | None] = []

    @tool
    def peek() -> str:
        """Record the tag as the model's tools observe it."""
        seen.append(CURRENT_AGENT.get())
        return "ok"

    provider = ScriptedProvider([call("peek", {}), text("done")])
    agent = Agent(name="tagged", model=provider, tools=[peek])
    assert CURRENT_AGENT.get() is None
    await Runner.run(agent, "go")
    assert seen == ["tagged"]
    assert CURRENT_AGENT.get() is None


async def test_nested_run_shadows_and_restores_agent_tag() -> None:
    """A side-run from within a run (memory curation, agent-as-tool) tags its
    own lines and hands the host's tag back when it finishes."""
    from lovia.log_config import CURRENT_AGENT

    tags: list[tuple[str, str | None]] = []

    @tool
    def inner_peek() -> str:
        """Record the nested run's tag."""
        tags.append(("inner", CURRENT_AGENT.get()))
        return "ok"

    @tool
    async def delegate() -> str:
        """Run a nested agent, then record the restored tag."""
        inner = Agent(
            name="inner",
            model=ScriptedProvider([call("inner_peek", {}), text("x")]),
            tools=[inner_peek],
        )
        await Runner.run(inner, "hi")
        tags.append(("after-nested", CURRENT_AGENT.get()))
        return "ok"

    agent = Agent(
        name="outer",
        model=ScriptedProvider([call("delegate", {}), text("done")]),
        tools=[delegate],
    )
    await Runner.run(agent, "go")
    assert tags == [("inner", "inner"), ("after-nested", "outer")]
