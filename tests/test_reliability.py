"""Tests for reliability primitives: budgets, retries, cancellation."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, AsyncIterator

import pytest

from lovia import (
    Agent,
    BudgetExceeded,
    CancelToken,
    ProviderError,
    RetryPolicy,
    RunBudget,
    RunCancelled,
    Runner,
    UserError,
    events,
    tool,
)
from lovia.transcript import (
    FinishDelta,
    ModelDelta,
    TextDelta,
    ToolCallDelta,
    UsageDelta,
)
from lovia.messages import AssistantTurn, Usage
from lovia.reliability import RunBudget as _RunBudget  # noqa: F401  (re-export sanity)
from lovia.reliability import finish

from .scripted_provider import ScriptedProvider, call, text


def _heavy_response(tokens: int) -> AssistantTurn:
    return AssistantTurn(
        content="x" * tokens,
        usage=Usage(input_tokens=tokens, output_tokens=tokens),
    )


# ---------- RunBudget ----------


@pytest.mark.asyncio
async def test_budget_blocks_when_output_tokens_exceed_cap() -> None:
    provider = ScriptedProvider([_heavy_response(50)])
    agent = Agent(name="a", model=provider)
    with pytest.raises(BudgetExceeded):
        await Runner.run(agent, "hi", budget=RunBudget(max_output_tokens=10))


@pytest.mark.asyncio
async def test_budget_blocks_after_tool_call_cap() -> None:
    provider = ScriptedProvider(
        [call("noop", {}), call("noop", {}), call("noop", {}), text("done")]
    )

    @tool
    async def noop() -> str:
        return "ok"

    agent = Agent(name="a", model=provider, tools=[noop])
    with pytest.raises(BudgetExceeded):
        await Runner.run(agent, "go", budget=RunBudget(max_tool_calls=2))


@pytest.mark.asyncio
async def test_budget_below_cap_does_not_raise() -> None:
    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="a", model=provider)
    result = await Runner.run(agent, "ping", budget=RunBudget(max_output_tokens=10_000))
    assert result.output == "hi"


@pytest.mark.asyncio
async def test_budget_check_is_noop_at_zero_usage() -> None:
    # Defensive: an empty Usage should never trip an unset budget.
    RunBudget().check(Usage())
    RunBudget(max_output_tokens=10).check(Usage())


# ---------- CancelToken ----------


@pytest.mark.asyncio
async def test_cancel_token_aborts_before_next_turn() -> None:
    token = CancelToken()

    @tool
    async def trip() -> str:
        token.cancel("user requested")
        return "ok"

    provider = ScriptedProvider([call("trip", {}), text("never reached")])
    agent = Agent(name="a", model=provider, tools=[trip])

    with pytest.raises(RunCancelled):
        await Runner.run(agent, "go", cancel_token=token)


async def test_finish_lets_the_work_end_before_a_cancellation() -> None:
    gate = asyncio.Event()
    ended = False

    async def work() -> str:
        nonlocal ended
        await gate.wait()
        ended = True
        raise ValueError("retrieved, not logged")

    caller = asyncio.create_task(finish(work()))
    await asyncio.sleep(0)
    caller.cancel()
    await asyncio.sleep(0)
    caller.cancel()  # cancelled again while it waits
    await asyncio.sleep(0.01)
    assert not caller.done()  # still waiting for the work
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert ended
    assert await finish(asyncio.sleep(0, "ok")) == "ok"


def test_cancel_token_double_cancel_is_idempotent() -> None:
    token = CancelToken()
    token.cancel("first")
    token.cancel("second")  # must not raise
    with pytest.raises(RunCancelled):
        token.check()


def test_cancel_token_uncancelled_check_is_silent() -> None:
    CancelToken().check()  # no-op


@pytest.mark.asyncio
async def test_tool_raising_run_cancelled_propagates() -> None:
    # RunCancelled is a run-control signal, not a tool failure: a tool that
    # raises it must terminate the run, not have it swallowed into a tool-error
    # result the model continues past. (The token is never tripped here, so
    # nothing else would re-raise it — this isolates the tool-phase behaviour.)
    @tool
    async def trip() -> str:
        raise RunCancelled("stop now")

    provider = ScriptedProvider([call("trip", {}), text("never reached")])
    agent = Agent(name="a", model=provider, tools=[trip])
    with pytest.raises(RunCancelled):
        await Runner.run(agent, "go")


# ---------- RetryPolicy ----------


class _FailingProvider:
    """Raises ``ProviderError`` for the first ``n`` attempts, then succeeds."""

    name = "failing"

    def __init__(
        self,
        fail_times: int,
        answer: AssistantTurn,
        *,
        retryable: bool | None = None,
    ) -> None:
        self.fail_times = fail_times
        self.answer = answer
        self.retryable = retryable
        self.attempts = 0

    async def stream(self, *a: Any, **kw: Any) -> AsyncIterator[ModelDelta]:
        self.attempts += 1
        if self.attempts <= self.fail_times:
            raise ProviderError(f"boom #{self.attempts}", retryable=self.retryable)
        # Successful path: emit the canned answer as a minimal delta sequence.
        if self.answer.content:
            yield TextDelta(text=self.answer.content)
        yield UsageDelta(usage=self.answer.usage)
        yield FinishDelta(reason=self.answer.finish_reason)


@pytest.mark.asyncio
async def test_retry_recovers_from_transient_error() -> None:
    provider = _FailingProvider(fail_times=2, answer=text("ok"))
    agent = Agent(name="a", model=provider)
    retry = RetryPolicy(
        max_attempts=5, backoff_base=0.0, sleep=lambda _d: asyncio.sleep(0)
    )

    result = await Runner.run(agent, "hi", retry=retry)
    assert result.output == "ok"
    assert provider.attempts == 3


class _AskingProvider(_FailingProvider):
    """Fails once with a wait the provider asked for, then succeeds."""

    def __init__(self, retry_after: float) -> None:
        super().__init__(fail_times=1, answer=text("ok"))
        self.retry_after = retry_after

    async def stream(self, *a: Any, **kw: Any) -> AsyncIterator[ModelDelta]:
        if self.attempts == 0:
            self.attempts += 1
            raise ProviderError("slow down", retry_after=self.retry_after)
        async for delta in super().stream(*a, **kw):
            yield delta


@pytest.mark.parametrize(
    ("asked", "slept"),
    [
        (20.0, 20.0),  # longer than the backoff: the provider's wait stands
        (0.5, 1.0),  # shorter: the backoff stands
        (600.0, 1.0),  # more than a run will sleep for: the backoff stands
    ],
)
@pytest.mark.asyncio
async def test_retry_waits_as_long_as_the_provider_asked(
    asked: float, slept: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("lovia.reliability.random.random", lambda: 0.5)  # no jitter
    waits: list[float] = []

    async def sleep(delay: float) -> None:
        waits.append(delay)

    provider = _AskingProvider(asked)
    agent = Agent(name="a", model=provider)
    result = await Runner.run(agent, "hi", retry=RetryPolicy(sleep=sleep))

    assert result.output == "ok"
    assert waits == [slept]


@pytest.mark.asyncio
async def test_retry_gives_up_after_max_attempts() -> None:
    provider = _FailingProvider(fail_times=99, answer=text("never"))
    agent = Agent(name="a", model=provider)
    retry = RetryPolicy(
        max_attempts=2, backoff_base=0.0, sleep=lambda _d: asyncio.sleep(0)
    )
    with pytest.raises(ProviderError):
        await Runner.run(agent, "hi", retry=retry)
    assert provider.attempts == 2


@pytest.mark.asyncio
async def test_retries_log_quietly_and_a_failure_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    retry = RetryPolicy(
        max_attempts=3, backoff_base=0.0, sleep=lambda _d: asyncio.sleep(0)
    )

    def loud() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]

    with caplog.at_level(logging.INFO, logger="lovia"):
        # Recovered: the retries are expected, so INFO.
        recovers = Agent(name="a", model=_FailingProvider(2, text("ok")))
        await Runner.run(recovers, "hi", retry=retry)
        retries = [r for r in caplog.records if "run.retry" in r.getMessage()]
        assert [r.levelno for r in retries] == [logging.INFO, logging.INFO]
        assert loud() == []
        caplog.clear()
        # Given up: said once, by the run's end.
        fails = Agent(name="a", model=_FailingProvider(99, text("never")))
        with pytest.raises(ProviderError):
            await Runner.run(fails, "hi", retry=retry)
    (line,) = loud()
    assert "run.interrupted" in line and "boom #3" in line


@pytest.mark.asyncio
async def test_retry_does_not_retry_explicit_non_retryable_error() -> None:
    provider = _FailingProvider(fail_times=99, answer=text("never"), retryable=False)
    agent = Agent(name="a", model=provider)
    retry = RetryPolicy(
        max_attempts=5, backoff_base=0.0, sleep=lambda _d: asyncio.sleep(0)
    )

    with pytest.raises(ProviderError):
        await Runner.run(agent, "hi", retry=retry)
    assert provider.attempts == 1


# ---------- restart-on-partial (mid-stream) recovery ----------


class _PartialThenSucceedProvider:
    """Streams a TextDelta, fails once, then re-streams a clean answer."""

    name = "partial-then-ok"
    model = "fake-model"

    def __init__(self, *, retryable: bool | None = None) -> None:
        self.retryable = retryable
        self.attempts = 0

    async def stream(self, *a: Any, **kw: Any) -> AsyncIterator[ModelDelta]:
        self.attempts += 1
        if self.attempts == 1:
            yield TextDelta(text="partial-")
            raise ProviderError("mid-stream boom", retryable=self.retryable)
        yield TextDelta(text="final answer")
        yield UsageDelta(usage=Usage())
        yield FinishDelta(reason="stop")


class _PartialToolThenSucceedProvider:
    """Streams a tool-call fragment (not user-visible), fails, then succeeds."""

    name = "partial-tool-then-ok"
    model = "fake-model"

    def __init__(self) -> None:
        self.attempts = 0

    async def stream(self, *a: Any, **kw: Any) -> AsyncIterator[ModelDelta]:
        self.attempts += 1
        if self.attempts == 1:
            yield ToolCallDelta(index=0, call_id="c1", name="ping", arguments="{}")
            raise ProviderError("mid-stream boom")
        yield TextDelta(text="done")
        yield UsageDelta(usage=Usage())
        yield FinishDelta(reason="stop")


@pytest.mark.asyncio
async def test_restart_on_partial_discards_and_replaces() -> None:
    provider = _PartialThenSucceedProvider()
    agent = Agent(name="a", model=provider)
    retry = RetryPolicy(
        max_attempts=5, backoff_base=0.0, sleep=lambda _d: asyncio.sleep(0)
    )

    seen: list[events.Event] = []
    handle = Runner.stream(agent, "hi", retry=retry)
    async for ev in handle:
        if isinstance(
            ev, (events.TextDelta, events.OutputDiscarded, events.ModelCallCompleted)
        ):
            seen.append(ev)
    result = await handle.result()

    assert provider.attempts == 2
    # partial text is invalidated, then the turn re-streams from scratch.
    assert [type(ev).__name__ for ev in seen] == [
        "TextDelta",
        "OutputDiscarded",
        "TextDelta",
        "ModelCallCompleted",
    ]
    assert seen[0].delta == "partial-"
    assert seen[2].delta == "final answer"
    # No duplication: the abandoned "partial-" is gone from the final output.
    assert result.output == "final answer"


@pytest.mark.asyncio
async def test_restart_on_partial_disabled_propagates() -> None:
    provider = _PartialThenSucceedProvider()
    agent = Agent(name="a", model=provider)
    retry = RetryPolicy(
        max_attempts=5,
        backoff_base=0.0,
        restart_on_partial=False,
        sleep=lambda _d: asyncio.sleep(0),
    )

    with pytest.raises(ProviderError):
        await Runner.run(agent, "hi", retry=retry)
    # Conservative behavior: a mid-stream error is not re-streamed.
    assert provider.attempts == 1


@pytest.mark.asyncio
async def test_tool_only_partial_resets_without_discard_event() -> None:
    provider = _PartialToolThenSucceedProvider()
    agent = Agent(name="a", model=provider)
    retry = RetryPolicy(
        max_attempts=5, backoff_base=0.0, sleep=lambda _d: asyncio.sleep(0)
    )

    discarded = 0
    handle = Runner.stream(agent, "hi", retry=retry)
    async for ev in handle:
        if isinstance(ev, events.OutputDiscarded):
            discarded += 1
    result = await handle.result()

    assert provider.attempts == 2
    # The discarded attempt showed nothing to the user, so reset is silent.
    assert discarded == 0
    assert result.output == "done"


class _AlwaysPartialProvider:
    """Streams a TextDelta then fails on every attempt (retryable)."""

    name = "always-partial"
    model = "fake-model"

    def __init__(self) -> None:
        self.attempts = 0

    async def stream(self, *a: Any, **kw: Any) -> AsyncIterator[ModelDelta]:
        self.attempts += 1
        yield TextDelta(text="partial-")
        raise ProviderError("mid-stream boom", retryable=True)


@pytest.mark.asyncio
async def test_restart_on_partial_gives_up_after_max_attempts() -> None:
    provider = _AlwaysPartialProvider()
    agent = Agent(name="a", model=provider)
    retry = RetryPolicy(
        max_attempts=3, backoff_base=0.0, sleep=lambda _d: asyncio.sleep(0)
    )

    discarded = 0
    failed: events.RunFailed | None = None
    handle = Runner.stream(agent, "hi", retry=retry)
    async for ev in handle:
        if isinstance(ev, events.OutputDiscarded):
            discarded += 1
        elif isinstance(ev, events.RunFailed):
            failed = ev

    # Iteration ends with a terminal RunFailed; result() raises the error.
    assert failed is not None and isinstance(failed.error, ProviderError)
    with pytest.raises(ProviderError):
        await handle.result()

    assert provider.attempts == 3
    # One reset before each of the two retries — none after the final failure.
    assert discarded == 2


def test_model_list_is_rejected_with_failover_hint() -> None:
    agent = Agent(name="a", model=[ScriptedProvider([text("x")])])  # type: ignore[arg-type]
    with pytest.raises(UserError, match="one model, not a list") as info:
        agent.resolve_provider()
    assert "routing gateway" in str(info.value)


def test_budget_max_seconds_trips_after_elapsed() -> None:
    budget = RunBudget(max_seconds=0.0)
    budget.check(Usage())  # first check starts the clock, never trips
    time.sleep(0.01)
    with pytest.raises(BudgetExceeded, match="elapsed"):
        budget.check(Usage())


def test_budget_max_input_tokens_trips() -> None:
    budget = RunBudget(max_input_tokens=10)
    with pytest.raises(BudgetExceeded, match="input tokens"):
        budget.check(Usage(input_tokens=11))


def test_one_default_turn_limit_everywhere() -> None:
    import inspect

    from lovia import Subagents
    from lovia.agent_tool import agent_as_tool
    from lovia.reliability import DEFAULT_MAX_TURNS

    def default(fn: Any) -> Any:
        return inspect.signature(fn).parameters["max_turns"].default

    assert DEFAULT_MAX_TURNS == 200
    for fn in (Runner.run, Runner.stream, Agent.as_tool, agent_as_tool):
        assert default(fn) == DEFAULT_MAX_TURNS, fn
    # A child with no limit of its own inherits (Runner's, in-process).
    assert Subagents().max_turns is None
