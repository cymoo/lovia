"""``lovia.testing.ScriptedProvider``'s script and what it records."""

from __future__ import annotations

import asyncio

import pytest

from lovia import Agent, Runner, tool
from lovia.exceptions import ContextOverflowError, ProviderError
from lovia.reliability import RetryPolicy
from lovia.testing import ScriptedProvider, call, text
from lovia.transcript import InputEntry, ToolResultEntry


@tool
def lookup(q: str) -> str:
    """Look ``q`` up."""
    return f"found {q}"


async def test_extend_adds_turns_a_later_run_answers_with() -> None:
    model = ScriptedProvider([text("first")])
    agent = Agent(name="bot", model=model)
    assert (await Runner.run(agent, "a")).output == "first"
    model.extend([text("second"), text("third")])
    assert (await Runner.run(agent, "b")).output == "second"
    assert (await Runner.run(agent, "c")).output == "third"


async def test_entries_keep_what_each_call_was_sent() -> None:
    model = ScriptedProvider([call("lookup", {"q": "tides"}), text("Done.")])
    agent = Agent(name="bot", model=model, tools=[lookup])
    await Runner.run(agent, "tides?")
    assert len(model.entries) == len(model.calls) == 2
    first, second = model.entries
    assert [e.content for e in first if isinstance(e, InputEntry)][-1] == "tides?"
    assert [e.origin for e in first if isinstance(e, InputEntry)][-1] == "user"
    [result] = [e for e in second if isinstance(e, ToolResultEntry)]
    assert result.output == "found tides"
    # A snapshot per call: the first holds no result the second one got.
    assert not any(isinstance(e, ToolResultEntry) for e in first)
    assert first[0] is not second[0]


async def test_a_turn_that_is_an_exception_is_raised_by_its_call() -> None:
    model = ScriptedProvider(
        [ProviderError("Overloaded", status_code=529, retryable=True), text("ok")]
    )
    agent = Agent(name="bot", model=model)
    retry = RetryPolicy(backoff_base=0.0, sleep=lambda _d: asyncio.sleep(0))
    assert (await Runner.run(agent, "hi", retry=retry)).output == "ok"
    assert len(model.calls) == 2  # the failed call is recorded too


async def test_a_scripted_error_fails_the_run_as_a_providers_would() -> None:
    model = ScriptedProvider([ContextOverflowError("prompt is too long")])
    with pytest.raises(ContextOverflowError):
        await Runner.run(Agent(name="bot", model=model), "hi")
    model.extend([text("after")])
    assert (await Runner.run(Agent(name="bot", model=model), "hi")).output == "after"
