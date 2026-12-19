"""A cancel cuts the model reply that is streaming, instead of reading it to
its end: the provider's stream is closed, the turn leaves nothing behind, and
the run ends in ``RunCancelled``.

The providers here park on an event that is never set, so a test that passes
proves the wait was cut; ``_within`` only catches a hang.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

import pytest

from lovia import Agent, Runner, events, tool
from lovia.checkpointer import CheckpointOptions
from lovia.exceptions import ProviderError, RunCancelled
from lovia.messages import Usage
from lovia.reliability import CancelToken, RetryPolicy
from lovia.stores.checkpointer import InMemoryCheckpointer
from lovia.testing import ScriptedProvider, call, text
from lovia.transcript import (
    FinishDelta,
    InputEntry,
    TextDelta,
    ToolCallDelta,
    UsageDelta,
)

# Telling a stop from the task owner's cancel needs Task.uncancel().
counts_cancels = pytest.mark.skipif(
    sys.version_info < (3, 11), reason="Task.cancelling() is Python 3.11+"
)


async def _within(awaitable: Any) -> Any:
    return await asyncio.wait_for(awaitable, 5)


class Parked:
    """Streams ``head``, sets ``reached``, then waits where a provider waits
    for its next bytes. ``on_cut`` is what it does when that wait is
    cancelled: ``"raise"`` (as httpx does), ``"delta"`` and ``"end"`` swallow
    it, ``"error"`` answers with a provider error."""

    name = "parked"
    model = None
    supports_json_schema = False

    def __init__(self, head: list[Any] | None = None, on_cut: str = "raise") -> None:
        self.head = [TextDelta(text="Hel")] if head is None else head
        self.on_cut = on_cut
        self.reached = asyncio.Event()
        self.attempts = 0
        self.ended: str | None = None  # how the stream's generator ended

    async def stream(self, entries: Any, **kwargs: Any) -> Any:
        self.attempts += 1
        try:
            for delta in self.head:
                yield delta
            self.reached.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.ended = "cancelled"
                if self.on_cut == "raise":
                    raise
                if self.on_cut == "error":
                    raise ProviderError("connection lost", retryable=True) from None
                if self.on_cut == "delta":
                    yield TextDelta(text="lo")
                    yield FinishDelta(reason="stop")
        except GeneratorExit:
            self.ended = self.ended or "closed"
            raise


async def _stop_when_reached(
    provider: Parked, token: CancelToken, agent: Agent[Any], **kw: Any
) -> list[events.Event]:
    """Run ``agent``, cancel once the provider is parked, and return the
    run's events."""
    handle = Runner.stream(agent, "hi", cancel_token=token, **kw)
    seen: list[events.Event] = []

    async def consume() -> None:
        async for ev in handle:
            seen.append(ev)

    task = asyncio.ensure_future(consume())
    await _within(provider.reached.wait())
    token.cancel("stop")
    await _within(task)
    with pytest.raises(RunCancelled):
        await handle.result()
    return seen


async def test_a_stop_cuts_the_final_answer_mid_stream() -> None:
    provider, token = Parked(), CancelToken()
    checkpoints = InMemoryCheckpointer()
    seen = await _stop_when_reached(
        provider,
        token,
        Agent(name="a", model=provider),
        checkpoint=CheckpointOptions(checkpointer=checkpoints, run_id="r1"),
    )
    assert provider.ended == "cancelled"
    assert isinstance(seen[-1], events.RunFailed)
    assert not any(isinstance(ev, events.ModelCallCompleted) for ev in seen)
    # The turn left nothing: the half-streamed answer is not in the record.
    snapshot = await checkpoints.load("r1")
    assert snapshot is not None and snapshot.status == "interrupted"
    assert [type(e) for e in snapshot.entries] == [InputEntry]
    assert snapshot.turns == 0
    assert token._callbacks == []


async def test_a_resume_asks_the_cut_call_again() -> None:
    provider, token = Parked(), CancelToken()
    checkpoints = InMemoryCheckpointer()
    options = CheckpointOptions(checkpointer=checkpoints, run_id="r1")
    await _stop_when_reached(
        provider, token, Agent(name="a", model=provider), checkpoint=options
    )
    again = ScriptedProvider([text("Hello")])
    result = await Runner.run(Agent(name="a", model=again), [], checkpoint=options)
    assert result.output == "Hello"
    assert [m.content for m in again.calls[0] if m.role == "user"] == ["hi"]


async def test_a_stop_cuts_the_wait_for_the_first_token() -> None:
    provider, token = Parked(head=[]), CancelToken()
    seen = await _stop_when_reached(provider, token, Agent(name="a", model=provider))
    assert provider.ended == "cancelled"
    assert not any(isinstance(ev, events.TextDelta) for ev in seen)


