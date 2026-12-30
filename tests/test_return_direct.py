"""``@tool(return_direct=True)``: a tool's result is the run's answer.

The rule: exactly one call in the turn, to a ``return_direct`` tool, with a
successful result that is the run's last entry, the run neither cancelled nor
over budget — then the run ends with that output and no further model call.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from pydantic import BaseModel

from lovia import (
    Agent,
    Approval,
    BudgetExceeded,
    CheckpointOptions,
    Continue,
    GuardrailTripped,
    MaxTurnsExceeded,
    RunCancelled,
    RunBudget,
    RunContext,
    Runner,
    RunSuspended,
    Verdict,
    events,
    tool,
)
from lovia.checkpointer import RunSnapshot
from lovia.exceptions import UserError
from lovia.messages import Usage
from lovia.session import CUT_META_KEY, DIRECT_META_KEY
from lovia.stores import InMemoryCheckpointer, InMemorySession
from lovia.transcript import (
    AssistantTextEntry,
    InputEntry,
    ToolCallEntry,
    ToolResultEntry,
)

from .scripted_provider import ScriptedProvider, batch, call, text


@tool(return_direct=True)
def lookup(n: int) -> str:
    """Return a contract clause verbatim; shown to the user as is."""
    return f"Clause {n}: verbatim."


@tool
def plain(n: int) -> str:
    """Return a number."""
    return str(n)


CLAUSE = "Clause 7: verbatim."


def _agent(script: list[Any], **kwargs: Any) -> tuple[Agent[Any], ScriptedProvider]:
    provider = ScriptedProvider(script)
    kwargs.setdefault("tools", [lookup, plain])
    return Agent(name="a", model=provider, **kwargs), provider


async def _collect(agent: Agent[Any], *args: Any, **kwargs: Any) -> list[Any]:
    handle = Runner.stream(agent, *args, **kwargs)
    return [ev async for ev in handle]


def _kinds(evs: list[Any]) -> list[str]:
    return [type(ev).__name__ for ev in evs]


# ------------------------------------------------------------- the rule ----


async def test_the_result_is_the_answer_verbatim() -> None:
    session = InMemorySession()
    turn = replace(call("lookup", {"n": 7}), finish_reason="tool_calls")
    agent, provider = _agent([turn])
    evs = await _collect(agent, "clause 7?", session=session, session_id="s")

    result = evs[-1].result
    assert result.output == CLAUSE and result.direct is True
    assert result.finish_reason == "tool_calls"
    assert len(provider.calls) == 1
    assert [type(e) for e in result.entries] == [
        InputEntry,
        ToolCallEntry,
        ToolResultEntry,
    ]
    assert _kinds(evs)[-3:] == ["ToolCallCompleted", "TurnEnded", "RunCompleted"]
    [seg] = await session.segments("s")
    assert (seg.meta or {})[DIRECT_META_KEY] is True


async def test_a_plain_answer_is_not_direct() -> None:
    session = InMemorySession()
    agent, _ = _agent([call("plain", {"n": 1}), text("one")])
    result = await Runner.run(agent, "hi", session=session, session_id="s")
    assert result.output == "one" and result.direct is False
    [seg] = await session.segments("s")
    assert DIRECT_META_KEY not in (seg.meta or {})


async def test_an_empty_result_is_an_answer(caplog: pytest.LogCaptureFixture) -> None:
    @tool(return_direct=True)
    def nothing() -> str:
        """Return nothing."""
        return ""

    agent, provider = _agent([call("nothing", {})], tools=[nothing])
    result = await Runner.run(agent, "hi")
    assert result.output == "" and result.direct is True
    assert len(provider.calls) == 1
    assert "run.empty_output" not in caplog.text


@pytest.mark.parametrize("other", ["lookup", "plain"])
async def test_two_calls_in_the_turn_go_back_to_the_model(other: str) -> None:
    agent, provider = _agent(
        [batch(("lookup", {"n": 7}), (other, {"n": 8})), text("both")]
    )
    result = await Runner.run(agent, "hi")
    assert result.output == "both" and result.direct is False
    assert len(provider.calls) == 2


def _raising() -> Any:
    @tool(return_direct=True)
    def lookup(n: int) -> str:
        """Fail."""
        raise RuntimeError("store down")

    return {"tools": [lookup]}


@pytest.mark.parametrize(
    "args, kwargs",
    [
        ({"n": 7}, _raising()),
        ({"n": "seven"}, {}),  # invalid arguments
        (
            {"n": 7},
            {
                "tools": [replace(lookup, permission="ask")],
                "approval_handler": lambda req, ctx: "deny",
            },
        ),
        ({"n": 7}, {"tool_guardrails": [lambda c, a, ctx: Verdict("deny", "no")]}),
    ],
    ids=["raises", "invalid-args", "denied", "tool-guardrail"],
)
async def test_an_error_result_goes_back_to_the_model(
    args: dict[str, Any], kwargs: dict[str, Any]
) -> None:
    agent, provider = _agent([call("lookup", args), text("sorry")], **kwargs)
    result = await Runner.run(agent, "hi")
    assert result.output == "sorry" and result.direct is False
    assert len(provider.calls) == 2


async def test_text_beside_the_call_stays_in_the_transcript_only() -> None:
    turn = replace(call("lookup", {"n": 7}), content="Let me look.")
    agent, _ = _agent([turn])
    result = await Runner.run(agent, "hi")
    assert result.output == CLAUSE
    assert AssistantTextEntry(content="Let me look.") in result.entries


# ------------------------------------------------------ cancel and limits ----


async def test_a_stop_during_the_tool_is_not_success() -> None:
    @tool(return_direct=True, parallel=False)
    def lookup(ctx: RunContext[Any], n: int) -> str:
        """Stopped while it runs."""
        ctx.cancel_token.cancel("user stopped")
        return CLAUSE

    agent, _ = _agent([call("lookup", {"n": 7})], tools=[lookup])
    with pytest.raises(RunCancelled):
        await Runner.run(agent, "hi")


async def test_a_budget_spent_by_the_tool_turn_is_not_success() -> None:
    @tool(return_direct=True)
    def lookup(ctx: RunContext[Any], n: int) -> str:
        """Spends tokens of its own (a sub-run's, say)."""
        ctx.usage.add(Usage(input_tokens=100))
        return CLAUSE

    agent, _ = _agent([call("lookup", {"n": 7})], tools=[lookup])
    with pytest.raises(BudgetExceeded):
        await Runner.run(agent, "hi", budget=RunBudget(max_total_tokens=50))


async def test_the_last_allowed_turn_still_settles() -> None:
    agent, _ = _agent([call("lookup", {"n": 7})])
    result = await Runner.run(agent, "hi", max_turns=1)
    assert result.output == CLAUSE and result.direct is True


# ------------------------------------------------------ output guardrails ----


async def test_the_guardrail_judges_the_result_on_its_turn() -> None:
    seen: list[tuple[Any, int]] = []

    def judge(output: Any, ctx: Any) -> None:
        seen.append((output, ctx.turn))

    agent, _ = _agent(
        [call("plain", {"n": 1}), call("lookup", {"n": 7})], output_guardrails=[judge]
    )
    result = await Runner.run(agent, "hi")
    assert result.output == CLAUSE and seen == [(CLAUSE, 2)]


async def test_continue_sends_the_result_back_once() -> None:
    def summarize(output: Any, ctx: Any) -> Continue | None:
        return Continue("Summarize it.") if output == CLAUSE else None

    agent, provider = _agent(
        [call("lookup", {"n": 7}), text("A summary.")], output_guardrails=[summarize]
    )
    evs = await _collect(agent, "hi")
    result = evs[-1].result
    assert result.output == "A summary." and result.direct is False
    assert len(provider.calls) == 2
    kinds = _kinds(evs)
    injected = kinds.index("InputInjected")
    assert kinds[injected - 1] == "ToolCallCompleted"
    assert kinds[injected + 1] == "TurnEnded"


@pytest.mark.parametrize("required", [False, True])
async def test_continue_with_no_turn_left(required: bool) -> None:
    def summarize(output: Any, ctx: Any) -> Continue:
        return Continue("Summarize it.", required=required)

    agent, _ = _agent([call("lookup", {"n": 7})], output_guardrails=[summarize])
    if required:
        # As for a text answer: the run cannot take the round it must.
        with pytest.raises(MaxTurnsExceeded):
            await Runner.run(agent, "hi", max_turns=1)
    else:
        result = await Runner.run(agent, "hi", max_turns=1)
        assert result.output == CLAUSE and result.direct is True


async def test_a_rejection_still_ends_the_turn_first() -> None:
    agent, _ = _agent(
        [call("lookup", {"n": 7})], output_guardrails=[lambda o, c: "confidential"]
    )
    evs = await _collect(agent, "hi")
    assert _kinds(evs)[-3:] == ["ToolCallCompleted", "TurnEnded", "RunFailed"]
    assert isinstance(evs[-1].error, GuardrailTripped)


# ----------------------------------------------------------------- resume ----


async def _seed(cp: InMemoryCheckpointer, entries: list[Any], step: dict) -> None:
    snap = RunSnapshot(
        run_id="r1",
        agent_name="a",
        entries=entries,
        usage=Usage(input_tokens=1, output_tokens=1),
        turns=2,
        output_step=step,
    )
    await cp.append(snap.run_id, snap.entries, snap.head)


_ASKED = [InputEntry(role="user", content="hi")]
_CALLED = [*_ASKED, ToolCallEntry(call_id="c1", name="lookup", arguments='{"n": 7}')]
_ANSWERED = [*_CALLED, ToolResultEntry(call_id="c1", output=CLAUSE)]


@pytest.mark.parametrize("entries", [_ANSWERED, _CALLED], ids=["saved", "pending"])
async def test_a_resume_settles_the_interrupted_turn(entries: list[Any]) -> None:
    cp = InMemoryCheckpointer()
    await _seed(cp, entries, {"turn": 1})
    turns: list[int] = []
    agent, provider = _agent(
        [], output_guardrails=[lambda o, ctx: turns.append(ctx.turn)]
    )
    evs = await _collect(agent, [], checkpoint=CheckpointOptions(cp, "r1"))

    result = evs[-1].result
    assert result.output == CLAUSE and result.direct is True
    assert provider.calls == [] and turns == [2]
    assert _kinds(evs).count("TurnEnded") == 1
    assert _kinds(evs)[-2:] == ["TurnEnded", "RunCompleted"]


@pytest.mark.parametrize(
    "tools, step", [([replace(lookup, return_direct=False)], {"turn": 1}), (None, {})]
)
async def test_a_resume_that_no_longer_qualifies_asks_the_model(
    tools: Any, step: dict
) -> None:
    # The flag as configured now decides; with no turn_start, nothing is guessed.
    cp = InMemoryCheckpointer()
    await _seed(cp, _ANSWERED, step)
    agent, provider = _agent([text("model")], **({"tools": tools} if tools else {}))
    result = await Runner.run(agent, [], checkpoint=CheckpointOptions(cp, "r1"))
    assert result.output == "model" and result.direct is False
    assert len(provider.calls) == 1


async def test_an_answered_suspension_settles_on_resume() -> None:
    answers: dict[str, Approval] = {}

    def handler(request: events.ApprovalRequired, ctx: Any) -> Any:
        if (answer := answers.pop(request.call.id, None)) is not None:
            return answer
        request.suspend()

    cp = InMemoryCheckpointer()
    agent, provider = _agent(
        [call("lookup", {"n": 7}, call_id="c1")],
        tools=[replace(lookup, permission="ask")],
        approval_handler=handler,
    )
    with pytest.raises(RunSuspended):
        await Runner.run(agent, "hi", checkpoint=CheckpointOptions(cp, "r1"))
    answers["c1"] = Approval(True)
    result = await Runner.run(agent, [], checkpoint=CheckpointOptions(cp, "r1"))
    assert result.output == CLAUSE and result.direct is True
    assert len(provider.calls) == 1


async def test_a_completed_replay_keeps_direct_and_heals_the_session() -> None:
    class LosesFirstAppend(InMemorySession):
        lost = False

        async def append(self, session_id, entries, *, run_id=None, meta=None):  # type: ignore[override]
            if not self.lost:
                self.lost = True
                raise ConnectionError("session store down")
            return await super().append(session_id, entries, run_id=run_id, meta=meta)

    cp, session = InMemoryCheckpointer(), LosesFirstAppend()
    opts: dict[str, Any] = {
        "checkpoint": CheckpointOptions(cp, "r1"),
        "session": session,
        "session_id": "s",
    }
    agent, _ = _agent([call("lookup", {"n": 7})])
    with pytest.raises(ConnectionError):
        await Runner.run(agent, "hi", **opts)

    class Brief(BaseModel):
        text: str

    # A typed agent (the first run overrode it): the text is not coerced.
    replay, _ = _agent([], output_type=Brief)
    result = await Runner.run(replay, "hi", **opts)
    assert result.output == CLAUSE and result.direct is True
    [seg] = await session.segments("s")
    assert (seg.meta or {})[DIRECT_META_KEY] is True


async def test_a_call_from_a_cut_reply_still_answers_whole() -> None:
    session = InMemorySession()
    agent, _ = _agent([replace(call("lookup", {"n": 7}), finish_reason="length")])
    result = await Runner.run(agent, "hi", session=session, session_id="s")
    assert result.output == CLAUSE and result.finish_reason == "length"
    [seg] = await session.segments("s")
    assert (seg.meta or {})[DIRECT_META_KEY] is True
    assert CUT_META_KEY not in (seg.meta or {})


# ------------------------------------------------------ as_tool, contract ----


async def test_a_specialists_answer_is_the_parents() -> None:
    specialist = Agent(name="law", model=ScriptedProvider([text("Per clause 7.")]))
    agent, provider = _agent(
        [call("ask_law", {"input": "q"})],
        tools=[specialist.as_tool(return_direct=True)],
    )
    result = await Runner.run(agent, "hi")
    assert result.output == "Per clause 7." and result.direct is True
    assert len(provider.calls) == 1


async def test_structured_output_with_a_direct_tool_fails_at_start() -> None:
    class Brief(BaseModel):
        text: str

    agent, provider = _agent([], output_type=Brief)
    with pytest.raises(UserError, match="'lookup'.*Brief"):
        await Runner.run(agent, "hi")
    assert provider.calls == []
