from __future__ import annotations

import pytest
from pydantic import BaseModel

from lovia import Agent, Runner, tool, events
from lovia.stores import InMemorySession
from lovia.exceptions import MaxTurnsExceeded

from .scripted_provider import ScriptedProvider, call, text


@tool
async def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


@tool
async def fail_tool() -> str:
    """A tool that always raises."""
    raise RuntimeError("boom")


async def test_plain_text_run() -> None:
    provider = ScriptedProvider([text("Hello!")])
    agent = Agent(name="t", instructions="be brief", model=provider)
    result = await Runner.run(agent, "hi")
    assert result.output == "Hello!"
    assert result.turns == 1
    # result.entries is this run's own — user input + assistant reply, no system.
    assert [m.role for m in result.messages] == ["user", "assistant"]


async def test_tool_call_round_trip() -> None:
    provider = ScriptedProvider(
        [
            call("add", {"a": 2, "b": 3}, call_id="c1"),
            text("The answer is 5."),
        ]
    )
    agent = Agent(name="t", instructions="be helpful", model=provider, tools=[add])
    result = await Runner.run(agent, "what is 2+3?")
    assert result.output == "The answer is 5."
    roles = [m.role for m in result.messages]
    # This run's own entries — no leading system message.
    assert roles == ["user", "assistant", "tool", "assistant"]
    # Tool result message carries the call id.
    assert result.messages[2].tool_call_id == "c1"
    assert result.messages[2].content == "5"


async def test_tool_returning_parts_lands_in_entry_with_projection() -> None:
    from lovia import ImagePart, TextPart
    from lovia.transcript import ToolResultEntry

    image = ImagePart(data="aGVsbG8=", mime_type="image/png")

    @tool
    async def snap() -> list:
        """Return an image."""
        return [TextPart("shot.png"), image]

    provider = ScriptedProvider([call("snap", {}, call_id="c1"), text("saw it")])
    agent = Agent(name="t", instructions="x", model=provider, tools=[snap])
    result = await Runner.run(agent, "look")

    entry = next(e for e in result.entries if isinstance(e, ToolResultEntry))
    assert entry.parts == [TextPart("shot.png"), image]
    # ``output`` is the projection; ``raw`` is dropped (parts are the value).
    assert entry.output == "shot.png\n[image: image/png, 5 B]"
    assert entry.raw is None
    # The dict/JSON serialization round-trips through session storage shape.
    from lovia.transcript import entry_from_dict, entry_to_dict

    assert entry_from_dict(entry_to_dict(entry)) == entry


async def test_unknown_tool_does_not_crash_run() -> None:
    provider = ScriptedProvider(
        [
            call("does_not_exist", {}, call_id="c1"),
            text("ok, gave up"),
        ]
    )
    agent = Agent(name="t", instructions="x", model=provider, tools=[add])
    result = await Runner.run(agent, "go")
    # The runner should record an error message and keep going.
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "not available" in tool_msg.content
    assert result.output == "ok, gave up"


async def test_tool_exception_is_reported() -> None:
    provider = ScriptedProvider(
        [
            call("fail_tool", {}, call_id="c1"),
            text("noted"),
        ]
    )
    agent = Agent(name="t", instructions="x", model=provider, tools=[fail_tool])
    result = await Runner.run(agent, "go")
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "boom" in tool_msg.content


async def test_structured_output_via_prompt_instructions() -> None:
    class Sum(BaseModel):
        result: int

    # The scripted provider has no native response_format support, so the
    # runner conveys the schema through the system prompt and parses the
    # final text message as JSON.
    provider = ScriptedProvider([text('{"result": 5}')])
    agent = Agent(name="t", model=provider, output_type=Sum)
    result = await Runner.run(agent, "what is 2+3?")
    assert isinstance(result.output, Sum)
    assert result.output.result == 5
    # The schema contract lives in the system prompt, not a synthetic tool.
    system_msg = provider.calls[0][0]
    assert system_msg.role == "system"
    assert "JSON Schema" in (system_msg.content or "")


class _NativeProvider(ScriptedProvider):
    """Claims native JSON Schema and records what it was sent."""

    supports_json_schema = True

    def __init__(self, script: list) -> None:
        super().__init__(script)
        self.formats: list = []

    async def stream(self, entries, *, tools=None, response_format=None, settings=None):
        self.formats.append(response_format)
        async for delta in super().stream(entries, tools=tools, settings=settings):
            yield delta