async def test_a_stop_mid_tool_call_leaves_no_half_built_call() -> None:
    ran: list[str] = []

    @tool
    async def touch(path: str) -> str:
        """Touch ``path``."""
        ran.append(path)
        return "ok"

    head = [
        TextDelta(text="On it."),
        ToolCallDelta(index=0, call_id="c1", name="touch", arguments='{"pa'),
    ]
    provider, token = Parked(head=head), CancelToken()
    checkpoints = InMemoryCheckpointer()
    seen = await _stop_when_reached(
        provider,
        token,
        Agent(name="a", model=provider, tools=[touch]),
        checkpoint=CheckpointOptions(checkpointer=checkpoints, run_id="r1"),
    )
    assert ran == []
    assert not any(isinstance(ev, events.ToolCallStarted) for ev in seen)
    snapshot = await checkpoints.load("r1")
    assert snapshot is not None
    assert [type(e) for e in snapshot.entries] == [InputEntry]


async def test_a_stop_while_the_consumer_holds_an_event_reads_no_further() -> None:
    """Nothing is cancelled then: the run stops before its next read."""
    reads = 0

    class Counting(ScriptedProvider):
        async def stream(self, entries: Any, **kw: Any) -> Any:
            nonlocal reads
            async for delta in super().stream(entries, **kw):
                reads += 1
                yield delta

    token = CancelToken()
    handle = Runner.stream(
        Agent(name="a", model=Counting([text("Hello")])), "hi", cancel_token=token
    )
    async for ev in handle:
        if isinstance(ev, events.TextDelta):
            token.cancel("stop")
            # The token's callback runs during these waits, which are the
            # consumer's own: it must leave them alone.
            await asyncio.sleep(0)
            await asyncio.sleep(0)
    with pytest.raises(RunCancelled):
        await handle.result()
    assert reads == 1


async def test_a_stop_after_the_reply_was_read_lets_the_run_complete() -> None:
    token = CancelToken()
    handle = Runner.stream(
        Agent(name="a", model=ScriptedProvider([text("Hello")])),
        "hi",
        cancel_token=token,
    )
    async for ev in handle:
        if isinstance(ev, events.ModelCallCompleted):
            token.cancel("stop")
    assert (await handle.result()).output == "Hello"


async def test_a_stop_from_another_thread_cuts_the_stream() -> None:
    provider, token = Parked(), CancelToken()
    handle = Runner.stream(Agent(name="a", model=provider), "hi", cancel_token=token)
    run = asyncio.ensure_future(handle.result())
    await _within(provider.reached.wait())
    await asyncio.to_thread(token.cancel, "stop")
    with pytest.raises(RunCancelled):
        await _within(run)
    assert provider.ended == "cancelled"
    token.cancel("again")  # after the run: nothing left to tell


async def test_an_error_answering_the_cut_is_not_retried(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="lovia.runtime.model_turn")
    provider, token = Parked(on_cut="error"), CancelToken()
    retry = RetryPolicy(
        max_attempts=3,
        backoff_base=0.0,
        retry_on=lambda exc: True,
        sleep=lambda _d: asyncio.sleep(0),
    )
    seen = await _stop_when_reached(
        provider, token, Agent(name="a", model=provider), retry=retry
    )
    assert provider.attempts == 1
    assert not any(isinstance(ev, events.ModelCallRetrying) for ev in seen)
    assert "run.retry" not in caplog.text


@pytest.mark.parametrize("on_cut", ["raise", "delta", "end", "error"])
async def test_the_tasks_cancel_request_is_taken_back(on_cut: str) -> None:
    """Whatever the provider makes of the cut, the caller's task is left as
    it was: a later ``asyncio.timeout()`` or TaskGroup still works."""
    provider, token = Parked(on_cut=on_cut), CancelToken()
    handle = Runner.stream(Agent(name="a", model=provider), "hi", cancel_token=token)
    asyncio.get_running_loop().call_soon(
        lambda: asyncio.ensure_future(_cancel_when_reached(provider, token))
    )
    with pytest.raises(RunCancelled):
        await _within(handle.result())  # this task reads the stream
    assert _cancelling_now() == 0
    await asyncio.sleep(0)  # no cancel is left to land here


@pytest.mark.parametrize("first", ["stop", "delta"])
async def test_a_delta_arriving_in_the_stops_loop_turn(first: str) -> None:
    """The stop wins either way, and the task is left as it was."""
    reached = asyncio.Event()
    arrives: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    class Racing(ScriptedProvider):
        async def stream(self, entries: Any, **kw: Any) -> Any:
            reached.set()
            await arrives
            async for delta in super().stream(entries, **kw):
                yield delta
            await asyncio.Event().wait()

    token = CancelToken()
    handle = Runner.stream(
        Agent(name="a", model=Racing([text("H")])), "hi", cancel_token=token
    )

    async def run() -> int:
        with pytest.raises(RunCancelled):
            await handle.result()
        return _cancelling_now()

    running = asyncio.ensure_future(run())
    await _within(reached.wait())
    if first == "stop":
        token.cancel("stop")
        arrives.set_result(None)
    else:
        arrives.set_result(None)
        token.cancel("stop")
    assert await _within(running) == 0


