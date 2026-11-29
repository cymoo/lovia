"""Tests for input / output guardrails."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from lovia import (
    Agent,
    CancelToken,
    CheckpointOptions,
    Continue,
    GuardrailTripped,
    InMemoryCheckpointer,
    Mailbox,
    RunBudget,
    RunCancelled,
    Runner,
    events,
    tool,
)
from lovia.messages import Message, user
from lovia.stores import InMemorySession

from .scripted_provider import ScriptedProvider, call, text


def _banned(message: Message, ctx: Any) -> str | None:
    return "banned word" if "banned" in message.text else None


# ---------------------------------------------------------------- opening ----


@pytest.mark.asyncio
async def test_input_guardrail_blocks_run_before_provider_call() -> None:
    provider = ScriptedProvider([text("never runs")])
    agent = Agent(name="a", model=provider, input_guardrails=[_banned])
    with pytest.raises(GuardrailTripped, match="banned word"):
        await Runner.run(agent, "this is banned input")
    assert provider.calls == []


@pytest.mark.asyncio
async def test_input_guardrail_returning_none_lets_run_proceed() -> None:
    async def allow(message: Message, ctx: Any) -> str | None:
        return None

    provider = ScriptedProvider([text("ok")])
    agent = Agent(name="a", model=provider, input_guardrails=[allow])
    result = await Runner.run(agent, "hi")
    assert result.output == "ok"


@pytest.mark.asyncio
async def test_guardrail_returning_empty_string_means_ok() -> None:
    # Contract: only a *non-empty* string (or True) is a violation, so a
    # falsy "" must let the run proceed rather than trip with a blank reason.
    async def noisy_ok(message: Message, ctx: Any) -> str:
        return ""

    provider = ScriptedProvider([text("fine")])
    agent = Agent(name="a", model=provider, input_guardrails=[noisy_ok])
    result = await Runner.run(agent, "hi")
    assert result.output == "fine"


@pytest.mark.asyncio
async def test_sync_guardrail_returning_bool_is_supported() -> None:
    def block_all(message: Message, ctx: Any) -> bool:
        return True

    provider = ScriptedProvider([text("never")])
    agent = Agent(name="a", model=provider, input_guardrails=[block_all])
    with pytest.raises(GuardrailTripped):
        await Runner.run(agent, "anything")


@pytest.mark.asyncio
async def test_multiple_guardrails_run_in_declaration_order() -> None:
    order: list[str] = []

    async def first(message: Message, ctx: Any) -> str | None:
        order.append("first")
        return None

    async def second(message: Message, ctx: Any) -> str | None:
        order.append("second")
        return "stop here"

    async def third(message: Message, ctx: Any) -> str | None:  # pragma: no cover
        order.append("third")
        return None

    provider = ScriptedProvider([text("never")])
    agent = Agent(name="a", model=provider, input_guardrails=[first, second, third])
    with pytest.raises(GuardrailTripped, match="stop here"):
        await Runner.run(agent, "hi")
    assert order == ["first", "second"]


@pytest.mark.asyncio
async def test_input_guardrail_is_asked_about_each_new_user_message_only() -> None:
    asked: list[tuple[str, str | None, list[str]]] = []

    def record(message: Message, ctx: Any) -> None:
        accepted = [m.text for m in ctx.messages if m.role == "user"]
        asked.append((message.text, message.origin, accepted))

    session = InMemorySession()
    agent = Agent(
        name="a",
        instructions="be brief",
        model=ScriptedProvider([text("one"), text("two")]),
        input_guardrails=[record],
    )
    await Runner.run(agent, "first", session=session, session_id="s")
    await Runner.run(
        agent,
        [user("a parent's task", origin="agent"), user("second")],
        session=session,
        session_id="s",
    )
    # Never the system prompt, and never history: only what is new, each
    # with what was accepted before it.
    assert asked == [
        ("first", "user", []),
        ("a parent's task", "agent", ["first"]),
        ("second", "user", ["first", "a parent's task"]),
    ]


@pytest.mark.asyncio
async def test_a_guardrail_that_breaks_rejects_without_quoting_its_error() -> None:
    def broken(message: Message, ctx: Any) -> None:
        raise ValueError(f"cannot parse {message.text!r}")

    def wrong_type(message: Message, ctx: Any) -> Any:
        return ["not", "a", "verdict"]

    for guard in (broken, wrong_type):
        provider = ScriptedProvider([text("never")])
        agent = Agent(name="a", model=provider, input_guardrails=[guard])
        with pytest.raises(GuardrailTripped) as caught:
            await Runner.run(agent, "my card is 4111")
        assert "4111" not in str(caught.value)  # the input is not echoed back
        assert provider.calls == []


@pytest.mark.asyncio
async def test_a_guardrail_may_raise_its_own_rejection() -> None:
    def strict(message: Message, ctx: Any) -> None:
        raise GuardrailTripped("No email addresses.")

    agent = Agent(
        name="a", model=ScriptedProvider([text("never")]), input_guardrails=[strict]
    )
    with pytest.raises(GuardrailTripped, match="No email addresses."):
        await Runner.run(agent, "a@b.c")


@pytest.mark.asyncio
async def test_a_refused_opening_input_leaves_no_snapshot() -> None:
    # A snapshot would be resumed with no check: the refused input would
    # reach the model on the second try.
    cp = InMemoryCheckpointer()
    provider = ScriptedProvider([text("never"), text("never")])
    agent = Agent(name="a", model=provider, input_guardrails=[_banned])
    for _ in range(2):  # the same run id again is a new run, checked again
        with pytest.raises(GuardrailTripped):
            await Runner.run(
                agent, "banned input", checkpoint=CheckpointOptions(cp, "r1")
            )
        assert await cp.load("r1") is None
    assert provider.calls == []


@pytest.mark.asyncio
async def test_a_stop_during_the_opening_check_leaves_no_snapshot() -> None:
    cp = InMemoryCheckpointer()
    token = CancelToken()

    async def slow(message: Message, ctx: Any) -> None:
        token.cancel("user stopped")
        await asyncio.sleep(0)

    provider = ScriptedProvider([text("never")])
    agent = Agent(name="a", model=provider, input_guardrails=[slow])
    with pytest.raises(RunCancelled):
        await Runner.run(
            agent, "hi", cancel_token=token, checkpoint=CheckpointOptions(cp, "r1")
        )
    assert await cp.load("r1") is None
    assert provider.calls == []


# ---------------------------------------------------------------- mailbox ----


async def _collect(handle: Any) -> tuple[list[events.Event], Any]:
    seen: list[events.Event] = []
    async for ev in handle:
        seen.append(ev)
    result = next(ev.result for ev in seen if isinstance(ev, events.RunCompleted))
    return seen, result


def _pusher(mailbox: Mailbox, *contents: str, tokens: list[str] | None = None) -> Any:
    @tool
    async def trip() -> str:
        """Queue follow-ups, then return."""
        for content in contents:
            token = mailbox.push(content)
            if tokens is not None:
                tokens.append(token)
        return "ok"

    return trip


@pytest.mark.asyncio
async def test_a_refused_steer_is_dropped_and_the_run_goes_on() -> None:
    mailbox = Mailbox()
    tokens: list[str] = []
    cp = InMemoryCheckpointer()
    provider = ScriptedProvider([call("trip", {}, call_id="c1"), text("done")])
    agent = Agent(
        name="a",
        model=provider,
        tools=[_pusher(mailbox, "banned steer", "fine steer", tokens=tokens)],
        input_guardrails=[_banned],
    )
    seen, result = await _collect(
        Runner.stream(
            agent, "go", mailbox=mailbox, checkpoint=CheckpointOptions(cp, "r1")
        )
    )

    assert result.output == "done"
    # The refused one is nowhere the model, a resume or a session would read
    # it; the one queued behind it went through.
    assert [m.text for m in result.messages if m.role == "user"] == ["go", "fine steer"]
    assert "banned steer" not in str(provider.calls)
    snapshot = await cp.load("r1")
    assert snapshot is not None and "banned steer" not in str(snapshot.entries)
    # Its sender is told which message, and why — not what it said.
    (rejected,) = [ev for ev in seen if isinstance(ev, events.InputRejected)]
    assert (rejected.token, rejected.origin) == (tokens[0], "user")
    assert rejected.reason == "banned word"
    (accepted,) = [ev for ev in seen if isinstance(ev, events.UserMessageInjected)]
    assert accepted.token == tokens[1]


@pytest.mark.asyncio
async def test_a_stop_during_a_steer_check_keeps_the_queue_and_the_turn() -> None:
    mailbox = Mailbox()
    token = CancelToken()

    async def stop_on_first(message: Message, ctx: Any) -> None:
        if message.text == "one":
            token.cancel("user stopped")
        await asyncio.sleep(0)

    provider = ScriptedProvider([call("trip", {}, call_id="c1"), text("never")])
    agent = Agent(
        name="a",
        model=provider,
        tools=[_pusher(mailbox, "one", "two")],
        input_guardrails=[stop_on_first],
    )
    cp = InMemoryCheckpointer()
    with pytest.raises(RunCancelled):
        await Runner.run(
            agent,
            "go",
            mailbox=mailbox,
            cancel_token=token,
            checkpoint=CheckpointOptions(cp, "r1"),
        )
    # Neither the one being checked nor the one behind it was taken, and the
    # turn that never began is not counted.
    assert [item.content for item in mailbox.pending()] == ["one", "two"]
    snapshot = await cp.load("r1")
    assert snapshot is not None and snapshot.turns == 1


@pytest.mark.asyncio
async def test_a_steer_withdrawn_or_pushed_during_a_check() -> None:
    mailbox = Mailbox()
    tokens: list[str] = []

    asked: list[str] = []

    async def meddle(message: Message, ctx: Any) -> None:
        asked.append(message.text)
        if message.text == "one":
            mailbox.remove(tokens[1])  # "two" is withdrawn before its turn
            mailbox.push("late")  # and this arrives after the turn began
        await asyncio.sleep(0)

    provider = ScriptedProvider(
        [call("trip", {}, call_id="c1"), text("mid"), text("end")]
    )
    agent = Agent(
        name="a",
        model=provider,
        tools=[_pusher(mailbox, "one", "two", tokens=tokens)],
        input_guardrails=[meddle],
    )
    result = await Runner.run(agent, "go", mailbox=mailbox)
    assert [m.text for m in result.messages if m.role == "user"] == ["go", "one"]
    # A withdrawn message is not shown to a guardrail either.
    assert asked == ["go", "one"]
    # What came in meanwhile waits for a next turn; this run had none.
    assert [item.content for item in mailbox.pending()] == ["late"]


@pytest.mark.asyncio
async def test_a_run_started_on_refused_steers_alone_calls_no_model() -> None:
    # A serving layer's next leg: no input of its own, only what is queued.
    mailbox = Mailbox()
    mailbox.push("banned leftover")
    cp = InMemoryCheckpointer()
    provider = ScriptedProvider([text("never")])
    agent = Agent(name="a", model=provider, input_guardrails=[_banned])
    with pytest.raises(GuardrailTripped, match="banned word"):
        await Runner.run(
            agent, [], mailbox=mailbox, checkpoint=CheckpointOptions(cp, "r1")
        )
    assert provider.calls == []
    assert await cp.load("r1") is None


@pytest.mark.asyncio
async def test_a_steer_arriving_while_the_only_leftover_is_refused_is_taken() -> None:
    mailbox = Mailbox()
    mailbox.push("banned leftover")

    async def slow_banned(message: Message, ctx: Any) -> str | None:
        if "banned" in message.text:
            mailbox.push("just in time")  # queued, and told so, during the check
            await asyncio.sleep(0)
            return "banned word"
        return None

    provider = ScriptedProvider([text("ok")])
    agent = Agent(name="a", model=provider, input_guardrails=[slow_banned])
    result = await Runner.run(agent, [], mailbox=mailbox)
    assert [m.text for m in result.messages if m.role == "user"] == ["just in time"]


@pytest.mark.asyncio
async def test_a_stop_after_one_leftover_passed_keeps_it_in_the_snapshot() -> None:
    mailbox = Mailbox()
    mailbox.push("one")
    mailbox.push("two")
    token = CancelToken()

    def stop_on_second(message: Message, ctx: Any) -> None:
        if message.text == "two":
            token.cancel("user stopped")  # a sync guardrail: no await to stop at

    cp = InMemoryCheckpointer()
    agent = Agent(
        name="a",
        model=ScriptedProvider([text("never")]),
        input_guardrails=[stop_on_second],
    )
    with pytest.raises(RunCancelled):
        await Runner.run(
            agent,
            [],
            mailbox=mailbox,
            cancel_token=token,
            checkpoint=CheckpointOptions(cp, "r1"),
        )
    # "one" left the mailbox for the transcript, so the snapshot must hold it;
    # "two" was never settled, and stays queued.
    snapshot = await cp.load("r1")
    assert snapshot is not None and "one" in str(snapshot.entries)
    assert [item.content for item in mailbox.pending()] == ["two"]


@pytest.mark.asyncio
async def test_a_stop_wins_over_a_rejection_raised_after_it() -> None:
    mailbox = Mailbox()
    token = CancelToken()

    def stop_then_reject(message: Message, ctx: Any) -> None:
        if message.text == "steer":
            token.cancel("user stopped")
            raise GuardrailTripped("too late to matter")

    provider = ScriptedProvider([call("trip", {}, call_id="c1"), text("never")])
    agent = Agent(
        name="a",
        model=provider,
        tools=[_pusher(mailbox, "steer")],
        input_guardrails=[stop_then_reject],
    )
    with pytest.raises(RunCancelled):
        await Runner.run(agent, "go", mailbox=mailbox, cancel_token=token)
    assert [item.content for item in mailbox.pending()] == ["steer"]


@pytest.mark.asyncio
async def test_a_raised_rejection_keeps_its_hint() -> None:
    def strict(message: Message, ctx: Any) -> None:
        raise GuardrailTripped("No attachments.", hint="Paste the text instead.")

    agent = Agent(
        name="a", model=ScriptedProvider([text("never")]), input_guardrails=[strict]
    )
    with pytest.raises(GuardrailTripped, match="Paste the text instead."):
        await Runner.run(agent, "see attached")


@pytest.mark.asyncio
async def test_a_run_started_on_steers_goes_on_with_the_accepted_ones() -> None:
    mailbox = Mailbox()
    mailbox.push("banned leftover")
    mailbox.push("fine leftover")
    provider = ScriptedProvider([text("ok")])
    agent = Agent(name="a", model=provider, input_guardrails=[_banned])
    result = await Runner.run(agent, [], mailbox=mailbox)
    assert result.output == "ok"
    assert [m.text for m in result.messages if m.role == "user"] == ["fine leftover"]


def test_a_mailbox_token_may_be_the_senders_own() -> None:
    mailbox = Mailbox()
    assert mailbox.push("a", token="mine") == "mine"
    made = mailbox.push("b")
    assert made != "mine" and isinstance(made, str)
    assert [item.token for item in mailbox.pending()] == ["mine", made]
    assert mailbox.remove("mine") and not mailbox.remove("mine")
    assert bool(mailbox)  # pending() takes nothing


# ----------------------------------------------------------------- output ----


@pytest.mark.asyncio
async def test_output_guardrail_runs_after_completion() -> None:
    async def require_citation(output: Any, ctx: Any) -> str | None:
        if isinstance(output, str) and "[src]" not in output:
            return "missing citation"
        return None

    provider = ScriptedProvider([text("answer without source")])
    agent = Agent(name="a", model=provider, output_guardrails=[require_citation])
    with pytest.raises(GuardrailTripped, match="missing citation"):
        await Runner.run(agent, "hi")


@pytest.mark.asyncio
async def test_output_guardrail_passing_yields_normal_result() -> None:
    async def require_citation(output: Any, ctx: Any) -> str | None:
        return None if "[src]" in (output or "") else "missing citation"

    provider = ScriptedProvider([text("answer [src]")])
    agent = Agent(name="a", model=provider, output_guardrails=[require_citation])
    result = await Runner.run(agent, "hi")
    assert result.output == "answer [src]"


# ------------------------------------------------------ output: continue ----


def _needs_source(output: Any, ctx: Any) -> Continue | None:
    return None if "[src]" in str(output) else Continue("Add a [src] tag.")


@pytest.mark.asyncio
async def test_continue_sends_the_run_back_with_feedback() -> None:
    provider = ScriptedProvider([text("an answer"), text("an answer [src]")])
    agent = Agent(name="a", model=provider, output_guardrails=[_needs_source])
    seen, result = await _collect(Runner.stream(agent, "hi"))

    assert result.output == "an answer [src]"
    assert result.turns == 2
    # The feedback is a real entry of the run, marked as the runner's own…
    (feedback,) = [m for m in result.messages if m.origin == "runtime"]
    assert feedback.text == "Add a [src] tag."
    assert provider.calls[1][-1].text == "Add a [src] tag."
    # …and announced before its turn ends, by no sender's token.
    kinds = [type(ev).__name__ for ev in seen]
    sent_back = kinds.index("UserMessageInjected")
    assert kinds.index("TurnEnded") > sent_back
    assert (seen[sent_back].origin, seen[sent_back].token) == ("runtime", None)  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_rejection_outranks_a_continue_and_requests_are_folded() -> None:
    def also(output: Any, ctx: Any) -> Continue | None:
        return None if "thanks" in str(output) else Continue("Say thanks.")

    def never(output: Any, ctx: Any) -> str | None:
        return "not allowed" if "forbidden" in str(output) else None

    provider = ScriptedProvider([text("plain"), text("forbidden")])
    agent = Agent(
        name="a", model=provider, output_guardrails=[_needs_source, also, never]
    )
    with pytest.raises(GuardrailTripped, match="not allowed"):
        await Runner.run(agent, "hi")
    # Both requests reached the model as one message, in one extra round.
    assert provider.calls[1][-1].text == "Add a [src] tag.\n\nSay thanks."


@pytest.mark.asyncio
async def test_continue_rounds_are_limited() -> None:
    provider = ScriptedProvider([text("no"), text("no"), text("no"), text("never")])
    agent = Agent(
        name="a",
        model=provider,
        output_guardrails=[_needs_source],
        output_continue_limit=2,
    )
    with pytest.raises(GuardrailTripped, match="still not acceptable after 2"):
        await Runner.run(agent, "hi")
    assert len(provider.calls) == 3  # the answer, and the two rounds allowed

    none_allowed = agent.clone(
        model=ScriptedProvider([text("no")]), output_continue_limit=0
    )
    with pytest.raises(GuardrailTripped, match="Add a \\[src\\] tag."):
        await Runner.run(none_allowed, "hi")


@pytest.mark.asyncio
async def test_an_output_guardrail_that_breaks_rejects() -> None:
    def broken(output: Any, ctx: Any) -> None:
        raise ValueError("boom")

    def wrong_type(output: Any, ctx: Any) -> Any:
        return ["not", "a", "verdict"]

    for guard in (broken, wrong_type):
        agent = Agent(
            name="a", model=ScriptedProvider([text("x")]), output_guardrails=[guard]
        )
        with pytest.raises(GuardrailTripped, match="the output guardrail failed"):
            await Runner.run(agent, "hi")
    with pytest.raises(ValueError):
        Continue("  ")  # nothing to tell the model


@pytest.mark.asyncio
async def test_an_output_guardrail_checks_the_parsed_output() -> None:
    @dataclass
    class Answer:
        n: int

    def positive(output: Any, ctx: Any) -> Continue | None:
        assert isinstance(output, Answer)
        return None if output.n > 0 else Continue("n must be positive.")

    provider = ScriptedProvider([text('{"n": 0}'), text('{"n": 4}')])
    agent = Agent(
        name="a", model=provider, output_type=Answer, output_guardrails=[positive]
    )
    assert (await Runner.run(agent, "hi")).output == Answer(n=4)


@pytest.mark.asyncio
async def test_an_output_repair_prompt_is_announced_too() -> None:
    @dataclass
    class Answer:
        n: int

    provider = ScriptedProvider([text("not json"), text('{"n": 1}')])
    agent = Agent(name="a", model=provider, output_type=Answer)
    seen, _ = await _collect(Runner.stream(agent, "hi"))
    (repair,) = [ev for ev in seen if isinstance(ev, events.UserMessageInjected)]
    assert repair.origin == "runtime" and repair.token is None


# -------------------------------------------------------- output: resume ----


@pytest.mark.asyncio
async def test_a_resume_settles_the_saved_answer_before_asking_again() -> None:
    # The answer is saved with its model turn, before it is judged. Stopped
    # there, the run must judge that answer on resume, not ask for another.
    cp = InMemoryCheckpointer()
    token = CancelToken()
    asked = 0

    async def slow(output: Any, ctx: Any) -> None:
        nonlocal asked
        asked += 1
        if asked == 1:
            token.cancel("user stopped")
            await asyncio.sleep(0)

    cut_short = text("the answer")
    cut_short.finish_reason = "length"
    provider = ScriptedProvider([cut_short])
    agent = Agent(name="a", model=provider, output_guardrails=[slow])
    with pytest.raises(RunCancelled):
        await Runner.run(
            agent, "hi", cancel_token=token, checkpoint=CheckpointOptions(cp, "r1")
        )
    snapshot = await cp.load("r1")
    assert snapshot is not None
    assert snapshot.output_step == {"candidate": 1, "finish": "length"}

    seen, result = await _collect(
        Runner.stream(agent, [], checkpoint=CheckpointOptions(cp, "r1"))
    )
    assert result.output == "the answer"
    assert len(provider.calls) == 1 and asked == 2  # judged again, not re-asked
    # It is still said how that answer ended, and its turn is closed at last.
    assert result.finish_reason == "length"
    assert [type(ev).__name__ for ev in seen].count("TurnEnded") == 1


@pytest.mark.asyncio
async def test_a_resume_keeps_the_rounds_already_used() -> None:
    cp = InMemoryCheckpointer()
    token = CancelToken()

    def stop_on_second(output: Any, ctx: Any) -> Continue:
        if "second" in str(output):
            token.cancel("user stopped")
        return Continue("Again.")

    provider = ScriptedProvider([text("first"), text("second"), text("third")])
    agent = Agent(
        name="a",
        model=provider,
        output_guardrails=[stop_on_second],
        output_continue_limit=1,
    )
    with pytest.raises(RunCancelled):
        await Runner.run(
            agent, "hi", cancel_token=token, checkpoint=CheckpointOptions(cp, "r1")
        )
    snapshot = await cp.load("r1")
    assert snapshot is not None and snapshot.output_step["continues"] == 1
    # No fresh allowance: the one round was spent before the stop.
    with pytest.raises(GuardrailTripped, match="still not acceptable after 1"):
        await Runner.run(agent, [], checkpoint=CheckpointOptions(cp, "r1"))
    assert len(provider.calls) == 2


@pytest.mark.asyncio
async def test_an_assistant_message_in_the_input_is_no_saved_answer() -> None:
    # A caller may open a run with an assistant message of its own. Stopped
    # before the first model call, a resume must not take it for the answer.
    cp = InMemoryCheckpointer()
    token = CancelToken()

    class StopsBeforeAnswering(ScriptedProvider):
        async def stream(self, entries: Any, **kwargs: Any) -> Any:
            if not token.is_cancelled:
                token.cancel("user stopped")
                token.check()
            async for delta in super().stream(entries, **kwargs):
                yield delta

    provider = StopsBeforeAnswering([text("the real answer")])
    agent = Agent(name="a", model=provider, output_guardrails=[lambda o, c: None])
    opening = [user("hi"), Message(role="assistant", content="a draft of mine")]
    with pytest.raises(RunCancelled):
        await Runner.run(
            agent, opening, cancel_token=token, checkpoint=CheckpointOptions(cp, "r1")
        )
    snapshot = await cp.load("r1")
    assert snapshot is not None and "candidate" not in snapshot.output_step
    token2 = CancelToken()
    result = await Runner.run(
        agent, [], cancel_token=token2, checkpoint=CheckpointOptions(cp, "r1")
    )
    assert result.output == "the real answer"


@pytest.mark.asyncio
async def test_a_resume_judges_the_saved_answer_as_of_its_own_turn() -> None:
    cp = InMemoryCheckpointer()
    token = CancelToken()
    turns: list[int] = []

    def record(output: Any, ctx: Any) -> None:
        turns.append(ctx.turn)
        if len(turns) == 1:
            token.cancel("user stopped")

    agent = Agent(
        name="a",
        model=ScriptedProvider([text("the answer")]),
        output_guardrails=[record],
    )
    with pytest.raises(RunCancelled):
        await Runner.run(
            agent, "hi", cancel_token=token, checkpoint=CheckpointOptions(cp, "r1")
        )
    await Runner.run(agent, [], checkpoint=CheckpointOptions(cp, "r1"))
    assert turns == [1, 1]
    # And a stop already in force when the resume begins is honored first.
    stopped = CancelToken()
    stopped.cancel("still stopped")
    with pytest.raises(RunCancelled):
        await Runner.run(
            agent,
            [],
            cancel_token=stopped,
            checkpoint=CheckpointOptions(cp, "r1", if_run_exists="restart"),
        )


@pytest.mark.asyncio
async def test_an_answer_accepted_but_not_yet_completed_is_not_asked_for_again() -> (
    None
):
    class FailsToComplete(InMemoryCheckpointer):
        """Loses the write that marks the run completed, once: a crash there."""

        failed = False

        async def append(self, run_id: Any, entries: Any, head: Any) -> None:
            if head.status == "completed" and not self.failed:
                self.failed = True
                raise OSError("disk full")
            await super().append(run_id, entries, head)

    cp = FailsToComplete()
    provider = ScriptedProvider([text("the answer")])
    agent = Agent(name="a", model=provider, output_guardrails=[lambda o, c: None])
    with pytest.raises(OSError):
        await Runner.run(agent, "hi", checkpoint=CheckpointOptions(cp, "r1"))
    result = await Runner.run(agent, [], checkpoint=CheckpointOptions(cp, "r1"))
    assert result.output == "the answer" and len(provider.calls) == 1


@pytest.mark.asyncio
async def test_a_round_spent_on_resume_is_saved_before_the_next_request() -> None:
    cp = InMemoryCheckpointer()
    token = CancelToken()
    asked = 0

    def once_stopped_then_back(output: Any, ctx: Any) -> Continue | None:
        nonlocal asked
        asked += 1
        if asked == 1:
            token.cancel("user stopped")
        return Continue("Again.") if asked == 2 else None

    class FailsSecondCall(ScriptedProvider):
        async def stream(self, entries: Any, **kwargs: Any) -> Any:
            if len(self.calls) == 1:
                raise ConnectionError("the request died")
            async for delta in super().stream(entries, **kwargs):
                yield delta

    agent = Agent(
        name="a",
        model=FailsSecondCall([text("first")]),
        output_guardrails=[once_stopped_then_back],
        retry=None,
    )
    with pytest.raises(RunCancelled):
        await Runner.run(
            agent, "hi", cancel_token=token, checkpoint=CheckpointOptions(cp, "r1")
        )
    with pytest.raises(ConnectionError):
        await Runner.run(agent, [], checkpoint=CheckpointOptions(cp, "r1"))
    snapshot = await cp.load("r1")
    assert snapshot is not None and snapshot.output_step == {"continues": 1}


# ------------------------------------------------- output: only if it can ----


def _prefers(output: Any, ctx: Any) -> Continue | None:
    return None if "[src]" in str(output) else Continue("Add a [src].", required=False)


@pytest.mark.asyncio
async def test_an_optional_continue_never_ends_the_run() -> None:
    # It is acted on while the run can go on…
    provider = ScriptedProvider([text("plain"), text("with [src]")])
    agent = Agent(name="a", model=provider, output_guardrails=[_prefers])
    assert (await Runner.run(agent, "hi")).output == "with [src]"
    # …and dropped where a required one would reject: no round allowed,
    no_rounds = agent.clone(
        model=ScriptedProvider([text("plain")]), output_continue_limit=0
    )
    assert (await Runner.run(no_rounds, "hi")).output == "plain"
    # or no turn left,
    last_turn = agent.clone(model=ScriptedProvider([text("plain")]))
    assert (await Runner.run(last_turn, "hi", max_turns=1)).output == "plain"

    # or no budget for one (run out while the check was at work): the answer
    # it has beats a round it cannot take.
    def spends_then_prefers(output: Any, ctx: Any) -> Continue | None:
        ctx.budget.max_total_tokens = 1
        return _prefers(output, ctx)

    spent = Agent(
        name="a",
        model=ScriptedProvider([text("plain")]),
        output_guardrails=[spends_then_prefers],
    )
    result = await Runner.run(spent, "hi", budget=RunBudget(max_total_tokens=100))
    assert result.output == "plain"


@pytest.mark.asyncio
async def test_a_required_continue_is_not_dropped_with_an_optional_one() -> None:
    provider = ScriptedProvider([text("plain")])
    agent = Agent(
        name="a",
        model=provider,
        output_guardrails=[_prefers, _needs_source],
        output_continue_limit=0,
    )
    with pytest.raises(GuardrailTripped) as caught:
        await Runner.run(agent, "hi")
    # Only what was required is what ended it.
    assert "Add a [src] tag." in str(caught.value)
    assert "Add a [src]." not in str(caught.value)


@pytest.mark.asyncio
async def test_a_rejected_answer_still_ends_its_turn() -> None:
    agent = Agent(
        name="a",
        model=ScriptedProvider([text("x")]),
        output_guardrails=[lambda o, c: "no"],
    )
    seen = [ev async for ev in Runner.stream(agent, "hi")]
    kinds = [type(ev).__name__ for ev in seen]
    # The model's turn is closed before the stream says the run failed.
    assert kinds.index("TurnEnded") < kinds.index("RunFailed")