async def test_native_structured_output_sends_the_strict_schema() -> None:
    class Sum(BaseModel):
        result: int
        note: str = ""

    provider = _NativeProvider([text('{"result": 5}')])
    result = await Runner.run(Agent(name="t", model=provider, output_type=Sum), "2+3?")

    # The wire schema is strict (``note`` required, no extra keys); the reply
    # is validated against the type itself, where ``note`` keeps its default.
    assert provider.formats == [
        {
            "type": "json_schema",
            "json_schema": {
                "name": "output",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "result": {"type": "integer"},
                        "note": {"type": "string", "description": 'default: ""'},
                    },
                    "required": ["result", "note"],
                    "additionalProperties": False,
                },
            },
        }
    ]
    assert result.output == Sum(result=5)
    assert all(m.role != "system" for m in provider.calls[0])


async def test_structured_output_without_a_strict_form_uses_the_prompt() -> None:
    # dict[str, int] has free-form keys: strict mode cannot say it, so even a
    # provider with native support gets the prompt contract instead.
    provider = _NativeProvider([text('{"a": 1}')])
    agent = Agent(name="t", model=provider, output_type=dict[str, int])
    result = await Runner.run(agent, "count")

    assert provider.formats == [None]
    assert result.output == {"a": 1}
    assert "JSON Schema" in (provider.calls[0][0].content or "")


async def test_max_turns_enforced() -> None:
    # Endless loop: model always calls a tool.
    provider = ScriptedProvider([call("add", {"a": 1, "b": 1}) for _ in range(5)])
    agent = Agent(name="t", model=provider, tools=[add])
    with pytest.raises(MaxTurnsExceeded):
        await Runner.run(agent, "go", max_turns=2)


async def test_typed_context_smoke() -> None:
    from dataclasses import dataclass

    @dataclass
    class Order:
        id: str
        qty: int

    agent: Agent[Order, str] = Agent(name="a", model=ScriptedProvider([text("ok")]))
    res = await Runner.run(agent, "ping", deps=Order(id="o1", qty=1))
    assert res.output == "ok"


async def test_session_round_trip() -> None:
    sess = InMemorySession()
    provider = ScriptedProvider([text("hello, alice"), text("welcome back, alice")])

    agent = Agent(name="t", instructions="x", model=provider)
    r1 = await Runner.run(agent, "I'm Alice", session=sess, session_id="u-alice")
    assert r1.output == "hello, alice"

    r2 = await Runner.run(agent, "remember me?", session=sess, session_id="u-alice")
    assert r2.output == "welcome back, alice"
    # The second call should see the prior transcript.
    second_call_messages = provider.calls[1]
    roles = [m.role for m in second_call_messages]
    # system + (history: user + assistant) + new user
    assert roles == ["system", "user", "assistant", "user"]


async def test_streaming_yields_deltas_and_completion() -> None:
    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="t", model=provider)
    seen: list[type] = []
    async for ev in Runner.stream(agent, "go"):
        seen.append(type(ev))
    assert events.RunStarted in seen
    assert events.TextDelta in seen
    assert events.ModelCallCompleted in seen
    assert events.RunCompleted in seen


async def test_event_category_bases() -> None:
    provider = ScriptedProvider([call("add", {"a": 2, "b": 3}), text("done")])
    agent = Agent(name="t", model=provider, tools=[add])

    tool_events: list[events.ToolEvent] = []
    async for ev in Runner.stream(agent, "go"):
        if isinstance(ev, events.ToolEvent):
            tool_events.append(ev)

    assert [type(ev) for ev in tool_events] == [
        events.ToolCallStarted,
        events.ToolCallCompleted,
    ]


def test_event_bases_sort_by_subject_not_outcome() -> None:
    assert issubclass(events.ToolCallFailed, events.ToolEvent)
    assert issubclass(events.ModelCallRetrying, events.TurnEvent)
    assert issubclass(events.RunFailed, events.RunEvent)
    assert not hasattr(events, "ErrorEvent")
    bases = {
        events.RunEvent,
        events.TurnEvent,
        events.DeltaEvent,
        events.InputEvent,
        events.ToolEvent,
        events.ContextEvent,
    }
    concrete = [
        cls
        for name in events.__all__
        if isinstance(cls := getattr(events, name), type)
        and issubclass(cls, events.Event)
        and cls not in bases | {events.Event}
    ]
    assert len(concrete) == 20
    assert all(len(bases & set(cls.__mro__)) == 1 for cls in concrete)