def _cancelling_now() -> int:
    task = asyncio.current_task()
    assert task is not None
    return task.cancelling() if sys.version_info >= (3, 11) else 0


async def _cancel_when_reached(provider: Parked, token: CancelToken) -> None:
    await provider.reached.wait()
    token.cancel("stop")


@counts_cancels
async def test_a_task_that_swallowed_a_cancel_before_is_still_cut_cleanly() -> None:
    """Its cancel count starts above zero; only our own request is undone."""
    provider, token = Parked(), CancelToken()

    async def run() -> int:
        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.sleep(0)  # swallowed, and never uncancelled
        handle = Runner.stream(
            Agent(name="a", model=provider), "hi", cancel_token=token
        )
        with pytest.raises(RunCancelled):
            await handle.result()
        return task.cancelling()

    running = asyncio.ensure_future(run())
    await _within(provider.reached.wait())
    token.cancel("stop")
    assert await _within(running) == 1


@counts_cancels
@pytest.mark.parametrize("first", ["stop", "owner"])
async def test_the_owners_cancel_in_the_same_turn_still_cancels_the_task(
    first: str,
) -> None:
    provider, token = Parked(), CancelToken()
    handle = Runner.stream(Agent(name="a", model=provider), "hi", cancel_token=token)
    running = asyncio.ensure_future(handle.result())
    await _within(provider.reached.wait())
    loop = asyncio.get_running_loop()
    # The token's callback reaches the loop through call_soon_threadsafe, so
    # queueing the owner's cancel after it, or cancelling now, picks the order.
    token.cancel("stop")
    if first == "stop":
        loop.call_soon_threadsafe(running.cancel)
    else:
        running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await _within(running)


class _NoClose:
    """An async iterator that is no generator: it has no ``aclose``."""

    def __init__(self, deltas: list[Any], park: asyncio.Event | None = None) -> None:
        self.deltas, self.park = list(deltas), park

    def __aiter__(self) -> _NoClose:
        return self

    async def __anext__(self) -> Any:
        if self.deltas:
            return self.deltas.pop(0)
        if self.park is not None:
            self.park.set()
            await asyncio.Event().wait()
        raise StopAsyncIteration


class _Plain:
    name = "plain"
    model = None
    supports_json_schema = False

    def __init__(self, make: Any) -> None:
        self.make = make

    def stream(self, entries: Any, **kwargs: Any) -> Any:
        return self.make()


async def test_a_stream_without_aclose_is_read_and_cut() -> None:
    done = [
        TextDelta(text="Hello"),
        UsageDelta(usage=Usage(input_tokens=1, output_tokens=1)),
        FinishDelta(reason="stop"),
    ]
    whole = Agent(name="a", model=_Plain(lambda: _NoClose(done)))
    assert (await Runner.run(whole, "hi", cancel_token=CancelToken())).output == "Hello"

    parked, token = asyncio.Event(), CancelToken()
    cut = Agent(name="a", model=_Plain(lambda: _NoClose([done[0]], parked)))
    handle = Runner.stream(cut, "hi", cancel_token=token)
    running = asyncio.ensure_future(handle.result())
    await _within(parked.wait())
    token.cancel("stop")
    with pytest.raises(RunCancelled):
        await _within(running)


class _BadClose(_NoClose):
    def __init__(self, *a: Any, fail: BaseException | None = None, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.fail = fail

    async def __anext__(self) -> Any:
        if self.fail is not None and not self.deltas:
            raise self.fail
        return await super().__anext__()

    async def aclose(self) -> None:
        raise RuntimeError("close failed")


async def test_a_failing_close_hides_neither_the_stop_nor_the_providers_error() -> None:
    parked, token = asyncio.Event(), CancelToken()
    stopped = Agent(name="a", model=_Plain(lambda: _BadClose([], parked)))
    handle = Runner.stream(stopped, "hi", cancel_token=token)
    running = asyncio.ensure_future(handle.result())
    await _within(parked.wait())
    token.cancel("stop")
    with pytest.raises(RunCancelled):
        await _within(running)

    boom = ProviderError("upstream said no", retryable=False)
    failed = Agent(name="a", model=_Plain(lambda: _BadClose([], fail=boom)))
    with pytest.raises(ProviderError, match="upstream said no"):
        await Runner.run(failed, "hi", cancel_token=CancelToken())


async def test_a_parents_stop_cuts_a_sub_runs_model_stream() -> None:
    provider, token = Parked(), CancelToken()
    child = Agent(name="child", model=provider)
    parent = Agent(
        name="parent",
        model=ScriptedProvider([call("ask_child", {"input": "go"}), text("done")]),
        tools=[child.as_tool()],
    )
    await _stop_when_reached(provider, token, parent)
    assert provider.ended == "cancelled"
