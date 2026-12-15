"""``lovia.testing.ScriptedProvider``'s script and what it records."""

from __future__ import annotations

from lovia import Agent, Runner, tool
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