def test_an_events_repr_leaves_the_agent_out() -> None:
    agent = Agent(name="t", model=ScriptedProvider([]))
    assert repr(events.RunStarted(agent=agent)) == "RunStarted()"
    assert repr(events.TurnStarted(agent=agent, turn=2)) == "TurnStarted(turn=2)"


# --------------------------------------------------------------------- B1 ----


async def test_stream_handle_is_awaitable() -> None:
    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="t", model=provider)
    handle = Runner.stream(agent, "go")
    result = await handle
    assert result.output == "hi"


async def test_stream_handle_is_iterable_then_result() -> None:
    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="t", model=provider)
    handle = Runner.stream(agent, "go")
    seen: list[type] = []
    async for ev in handle:
        seen.append(type(ev))
    assert events.RunCompleted in seen
    # ``result()`` must still return after iteration.
    result = await handle.result()
    assert result.output == "hi"


async def test_stream_handle_double_iteration_raises() -> None:
    provider = ScriptedProvider([text("hi")])
    agent = Agent(name="t", model=provider)
    handle = Runner.stream(agent, "go")
    async for _ in handle:
        pass
    with pytest.raises(RuntimeError):
        async for _ in handle:
            pass


# --------------------------------------------------------------------- B4 ----


async def test_output_repair_recovers_from_invalid_json() -> None:
    class Sum(BaseModel):
        result: int

    provider = ScriptedProvider(
        [
            text("not even close to JSON"),
            text('{"result": 7}'),
        ]
    )
    agent = Agent(name="t", model=provider, output_type=Sum)
    result = await Runner.run(agent, "what?")
    assert isinstance(result.output, Sum)
    assert result.output.result == 7
    # The repair message must have been appended as a user turn between the
    # two assistant replies.
    second_call_messages = provider.calls[1]
    repair_msg = second_call_messages[-1]
    assert repair_msg.role == "user"
    assert "could not be parsed" in repair_msg.content


async def test_output_repair_disabled_raises() -> None:
    from lovia.exceptions import OutputValidationError

    class Sum(BaseModel):
        result: int

    provider = ScriptedProvider([text("garbage")])
    agent = Agent(name="t", model=provider, output_type=Sum, output_repair=False)
    with pytest.raises(OutputValidationError):
        await Runner.run(agent, "what?")


# --------------------------------------------------------------------- B5 ----


async def test_agent_as_tool_propagates_usage() -> None:
    from lovia.agent_tool import agent_as_tool

    child = Agent(name="child", model=ScriptedProvider([text("42")]))
    child_tool = agent_as_tool(child)

    parent_provider = ScriptedProvider(
        [
            call("ask_child", {"input": "what?"}, call_id="c1"),
            text("the answer is 42"),
        ]
    )
    parent = Agent(name="parent", model=parent_provider, tools=[child_tool])

    result = await Runner.run(parent, "go")
    # Parent + child token counts must accumulate (each scripted turn yields
    # ``Usage(input_tokens=1, output_tokens=1)``).
    assert result.usage.input_tokens >= 3
    assert result.usage.output_tokens >= 3


async def test_last_input_tokens_is_final_call_not_cumulative() -> None:
    from lovia.messages import Usage

    turn1 = call("add", {"a": 1, "b": 2}, call_id="c1")
    turn1.usage = Usage(input_tokens=10, output_tokens=2)
    turn2 = text("3")
    turn2.usage = Usage(input_tokens=25, output_tokens=3)
    agent = Agent(name="t", model=ScriptedProvider([turn1, turn2]), tools=[add])

    result = await Runner.run(agent, "1+2?")
    assert result.usage.input_tokens == 35  # cumulative across both calls
    assert result.last_input_tokens == 25  # the final prompt alone


async def test_message_completed_carries_its_calls_usage() -> None:
    from lovia.messages import Usage

    turn1 = call("add", {"a": 1, "b": 2}, call_id="c1")
    turn1.usage = Usage(input_tokens=10, output_tokens=2)
    turn2 = text("3")
    turn2.usage = Usage(input_tokens=25, output_tokens=3, cache_read_tokens=8)
    agent = Agent(name="t", model=ScriptedProvider([turn1, turn2]), tools=[add])

    seen = [
        ev.usage
        async for ev in Runner.stream(agent, "1+2?")
        if isinstance(ev, events.ModelCallCompleted)
    ]
    # Each call's own, as it completes — not the run's running total.
    assert seen == [
        Usage(input_tokens=10, output_tokens=2),
        Usage(input_tokens=25, output_tokens=3, cache_read_tokens=8),
    ]


async def test_each_model_call_announces_the_request_it_sends() -> None:
    turn1 = call("add", {"a": 1, "b": 2}, call_id="c1")
    turn1.finish_reason = "tool_calls"
    turn2 = text("3")
    turn2.finish_reason = "length"
    provider = ScriptedProvider([turn1, turn2])
    agent = Agent(name="t", instructions="be brief", model=provider, tools=[add])

    stream = [ev async for ev in Runner.stream(agent, "1+2?")]
    calls = [ev for ev in stream if isinstance(ev, events.ModelCallStarted)]

    # One per call, after its turn starts and before any of its output.
    kinds = [
        type(ev)
        for ev in stream
        if isinstance(
            ev, (events.TurnStarted, events.ModelCallStarted, events.ModelCallCompleted)
        )
    ]
    assert (
        kinds
        == [
            events.TurnStarted,
            events.ModelCallStarted,
            events.ModelCallCompleted,
        ]
        * 2
    )
    # What was sent, as the provider got it: the system prompt first, and
    # the second call also carries the first call and its result.
    assert [ev.entries for ev in calls] == provider.entries
    assert calls[0].entries[0].role == "system"  # type: ignore[union-attr]
    assert len(calls[1].entries) == len(calls[0].entries) + 2
    assert [ev.turn for ev in calls] == [1, 2]
    assert all(ev.provider is provider and ev.injected == 0 for ev in calls)
    assert "add" in [t["function"]["name"] for t in calls[0].tools]  # type: ignore[index]
    assert calls[0].settings is agent.settings and calls[0].response_format is None
    # The provider's own stop reason, per call.
    assert [
        ev.finish_reason for ev in stream if isinstance(ev, events.ModelCallCompleted)
    ] == ["tool_calls", "length"]


async def test_a_stop_while_the_request_is_announced_sends_nothing() -> None:
    from lovia import AgentHooks, RunCancelled

    hooks = AgentHooks()

    @hooks.on(events.ModelCallStarted)
    def stop(ev, ctx) -> None:
        ctx.cancel_token.cancel()

    provider = ScriptedProvider([text("never")])
    agent = Agent(name="t", model=provider, hooks=hooks)
    with pytest.raises(RunCancelled):
        await Runner.run(agent, "go")
    assert provider.entries == []


# ------------------------------------------------------------------------- #
# Provider lifecycle
# ------------------------------------------------------------------------- #


async def test_string_spec_provider_resolved_once_and_closed() -> None:
    """A provider built from a string spec is created once per run — so its
    HTTP client is reused across turns — and closed when the run ends."""
    from lovia.providers import _REGISTRY, register_provider

    created: list[ScriptedProvider] = []

    class _ClosableScripted(ScriptedProvider):
        def __init__(self) -> None:
            super().__init__([call("add", {"a": 2, "b": 3}, call_id="c1"), text("5")])
            self.closed = False
            created.append(self)

        async def aclose(self) -> None:
            self.closed = True

    register_provider("lifecycle-test", lambda model: _ClosableScripted())
    try:
        agent = Agent(name="t", model="lifecycle-test:m", tools=[add])
        result = await Runner.run(agent, "2+3?")
    finally:
        _REGISTRY.pop("lifecycle-test", None)

    assert result.output == "5"
    # Two turns, one provider instance: resolved per run, not per turn.
    assert len(created) == 1
    assert created[0].closed is True


async def test_user_supplied_provider_instance_is_not_closed() -> None:
    """The run never closes a Provider instance the caller owns."""
    closed: list[bool] = []

    class _Closable(ScriptedProvider):
        async def aclose(self) -> None:
            closed.append(True)

    provider = _Closable([text("hi")])
    agent = Agent(name="t", model=provider)
    result = await Runner.run(agent, "go")

    assert result.output == "hi"
    assert closed == []
