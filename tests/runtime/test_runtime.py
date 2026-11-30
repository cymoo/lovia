"""Regression tests for the lovia.runtime rewrite."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from pydantic import BaseModel

from lovia import Agent, CheckpointOptions, Handoff, Runner, tool
from lovia.exceptions import BudgetExceeded, ContextOverflowError, UserError
from lovia.plugins.mcp import MCP
from lovia.messages import AssistantTurn, ToolCall, Usage, system, user
from lovia.reliability import RunBudget
from lovia.stores import InMemoryCheckpointer, InMemorySession
from lovia.context import CompactionRequest, ContextResult
from lovia.transcript import (
    AssistantTextEntry,
    FinishDelta,
    InputEntry,
    TextDelta,
    ToolCallDelta,
    ToolCallEntry,
    entries_to_messages,
)

from ..scripted_provider import ScriptedProvider, batch, call, text


@tool
async def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


@tool
async def ping() -> str:
    """Reply with pong."""
    return "pong"


# ---------------------------------------------------------------------------
# Handoff connects the target agent's MCP servers
# ---------------------------------------------------------------------------


class _FakeMCPServer:
    """Minimal MCPServerLike: acts as its own connection."""

    close_after_run = True
    defer = False

    def __init__(self, *tools: Any) -> None:
        self._tools = list(tools)
        self.opened = 0
        self.closed = 0

    async def open(self) -> "_FakeMCPServer":
        self.opened += 1
        return self

    def tools(self) -> list[Any]:
        return list(self._tools)

    async def close(self) -> None:
        self.closed += 1


async def test_handoff_connects_target_agent_mcp_tools() -> None:
    server = _FakeMCPServer(ping)
    spanish = Agent(
        name="Spanish",
        model=ScriptedProvider(
            [call("ping", {}, call_id="p1"), text("¡pong recibido!")]
        ),
        plugins=[MCP(server)],
    )
    english = Agent(
        name="English",
        model=ScriptedProvider([call("transfer_to_spanish", {"reason": "idioma"})]),
        handoffs=[spanish],
    )

    result = await Runner.run(english, "Hola")

    assert result.output == "¡pong recibido!"
    assert server.opened == 1
    tool_outputs = [m.content for m in result.messages if m.role == "tool"]
    assert "pong" in tool_outputs
    # Run-scoped connections are closed when the run ends.
    assert server.closed == 1


# ---------------------------------------------------------------------------
# Handoff + caller-supplied system input: both systems reach the new agent
# (the adapter merges them into one ``system`` param — no provider rejection)
# ---------------------------------------------------------------------------


async def test_handoff_surfaces_both_caller_and_target_system_to_model() -> None:
    # A systemless agent carrying a caller-supplied leading system() input hands
    # off to an agent that DOES render a system prompt. The handoff preserves the
    # caller's system (it is run content, not the runner's head), so the new
    # agent's view leads with TWO system entries: the target's head, then the
    # caller's. That is exactly the shape ``_to_anthropic_messages`` collapses
    # into a single ``system`` param (see
    # tests/providers/test_anthropic.py::test_message_translation_extracts_system_and_tool_blocks),
    # and OpenAI merges adjacent same-role messages — so no provider rejects it.
    specialist = Agent(
        name="specialist",
        instructions="B-SYS",
        model=ScriptedProvider([text("final")]),
    )
    triage = Agent(
        name="triage",  # systemless: no runner head of its own
        model=ScriptedProvider(
            [call("transfer_to_specialist", {"reason": "x"}, call_id="c1")]
        ),
        handoffs=[Handoff(target=specialist)],
    )

    result = await Runner.run(triage, [system("USER-SYS"), user("hi")])
    assert result.output == "final"

    # The specialist's first model call sees both systems — target head first,
    # the caller's preserved next — then the user turn.
    inbox = specialist.model.calls[0]  # type: ignore[attr-defined]
    assert [m.content for m in inbox if m.role == "system"] == ["B-SYS", "USER-SYS"]
    assert [m.role for m in inbox[:3]] == ["system", "system", "user"]


# ---------------------------------------------------------------------------
# Malformed tool arguments are reported to the model, not swallowed
# ---------------------------------------------------------------------------


async def test_invalid_tool_arguments_reported_to_model() -> None:
    bad_call = AssistantTurn(
        content=None,
        tool_calls=[ToolCall(id="c1", name="add", arguments="{not json")],
        usage=Usage(input_tokens=1, output_tokens=1),
    )
    provider = ScriptedProvider([bad_call, text("let me retry")])
    agent = Agent(name="t", model=provider, tools=[add])

    result = await Runner.run(agent, "go")

    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "Invalid JSON in tool arguments" in tool_msg.content
    assert result.output == "let me retry"


async def test_malformed_tool_call_is_normalized_before_being_re_sent() -> None:
    # A stream truncated mid-call leaves invalid-JSON arguments. They must be
    # normalized in the transcript so the *next* request — which re-sends the
    # whole history — is valid JSON, not a provider-side 400 waiting to happen.
    bad = AssistantTurn(
        content=None,
        tool_calls=[ToolCall(id="c1", name="add", arguments='{"a": 1')],
        usage=Usage(input_tokens=1, output_tokens=1),
    )
    provider = ScriptedProvider([bad, text("ok")])
    agent = Agent(name="t", model=provider, tools=[add])

    await Runner.run(agent, "go")

    # calls[1] = the second model call; its history carries the tool call.
    resent = provider.calls[1]
    assistant = next(m for m in resent if m.role == "assistant" and m.tool_calls)
    args = assistant.tool_calls[0].arguments
    assert json.loads(args) == {"_raw": '{"a": 1'}  # valid JSON, original kept


async def test_valid_but_non_object_tool_args_are_normalized_before_re_send() -> None:
    # Valid JSON that isn't an object (here a bare array) parses cleanly, so the
    # bad-JSON gate never fires — but Anthropic unpacks arguments into
    # tool_use.input, which must be an object, and 400s on a bare array/scalar.
    # Normalization must wrap these too, not only unparseable text. Rejected as
    # an unknown tool so the (unmodified) call reaches re-serialization.
    bad = AssistantTurn(
        content=None,
        tool_calls=[ToolCall(id="c1", name="ghost", arguments="[1, 2]")],
        usage=Usage(input_tokens=1, output_tokens=1),
    )
    provider = ScriptedProvider([bad, text("ok")])
    agent = Agent(name="t", model=provider, tools=[add])

    await Runner.run(agent, "go")

    resent = provider.calls[1]
    assistant = next(m for m in resent if m.role == "assistant" and m.tool_calls)
    args = assistant.tool_calls[0].arguments
    assert json.loads(args) == {"_raw": "[1, 2]"}  # wrapped into a JSON object


async def test_length_truncated_tool_call_tells_model_it_hit_the_token_limit() -> None:
    # finish_reason="length" cut the call off mid-arguments. The model must
    # learn it was truncated — not that its JSON was merely "invalid", which
    # would send it looping on the same oversized call.
    bad = AssistantTurn(
        content=None,
        tool_calls=[ToolCall(id="c1", name="add", arguments='{"a": 1')],
        usage=Usage(input_tokens=1, output_tokens=1),
        finish_reason="length",
    )
    provider = ScriptedProvider([bad, text("ok")])
    agent = Agent(name="t", model=provider, tools=[add])

    result = await Runner.run(agent, "go")

    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "output token limit" in tool_msg.content
    assert "Invalid JSON" not in tool_msg.content


@pytest.mark.parametrize(
    ("finish", "says"), [("length", "output token limit"), (None, "Invalid JSON")]
)
async def test_a_resumed_cut_off_call_keeps_its_finish_reason(
    finish: str | None, says: str
) -> None:
    # The call is saved with its turn, then left pending (a budget of zero
    # stops it before its arguments are read). The resume that drains it must
    # still know why the turn ended; a head without one (older checkpoints)
    # falls back to the plain message.
    bad = AssistantTurn(
        content=None,
        tool_calls=[ToolCall(id="c1", name="add", arguments='{"a": 1')],
        usage=Usage(input_tokens=1, output_tokens=1),
        finish_reason=finish,
    )
    cp = InMemoryCheckpointer()
    agent = Agent(name="t", model=ScriptedProvider([bad, text("ok")]), tools=[add])
    with pytest.raises(BudgetExceeded):
        await Runner.run(
            agent,
            "go",
            budget=RunBudget(max_tool_calls=0),
            checkpoint=CheckpointOptions(cp, "r1"),
        )

    result = await Runner.run(agent, [], checkpoint=CheckpointOptions(cp, "r1"))

    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert says in tool_msg.content


async def test_a_replayed_completed_run_reports_its_finish_reason() -> None:
    cut_short = text("partial")
    cut_short.finish_reason = "length"
    provider = ScriptedProvider([cut_short])
    cp = InMemoryCheckpointer()
    agent = Agent(name="t", model=provider)
    first = await Runner.run(agent, "go", checkpoint=CheckpointOptions(cp, "r1"))

    replayed = await Runner.run(agent, "go", checkpoint=CheckpointOptions(cp, "r1"))

    assert len(provider.calls) == 1
    assert first.finish_reason == replayed.finish_reason == "length"


# ---------------------------------------------------------------------------
# Compacted views keep the per-run extra_instructions addendum
# ---------------------------------------------------------------------------


class _DropSystemPolicy:
    """Always returns a changed view with the leading system entry removed."""

    async def compact(self, req: CompactionRequest) -> ContextResult:
        entries = [
            e
            for e in req.entries
            if not (isinstance(e, InputEntry) and e.role == "system")
        ]
        return ContextResult(entries=entries, changed=True, reason="test")


async def test_compacted_view_keeps_extra_instructions() -> None:
    provider = ScriptedProvider([text("ok")])
    agent = Agent(name="t", instructions="base prompt", model=provider)

    await Runner.run(
        agent,
        "hi",
        extra_instructions="SECRET-ADDENDUM",
        context_policy=_DropSystemPolicy(),
    )

    system_msg = provider.calls[0][0]
    assert system_msg.role == "system"
    assert "base prompt" in system_msg.content
    assert "SECRET-ADDENDUM" in system_msg.content


class _SpendingPolicy:
    """A policy whose own model calls (summaries) cost tokens."""

    async def compact(self, req: CompactionRequest) -> ContextResult:
        req.usage.add(Usage(input_tokens=100, output_tokens=50))
        return ContextResult(entries=list(req.entries))


async def test_policy_usage_is_on_the_books_but_not_the_calibration() -> None:
    # Two turns, one policy call each: the run's own model calls cost 1 in +
    # 1 out per turn; the policy's spend rides along. ``last_input_tokens``
    # calibrates the *main* call's estimate, so it must stay the provider's
    # count for the turn.
    provider = ScriptedProvider([call("ping", {}), text("done")])
    agent = Agent(name="t", model=provider, tools=[ping])
    result = await Runner.run(agent, "hi", context_policy=_SpendingPolicy())
    assert result.usage.input_tokens == 202
    assert result.usage.output_tokens == 102
    assert result.last_input_tokens == 1


async def test_a_resumed_run_gives_calibration_nothing_first() -> None:
    """Call 2 dies after its compaction ran: the checkpointed estimate is
    call 2's view, while the head's count is call 1's. The resumed run's first
    compaction must not pair them."""
    seen: list[int | None] = []

    class Recording:
        async def compact(self, req: CompactionRequest) -> ContextResult:
            seen.append(req.last_input_tokens)
            return ContextResult(entries=list(req.entries))

    class Dropping(ScriptedProvider):
        calls = 0

        async def stream(self, *args: Any, **kwargs: Any):
            type(self).calls += 1
            if type(self).calls == 2:
                raise ConnectionError("dropped")
            async for delta in super().stream(*args, **kwargs):
                yield delta

    first = call("ping", {}, call_id="c1")
    first.usage = Usage(input_tokens=300, output_tokens=1)
    agent = Agent(name="t", model=Dropping([first, text("done")]), tools=[ping])
    checkpoint = CheckpointOptions(InMemoryCheckpointer(), "r")
    with pytest.raises(ConnectionError):
        await Runner.run(agent, "hi", context_policy=Recording(), checkpoint=checkpoint)
    seen.clear()
    await Runner.run(agent, "hi", context_policy=Recording(), checkpoint=checkpoint)
    assert seen and seen[0] is None


async def test_a_call_without_a_token_count_gives_calibration_nothing() -> None:
    """The policy pairs the real count with the estimate of the view just
    sent: after a call that reports none, an older call's count (another
    model's, after a handoff) must not reach it. The run's last *reported*
    figure — what the web's context ring shows — is kept."""
    seen: list[int | None] = []

    class Recording:
        async def compact(self, req: CompactionRequest) -> ContextResult:
            seen.append(req.last_input_tokens)
            return ContextResult(entries=list(req.entries))

    counted = call("ping", {}, call_id="c1")
    counted.usage = Usage(input_tokens=40, output_tokens=1)
    silent = call("ping", {}, call_id="c2")
    silent.usage = Usage(input_tokens=0, output_tokens=1)
    done = text("done")
    done.usage = Usage(input_tokens=0, output_tokens=1)
    agent = Agent(
        name="t", model=ScriptedProvider([counted, silent, done]), tools=[ping]
    )
    result = await Runner.run(agent, "hi", context_policy=Recording())
    assert seen == [None, 40, None]
    assert result.last_input_tokens == 40


class _CarryingPolicy:
    """Records what it is handed; keeps a carried state so segments get one,
    and ids its views (or not)."""

    def __init__(self, *, ids: bool = True) -> None:
        self.seen: list[tuple[int | None, str | None]] = []
        self.ids = ids
        self.returned: list[str | None] = []

    async def compact(self, req: CompactionRequest) -> ContextResult:
        self.seen.append((req.last_input_tokens, req.last_view_id))
        calls = req.scratch.get("calls", 0) + 1
        req.scratch["calls"] = calls
        view_id = f"{id(self)}-{calls}" if self.ids else None
        self.returned.append(view_id)
        return ContextResult(entries=list(req.entries), view_id=view_id)


def _carried(tokens: object, view_id: object = "v1") -> dict[str, object]:
    return {"input_tokens": tokens, "view_id": view_id}


def _counted(reply: str, tokens: int) -> AssistantTurn:
    turn = text(reply)
    turn.usage = Usage(input_tokens=tokens, output_tokens=1)
    return turn


async def test_a_new_run_calibrates_against_the_previous_runs_final_call() -> None:
    """Plain chat — one call per run — still feeds calibration: the next run's
    first compaction gets the final call's count from the segment, with the
    id of the view that call sent."""
    policy = _CarryingPolicy()
    session = InMemorySession()
    agent = Agent(
        name="t", model=ScriptedProvider([_counted("a", 120), _counted("b", 180)])
    )
    for prompt in ("one", "two"):
        await Runner.run(
            agent, prompt, context_policy=policy, session=session, session_id="s"
        )
    assert policy.seen == [(None, None), (120, policy.returned[0])]


async def test_within_a_run_each_count_comes_with_its_views_id() -> None:
    policy = _CarryingPolicy()
    first = call("ping", {}, call_id="c1")
    first.usage = Usage(input_tokens=40, output_tokens=1)
    agent = Agent(
        name="t", model=ScriptedProvider([first, _counted("b", 1)]), tools=[ping]
    )
    await Runner.run(agent, "hi", context_policy=policy)
    assert policy.seen == [(None, None), (40, policy.returned[0])]


async def test_the_carried_count_comes_from_the_segment_whose_state_is_carried() -> (
    None
):
    """Each count pairs with its own segment's estimate: a later segment
    without carried state contributes neither, even if it holds a count."""
    policy = _CarryingPolicy()
    session = InMemorySession()
    agent = Agent(
        name="t", model=ScriptedProvider([_counted("a", 120), _counted("b", 1)])
    )
    await Runner.run(
        agent, "one", context_policy=policy, session=session, session_id="s"
    )
    await session.append(
        "s",
        [InputEntry(role="user", content="appended")],
        meta={"calibration": _carried(999)},
    )
    await Runner.run(
        agent, "two", context_policy=policy, session=session, session_id="s"
    )
    assert policy.seen == [(None, None), (120, policy.returned[0])]


@pytest.mark.parametrize("between", ["noop", "no-ids"])
async def test_a_final_view_without_an_id_carries_no_count(between: str) -> None:
    """A run under a policy that ids no view (``NoopContextPolicy``, or one
    that keeps keys of its own) hands the previous run's state on — with an
    estimate of an older view. Its final count has no id to travel with."""
    from lovia.context import NoopContextPolicy

    other: Any = (
        NoopContextPolicy() if between == "noop" else _CarryingPolicy(ids=False)
    )
    policy = _CarryingPolicy()
    session = InMemorySession()
    agent = Agent(
        name="t",
        model=ScriptedProvider(
            [_counted("a", 30), _counted("b", 10_050), _counted("c", 1)]
        ),
    )
    await Runner.run(
        agent, "one", context_policy=policy, session=session, session_id="s"
    )
    await Runner.run(
        agent,
        "two",
        context_policy=other,
        session=session,
        session_id="s",
    )
    await Runner.run(
        agent, "three", context_policy=policy, session=session, session_id="s"
    )
    assert policy.seen == [(None, None), (None, None)]


async def test_a_non_str_view_id_is_dropped_not_stored(tmp_path) -> None:
    """A custom policy's type slip (a ``uuid.UUID`` id) must not reach the
    session store, where it would fail to serialize and lose the turn."""
    import uuid

    from lovia.stores import SQLiteSession

    class UuidIds:
        async def compact(self, req: CompactionRequest) -> ContextResult:
            req.scratch["x"] = 1
            return ContextResult(entries=list(req.entries), view_id=uuid.uuid4())  # type: ignore[arg-type]  # the slip under test

    session = SQLiteSession(tmp_path / "s.db")
    agent = Agent(name="t", model=ScriptedProvider([_counted("a", 5)]))
    await Runner.run(
        agent, "one", context_policy=UuidIds(), session=session, session_id="s"
    )
    (segment,) = await session.segments("s")
    assert "calibration" not in (segment.meta or {})


async def test_a_final_call_without_a_count_carries_none() -> None:
    policy = _CarryingPolicy()
    session = InMemorySession()
    agent = Agent(
        name="t", model=ScriptedProvider([_counted("a", 0), _counted("b", 1)])
    )
    for prompt in ("one", "two"):
        await Runner.run(
            agent, prompt, context_policy=policy, session=session, session_id="s"
        )
    assert policy.seen == [(None, None), (None, None)]
    segments = await session.segments("s")
    assert "calibration" not in (segments[0].meta or {})


async def test_single_call_runs_move_the_default_policys_ratio() -> None:
    """End to end with the real ``Compaction``: chat turns that over-count
    (real 30 tokens per call, far under bytes/4) pull the ratio below 1.0."""
    from lovia.context import Compaction, CompactionState

    session = InMemorySession()
    agent = Agent(
        name="t",
        instructions="x" * 2000,
        model=ScriptedProvider([_counted("a", 30), _counted("b", 30)]),
    )
    policy = Compaction(context_window=128_000)
    for prompt in ("one", "two"):
        await Runner.run(
            agent, prompt, context_policy=policy, session=session, session_id="s"
        )
    first, second = await session.segments("s")
    state = CompactionState.load(first.meta["context_state"])
    assert (first.meta or {})["calibration"] == {
        "input_tokens": 30,
        "view_id": state.last_view_id,
    }
    assert state.ratio == 1.0
    assert CompactionState.load(second.meta["context_state"]).ratio < 1.0


class _Traced:
    """A pass-through wrapper: returns its delegate's result unchanged."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def compact(self, req: CompactionRequest) -> ContextResult:
        return await self.inner.compact(req)


@pytest.mark.parametrize("wrap", [False, True])
async def test_a_policy_switch_between_runs_never_mis_calibrates(wrap: bool) -> None:
    """Compaction → another policy that ids its views (keeping its estimate
    under its own key) → Compaction: the count run 3 is handed measured the
    other policy's view, not the one Compaction's carried estimate describes.
    The id tells them apart — also through a wrapper whose class never
    changes while its delegate does."""
    from lovia.context import Compaction, CompactionState

    def policy(inner: Any) -> Any:
        return _Traced(inner) if wrap else inner

    compaction = Compaction(context_window=128_000)
    session = InMemorySession()
    agent = Agent(
        name="t",
        instructions="x" * 2000,
        model=ScriptedProvider(
            [_counted("a", 400), _counted("b", 50_000), _counted("c", 400)]
        ),
    )
    for prompt, active in (
        ("one", compaction),
        ("two", _CarryingPolicy()),
        ("three", compaction),
    ):
        await Runner.run(
            agent,
            prompt,
            context_policy=policy(active),
            session=session,
            session_id="s",
        )
    segments = await session.segments("s")
    assert segments[1].meta["calibration"]["input_tokens"] == 50_000
    ratio = CompactionState.load(segments[2].meta["context_state"]).ratio
    assert ratio == 1.0  # the 50K sample (for another view) was skipped


@pytest.mark.parametrize(
    ("stored", "handed"),
    [
        (_carried(120), (120, "v1")),  # control: well-formed
        (_carried("120"), (None, None)),
        (_carried(True), (None, None)),
        (_carried(-5), (None, None)),
        (_carried(0), (None, None)),
        (_carried(1.5), (None, None)),
        (_carried(120, None), (None, None)),
        (_carried(120, 7), (None, None)),
        (120, (None, None)),
        ({"input_tokens": 120, "policy": "older.Format"}, (None, None)),
    ],
)
async def test_a_malformed_carried_count_is_ignored(
    stored: object, handed: tuple[int | None, str | None]
) -> None:
    policy = _CarryingPolicy()
    session = InMemorySession()
    await session.append(
        "s",
        [InputEntry(role="user", content="earlier")],
        meta={"context_state": {"calls": 1}, "calibration": stored},
    )
    agent = Agent(name="t", model=ScriptedProvider([_counted("a", 1)]))
    await Runner.run(
        agent, "two", context_policy=policy, session=session, session_id="s"
    )
    assert policy.seen == [handed]


async def test_policy_usage_counts_against_the_budget_before_the_model_call() -> None:
    provider = ScriptedProvider([text("done")])
    agent = Agent(name="t", model=provider)
    with pytest.raises(BudgetExceeded):
        await Runner.run(
            agent,
            "hi",
            context_policy=_SpendingPolicy(),
            budget=RunBudget(max_total_tokens=100),
        )
    assert provider.calls == []  # stopped at the safe point after compaction


# ---------------------------------------------------------------------------
# Budget-limited runs checkpoint as interrupted and can be resumed
# ---------------------------------------------------------------------------


async def test_budget_exceeded_is_interrupted_and_resumable() -> None:
    provider = ScriptedProvider(
        [
            call("add", {"a": 1, "b": 1}, call_id="c1"),
            call("add", {"a": 2, "b": 2}, call_id="c2"),
            text("done"),
        ]
    )
    agent = Agent(name="t", model=provider, tools=[add])
    cp = InMemoryCheckpointer()

    with pytest.raises(BudgetExceeded):
        await Runner.run(
            agent,
            "go",
            checkpoint=CheckpointOptions(cp, "budgeted"),
            budget=RunBudget(max_tool_calls=1),
        )

    snap = await cp.load("budgeted")
    assert snap is not None
    assert snap.status == "interrupted"

    # Resume without the tight budget: the pending call drains, then the
    # remaining script completes the run.
    result = await Runner.run(
        agent,
        [],
        checkpoint=CheckpointOptions(cp, "budgeted", if_run_exists="resume_only"),
    )
    assert result.output == "done"


# ---------------------------------------------------------------------------
# entries_to_messages concatenates consecutive assistant text entries
# ---------------------------------------------------------------------------


def test_entries_to_messages_concatenates_consecutive_text() -> None:
    messages = entries_to_messages(
        [AssistantTextEntry(content="Hello, "), AssistantTextEntry(content="world")]
    )
    assert [m.role for m in messages] == ["assistant"]
    assert messages[0].content == "Hello, world"


# ---------------------------------------------------------------------------
# A context overflow after output reached the consumer is not retried
# ---------------------------------------------------------------------------


class _MidStreamOverflowProvider:
    """Streams a delta, then raises ContextOverflowError."""

    name = "midstream-overflow"
    model = "fake-model"

    def __init__(self) -> None:
        self.stream_count = 0

    async def stream(self, entries, *, tools=None, response_format=None, settings=None):
        self.stream_count += 1
        yield TextDelta(text="partial")
        raise ContextOverflowError("simulated mid-stream overflow")


async def test_overflow_after_forwarded_output_is_not_retried() -> None:
    provider = _MidStreamOverflowProvider()
    agent = Agent(name="t", instructions="x", model=provider)

    with pytest.raises(ContextOverflowError):
        await Runner.run(agent, "go")

    # No silent re-stream: the provider was called exactly once.
    assert provider.stream_count == 1


# ---------------------------------------------------------------------------
# A pre-output overflow is retried reactively, and the runner forwards the
# endpoint's reported window into the policy — the only learning path since
# providers no longer memoize enforced windows themselves.
# ---------------------------------------------------------------------------


class _RecoveringOverflowProvider:
    """Call 1: request a huge tool result. Call 2: reject the prompt naming
    the window. Call 3 (the reactive retry): answer."""

    name = "overflow-recovers"
    model = "fake-model"

    def __init__(self) -> None:
        self.stream_count = 0

    async def stream(self, entries, *, tools=None, response_format=None, settings=None):
        self.stream_count += 1
        if self.stream_count == 1:
            yield ToolCallDelta(index=0, call_id="c1", name="dump", arguments="{}")
            yield FinishDelta(reason="tool_calls")
        elif self.stream_count == 2:
            err = ContextOverflowError(
                "prompt is too long: 12000 tokens > 8192 maximum"
            )
            err.reported_window = 8_192
            raise err
        else:
            yield TextDelta(text="recovered")
            yield FinishDelta(reason="stop")


async def test_reactive_overflow_forwards_the_reported_window(caplog) -> None:
    import logging

    @tool
    async def dump() -> str:
        """Return a huge payload."""
        return "x" * 40_000

    provider = _RecoveringOverflowProvider()
    agent = Agent(name="t", instructions="x", model=provider, tools=[dump])

    with caplog.at_level(logging.INFO, logger="lovia.context.compaction"):
        result = await Runner.run(agent, "go")

    # The reactive compact shrank the view (the oversized tool result gave it
    # something to cut) and the retry succeeded.
    assert result.output == "recovered"
    assert provider.stream_count == 3
    # The window the endpoint named in its rejection reached the policy via
    # request.reported_window — pipeline tests inject the field directly, so
    # this is the one place the runner-side forwarding is exercised.
    assert any("learned 8192 tokens" in rec.getMessage() for rec in caplog.records)


async def test_message_completed_names_the_window_it_was_budgeted_against() -> None:
    from lovia import events
    from lovia.context import Compaction

    @tool
    async def dump() -> str:
        """Return a huge payload."""
        return "x" * 40_000

    async def windows(agent: Agent) -> list[int | None]:
        return [
            ev.context_window
            async for ev in Runner.stream(agent, "go")
            if isinstance(ev, events.MessageCompleted)
        ]

    # No window known up front: the first call names none; the retry names
    # the one the endpoint's overflow taught the policy.
    agent = Agent(
        name="t", instructions="x", model=_RecoveringOverflowProvider(), tools=[dump]
    )
    assert await windows(agent) == [None, 8_192]
    # A configured window is the budget from the first call on.
    agent = Agent(
        name="t",
        model=ScriptedProvider([text("hi")]),
        context_policy=Compaction(context_window=100_000),
    )
    assert await windows(agent) == [100_000]


async def test_overflow_after_a_transient_retry_still_compacts() -> None:
    # A retry notice is not output: an overflow on the retried attempt must
    # still take the reactive path, not "already streamed, give up".
    from lovia.exceptions import ProviderError
    from lovia.reliability import RetryPolicy

    @tool
    async def dump() -> str:
        """Return a huge payload."""
        return "x" * 40_000

    class _FlakyThenOverflow:
        """Call 1: request the huge tool result. Call 2: a connection blip
        (retried). Call 3: reject the prompt. Call 4 (reactive retry): answer."""

        name = "flaky-then-overflow"
        model = "fake-model"
        stream_count = 0

        async def stream(self, entries, **kwargs):
            self.stream_count += 1
            if self.stream_count == 1:
                yield ToolCallDelta(index=0, call_id="c1", name="dump", arguments="{}")
                yield FinishDelta(reason="tool_calls")
            elif self.stream_count == 2:
                raise ProviderError("connection reset", retryable=True)
            elif self.stream_count == 3:
                raise ContextOverflowError("prompt is too long", reported_window=8_192)
            else:
                yield TextDelta(text="recovered")
                yield FinishDelta(reason="stop")

    async def _no_sleep(_delay: float) -> None:
        pass

    provider = _FlakyThenOverflow()
    agent = Agent(name="t", instructions="x", model=provider, tools=[dump])

    result = await Runner.run(
        agent, "go", retry=RetryPolicy(max_attempts=2, sleep=_no_sleep)
    )
    assert result.output == "recovered"
    assert provider.stream_count == 4


# ---------------------------------------------------------------------------
# Lenient JSON parsing tolerates markdown fences around structured output
# ---------------------------------------------------------------------------


async def test_structured_output_parses_fenced_json() -> None:
    class Out(BaseModel):
        value: int

    provider = ScriptedProvider([text('```json\n{"value": 42}\n```')])
    agent = Agent(name="t", model=provider, output_type=Out)

    result = await Runner.run(agent, "go")
    assert isinstance(result.output, Out)
    assert result.output.value == 42


# ---------------------------------------------------------------------------
# Resuming a session-backed run persists the transcript on completion
# ---------------------------------------------------------------------------


async def test_resume_persists_session_history() -> None:
    provider = ScriptedProvider(
        [
            call("add", {"a": 1, "b": 1}, call_id="c1"),
            call("add", {"a": 2, "b": 2}, call_id="c2"),
            text("done"),
        ]
    )
    agent = Agent(name="t", model=provider, tools=[add])
    cp = InMemoryCheckpointer()
    session = InMemorySession()

    with pytest.raises(BudgetExceeded):
        await Runner.run(
            agent,
            "go",
            checkpoint=CheckpointOptions(cp, "sessioned"),
            session=session,
            session_id="s1",
            budget=RunBudget(max_tool_calls=1),
        )

    result = await Runner.run(
        agent,
        [],
        checkpoint=CheckpointOptions(cp, "sessioned", if_run_exists="resume_only"),
        session=session,
        session_id="s1",
    )

    assert result.output == "done"
    history = await session.load("s1")
    assert history, "resumed run must write its transcript back to the session"
    final_messages = entries_to_messages(history)
    assert any(m.role == "assistant" and m.content == "done" for m in final_messages)


# ---------------------------------------------------------------------------
# A cancelled run still persists an interrupted (resumable) snapshot
# ---------------------------------------------------------------------------


class _CancelMidStreamProvider:
    """Yields one delta, then raises CancelledError (simulated cancellation)."""

    name = "cancel-midstream"
    model = "fake-model"

    async def stream(self, entries, *, tools=None, response_format=None, settings=None):
        yield TextDelta(text="partial")
        raise asyncio.CancelledError()


async def test_cancelled_run_persists_interrupted_snapshot() -> None:
    provider = _CancelMidStreamProvider()
    agent = Agent(name="t", instructions="x", model=provider)
    cp = InMemoryCheckpointer()

    with pytest.raises(asyncio.CancelledError):
        await Runner.run(agent, "go", checkpoint=CheckpointOptions(cp, "cancelled"))

    snap = await cp.load("cancelled")
    assert snap is not None
    assert snap.status == "interrupted"


# ---------------------------------------------------------------------------
# A run that handed off resumes as the *target* agent (handoff-graph resolution)
# ---------------------------------------------------------------------------


@tool
async def specialist_only(x: int) -> int:
    """A tool only the specialist agent registers."""
    return x * 10


def _triage_to_specialist() -> tuple[Agent, Agent]:
    """Triage that immediately transfers to a specialist with its own tool."""
    specialist = Agent(
        name="Specialist",
        instructions="SPECIALIST-BASE",
        model=ScriptedProvider(
            [
                call("specialist_only", {"x": 2}, call_id="s1"),
                text("done by specialist"),
            ]
        ),
        tools=[specialist_only],
    )
    triage = Agent(
        name="Triage",
        instructions="TRIAGE-BASE",
        model=ScriptedProvider(
            [call("transfer_to_specialist", {"reason": "needs help"}, call_id="t1")]
        ),
        handoffs=[specialist],
    )
    return triage, specialist


async def test_resume_after_handoff_continues_as_target_agent() -> None:
    triage, specialist = _triage_to_specialist()
    cp = InMemoryCheckpointer()

    # max_tool_calls=1: the transfer consumes the budget, so the specialist's
    # own tool call trips it — interrupting *after* the handoff, with a snapshot
    # whose active agent is the specialist.
    with pytest.raises(BudgetExceeded):
        await Runner.run(
            triage,
            "go",
            checkpoint=CheckpointOptions(cp, "h1"),
            budget=RunBudget(max_tool_calls=1),
        )

    snap = await cp.load("h1")
    assert snap is not None
    assert snap.status == "interrupted"
    # The snapshot records the *target* agent — the case that used to make
    # resume impossible.
    assert snap.agent_name == "Specialist"

    # Resume with the entry agent: the loop resolves the active agent from the
    # handoff graph, drains the pending specialist tool call against the
    # specialist's tools, and completes as the specialist.
    result = await Runner.run(
        triage,
        [],
        checkpoint=CheckpointOptions(cp, "h1", if_run_exists="resume_only"),
    )
    assert result.output == "done by specialist"
    assert result.final_agent.name == "Specialist"


async def test_resume_with_unreachable_entry_agent_raises() -> None:
    triage, _ = _triage_to_specialist()
    cp = InMemoryCheckpointer()
    with pytest.raises(BudgetExceeded):
        await Runner.run(
            triage,
            "go",
            checkpoint=CheckpointOptions(cp, "h2"),
            budget=RunBudget(max_tool_calls=1),
        )

    # An unrelated entry agent cannot reach "Specialist" through its handoffs,
    # so resume fails fast with a clear error instead of silently mis-running.
    other = Agent(name="Other", model=ScriptedProvider([text("noop")]))
    with pytest.raises(UserError, match="not reachable"):
        await Runner.run(
            other,
            [],
            checkpoint=CheckpointOptions(cp, "h2", if_run_exists="resume_only"),
        )


async def test_resume_applies_a_handoff_that_fired_before_the_interrupt() -> None:
    # The transfer executed (its result is in the transcript) but the loop
    # applies handoffs only at the end of the turn, and the remaining tool
    # tripped the budget first. The snapshot must carry the pending transfer,
    # or the resume continues as the wrong agent with "Transferred to b" in
    # its own history.
    fired: list[str] = []

    async def on_handoff(args: dict[str, Any], ctx: Any) -> None:
        fired.append(args.get("reason", ""))

    b = Agent(name="b", model=ScriptedProvider([text("from b")]))
    a = Agent(
        name="a",
        model=ScriptedProvider(
            [batch(("transfer_to_b", {"reason": "r"}), ("ping", {}))]
        ),
        tools=[ping],
        handoffs=[Handoff(target=b, on_handoff=on_handoff)],
    )
    cp = InMemoryCheckpointer()
    with pytest.raises(BudgetExceeded):
        await Runner.run(
            a,
            "go",
            checkpoint=CheckpointOptions(cp, "h3"),
            budget=RunBudget(max_tool_calls=1),
        )
    snap = await cp.load("h3")
    assert snap is not None and snap.status == "interrupted"
    assert snap.agent_name == "a"  # not yet switched...
    assert snap.pending_handoff == "b"  # ...but the switch is on record

    result = await Runner.run(
        a, [], checkpoint=CheckpointOptions(cp, "h3", if_run_exists="resume_only")
    )
    assert result.output == "from b"
    assert result.final_agent.name == "b"
    # ``ping`` was drained by ``a`` before the switch; the transfer itself
    # (and its side effect) ran exactly once, in the original process.
    tool_msgs = [m for m in result.messages if m.role == "tool"]
    assert [m.content for m in tool_msgs] == ["Transferred to b (r)", "pong"]
    assert fired == ["r"]


async def test_resume_retries_a_handoff_whose_target_failed_to_activate() -> None:
    # The transfer fired, then the target's plugin setup failed while the
    # loop was switching agents. The pending transfer must survive that
    # failure so a resume (after the cause is fixed) completes the switch.
    from lovia.plugins.base import PluginInstance

    class _FlakyPlugin:
        name = "flaky"
        failures = 1

        async def setup(self, ctx: Any) -> PluginInstance:
            if self.failures:
                self.failures -= 1
                raise ValueError("plugin down")
            return PluginInstance()

    b = Agent(
        name="b", model=ScriptedProvider([text("from b")]), plugins=[_FlakyPlugin()]
    )
    a = Agent(
        name="a",
        model=ScriptedProvider([call("transfer_to_b", {})]),
        handoffs=[b],
    )
    cp = InMemoryCheckpointer()
    with pytest.raises(ValueError, match="plugin down"):
        await Runner.run(a, "go", checkpoint=CheckpointOptions(cp, "h4"))
    snap = await cp.load("h4")
    assert snap is not None and snap.agent_name == "a" and snap.pending_handoff == "b"

    result = await Runner.run(
        a, [], checkpoint=CheckpointOptions(cp, "h4", if_run_exists="resume_only")
    )
    assert result.output == "from b"
    assert result.final_agent.name == "b"


async def test_resume_retries_a_handoff_whose_target_prompt_failed_to_render() -> None:
    # Later failure point: the target activated, then its dynamic instructions
    # raised while the switch rendered the new system prompt. The activation
    # is rolled back so the snapshot still says "a, transfer to b pending".
    attempts = 0

    def instructions(ctx: Any) -> str:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ValueError("prompt down")
        return "B-BASE"

    b = Agent(
        name="b", instructions=instructions, model=ScriptedProvider([text("from b")])
    )
    a = Agent(
        name="a", model=ScriptedProvider([call("transfer_to_b", {})]), handoffs=[b]
    )
    cp = InMemoryCheckpointer()
    with pytest.raises(ValueError, match="prompt down"):
        await Runner.run(a, "go", checkpoint=CheckpointOptions(cp, "h4b"))
    snap = await cp.load("h4b")
    assert snap is not None and snap.agent_name == "a" and snap.pending_handoff == "b"

    result = await Runner.run(
        a, [], checkpoint=CheckpointOptions(cp, "h4b", if_run_exists="resume_only")
    )
    assert result.output == "from b"
    assert result.final_agent.name == "b"


async def test_resume_rejects_a_pending_handoff_target_outside_the_graph() -> None:
    from lovia.checkpointer import RunHead

    cp = InMemoryCheckpointer()
    await cp.append(
        "h5",
        [InputEntry(role="user", content="go")],
        RunHead(
            agent_name="a",
            usage=Usage(),
            turns=1,
            status="interrupted",
            pending_handoff="ghost",
        ),
    )
    a = Agent(name="a", model=ScriptedProvider([]))
    with pytest.raises(UserError, match="ghost"):
        await Runner.run(
            a, [], checkpoint=CheckpointOptions(cp, "h5", if_run_exists="resume_only")
        )


async def test_resume_rejects_distinct_agents_sharing_a_name() -> None:
    # Two branches each end in a different agent called "worker": the
    # snapshot's name alone can't say which one to continue as.
    from lovia.checkpointer import RunHead

    left = Agent(
        name="sales", handoffs=[Agent(name="worker", model=ScriptedProvider([]))]
    )
    right = Agent(
        name="support", handoffs=[Agent(name="worker", model=ScriptedProvider([]))]
    )
    entry = Agent(name="triage", model=ScriptedProvider([]), handoffs=[left, right])
    cp = InMemoryCheckpointer()
    await cp.append(
        "h6",
        [InputEntry(role="user", content="go")],
        RunHead(agent_name="worker", usage=Usage(), turns=1, status="interrupted"),
    )
    with pytest.raises(UserError, match="'worker'"):
        await Runner.run(
            entry,
            [],
            checkpoint=CheckpointOptions(cp, "h6", if_run_exists="resume_only"),
        )


# ---------------------------------------------------------------------------
# extra_instructions is run-scoped and carries across a handoff
# ---------------------------------------------------------------------------


async def test_extra_instructions_persist_across_handoff() -> None:
    specialist = Agent(
        name="Specialist",
        instructions="SPECIALIST-BASE",
        model=ScriptedProvider([text("ok")]),
    )
    triage = Agent(
        name="Triage",
        instructions="TRIAGE-BASE",
        model=ScriptedProvider(
            [call("transfer_to_specialist", {"reason": "x"}, call_id="t1")]
        ),
        handoffs=[specialist],
    )

    await Runner.run(triage, "go", extra_instructions="RUN-ADDENDUM")

    # The specialist's first model call must see a system prompt carrying both
    # its own instructions and the run-level addendum (not just the triage's).
    system_msg = specialist.model.calls[0][0]  # type: ignore[attr-defined]
    assert system_msg.role == "system"
    assert "SPECIALIST-BASE" in system_msg.content
    assert "RUN-ADDENDUM" in system_msg.content


# ---------------------------------------------------------------------------
# A completed multi-hop handoff run replays as the deepest agent
# ---------------------------------------------------------------------------


async def test_completed_multi_hop_handoff_replays_as_deepest_agent() -> None:
    third = Agent(name="Third", model=ScriptedProvider([text("done by third")]))
    second = Agent(
        name="Second",
        model=ScriptedProvider(
            [call("transfer_to_third", {"reason": "x"}, call_id="h2")]
        ),
        handoffs=[third],
    )
    first = Agent(
        name="First",
        model=ScriptedProvider(
            [call("transfer_to_second", {"reason": "x"}, call_id="h1")]
        ),
        handoffs=[second],
    )
    cp = InMemoryCheckpointer()

    result = await Runner.run(first, "go", checkpoint=CheckpointOptions(cp, "multi"))
    assert result.output == "done by third"
    assert result.final_agent.name == "Third"

    snap = await cp.load("multi")
    assert snap is not None
    assert snap.status == "completed"
    assert snap.agent_name == "Third"

    # Replaying the completed run resolves the deepest agent (First→Second→Third)
    # from the entry agent's handoff graph for final_agent and output coercion —
    # without touching the (already-exhausted) providers.
    replay = await Runner.run(
        first,
        "ignored",
        checkpoint=CheckpointOptions(cp, "multi", if_run_exists="resume"),
    )
    assert replay.output == "done by third"
    assert replay.final_agent.name == "Third"


async def test_non_object_tool_arguments_rejected_and_normalized() -> None:
    """Valid JSON that is not an object ("[1,2]") must be rejected before
    execution and its stored entry normalized — replayed verbatim it 400s
    providers whose wire unpacks arguments into an object (Anthropic's
    ``tool_use.input``), poisoning every later turn."""
    array_call = AssistantTurn(
        content=None,
        tool_calls=[ToolCall(id="c1", name="add", arguments="[1,2]")],
        usage=Usage(input_tokens=1, output_tokens=1),
    )
    provider = ScriptedProvider([array_call, text("let me retry")])
    agent = Agent(name="t", model=provider, tools=[add])

    result = await Runner.run(agent, "go")

    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "expected a JSON object" in tool_msg.content
    assert result.output == "let me retry"
    # The stored call entry was normalized to a wire-safe object, so the
    # retry request (and any later Anthropic replay) carries an object.
    entry = next(e for e in result.entries if isinstance(e, ToolCallEntry))
    assert json.loads(entry.arguments) == {"_raw": "[1,2]"}


# ---------------------------------------------------------------------------
# Runtime review: checkpoint normalization, activation memo, sub-run usage
# ---------------------------------------------------------------------------


async def test_resume_normalizes_malformed_args_persisted_before_rejection() -> None:
    """The checkpoint persists a turn's entries before the tool phase rejects
    a malformed call, so the snapshot keeps the original bytes even though the
    live transcript was normalized. The load boundary must re-normalize —
    otherwise every request after a resume replays invalid JSON verbatim."""
    from lovia.stores import InMemoryCheckpointer

    cp = InMemoryCheckpointer()
    malformed = AssistantTurn(
        content=None,
        tool_calls=[ToolCall(id="c1", name="add", arguments='{"a": 1, ')],
        usage=Usage(input_tokens=1, output_tokens=1),
    )
    provider = ScriptedProvider([malformed])
    agent = Agent(name="t", model=provider, tools=[add])
    with pytest.raises(Exception):  # MaxTurnsExceeded -> interrupted snapshot
        await Runner.run(
            agent, "go", max_turns=1, checkpoint=CheckpointOptions(cp, "r1")
        )
    snap = await cp.load("r1")
    stored = [e for e in snap.entries if isinstance(e, ToolCallEntry)][0]
    assert stored.arguments == '{"a": 1, '  # the poison is really in the store

    resumed_provider = ScriptedProvider([text("done")])
    agent2 = Agent(name="t", model=resumed_provider, tools=[add])
    result = await Runner.run(
        agent2, "ignored", max_turns=3, checkpoint=CheckpointOptions(cp, "r1")
    )
    assert result.output == "done"
    # What the provider was actually sent is wire-safe.
    sent = next(
        m for m in resumed_provider.calls[0] if m.role == "assistant" and m.tool_calls
    )
    assert json.loads(sent.tool_calls[0].arguments) == {"_raw": '{"a": 1, '}


async def test_handoff_reuses_activation_for_a_previously_active_agent() -> None:
    """A -> B -> A must not re-run A's plugin setup (or re-open its
    connections): activation is once per agent per run."""
    from lovia.plugins import PluginInstance

    setups: list[str] = []

    class CountingPlugin:
        def __init__(self, tag: str) -> None:
            self.name = f"counter-{tag}"
            self.tag = tag

        async def setup(self, ctx: Any) -> PluginInstance:
            setups.append(self.tag)
            return PluginInstance()

    provider_b = ScriptedProvider([call("transfer_to_a", {})])
    provider_a = ScriptedProvider([call("transfer_to_b", {}), text("done")])
    b = Agent(name="b", model=provider_b, plugins=[CountingPlugin("b")])
    a = Agent(name="a", model=provider_a, plugins=[CountingPlugin("a")], handoffs=[b])
    b.handoffs = [a]

    result = await Runner.run(a, "go")
    assert result.output == "done"
    assert sorted(setups) == ["a", "b"]  # one activation per agent, not per hop


async def test_plugin_setup_sees_the_agent_being_activated() -> None:
    """setup(ctx) gets the live run context with the activating agent already
    mirrored in — on a handoff too, before RunState.activate swaps it in."""
    from lovia import InMemorySession
    from lovia.plugins import PluginInstance

    seen: list[tuple[str, str | None]] = []

    class Recorder:
        def __init__(self, tag: str) -> None:
            self.name = f"rec-{tag}"

        async def setup(self, ctx: Any) -> PluginInstance:
            seen.append((ctx.agent.name, ctx.session_id))
            return PluginInstance()

    b = Agent(name="b", model=ScriptedProvider([text("done")]), plugins=[Recorder("b")])
    a = Agent(
        name="a",
        model=ScriptedProvider([call("transfer_to_b", {})]),
        plugins=[Recorder("a")],
        handoffs=[b],
    )
    await Runner.run(a, "go", session=InMemorySession(), session_id="s1")
    assert seen == [("a", "s1"), ("b", "s1")]


async def test_failed_handoff_activation_restores_the_context_agent() -> None:
    # The target's setup saw itself mirrored onto the context; the rollback
    # must put the handing-off agent back before terminal hooks observe it.
    from lovia import AgentHooks, events
    from lovia.plugins import PluginInstance

    observed: list[str] = []
    hooks = AgentHooks()

    @hooks.on(events.RunFailed)
    async def _failed(ev: events.RunFailed, ctx: Any) -> None:
        observed.append(ctx.agent.name)

    class _Broken:
        name = "broken"

        async def setup(self, ctx: Any) -> PluginInstance:
            assert ctx.agent.name == "b"
            raise ValueError("plugin down")

    b = Agent(name="b", model=ScriptedProvider([]), plugins=[_Broken()])
    a = Agent(
        name="a",
        model=ScriptedProvider([call("transfer_to_b", {})]),
        handoffs=[b],
        hooks=hooks,
    )
    with pytest.raises(ValueError, match="plugin down"):
        await Runner.run(a, "go")
    assert observed == ["a"]


async def test_failed_subrun_usage_folds_into_parent() -> None:
    """A sub-run that trips its own budget still spent real tokens; the
    parent's books must include them."""
    from lovia.handoff import agent_as_tool
    from lovia.reliability import RunBudget

    sub_provider = ScriptedProvider(
        [
            AssistantTurn(
                content=None,
                tool_calls=[ToolCall(id="s1", name="nope", arguments="{}")],
                usage=Usage(input_tokens=400, output_tokens=100),
            ),
        ]
    )
    sub = Agent(name="sub", model=sub_provider)
    sub_tool = agent_as_tool(sub, budget=RunBudget(max_total_tokens=450))

    parent_provider = ScriptedProvider(
        [call(sub_tool.name, {"input": "hi"}), text("done")]
    )
    parent = Agent(name="p", model=parent_provider, tools=[sub_tool])
    result = await Runner.run(parent, "go")
    assert result.output == "done"
    assert result.usage.total_tokens >= 500  # the sub-run's spend is on the books


async def test_replay_folds_usage_into_parent_accumulator() -> None:
    from lovia.stores import InMemoryCheckpointer

    cp = InMemoryCheckpointer()
    provider = ScriptedProvider([text("done")])
    agent = Agent(name="t", model=provider)
    await Runner.run(agent, "go", checkpoint=CheckpointOptions(cp, "r1"))

    parent_usage = Usage()
    result = await Runner.run(
        agent,
        "ignored",
        checkpoint=CheckpointOptions(cp, "r1"),
        _parent_usage=parent_usage,
    )
    assert parent_usage.total_tokens == result.usage.total_tokens > 0


async def test_parent_usage_settled_once_when_completion_save_fails() -> None:
    # The success path folded the sub-run's usage into the parent, then the
    # checkpoint completion failed and the failure path folded it again.
    from lovia.checkpointer import RunHead
    from lovia.transcript import TranscriptEntry

    class _FailsOnComplete(InMemoryCheckpointer):
        async def append(
            self, run_id: str, entries: list[TranscriptEntry], head: RunHead
        ) -> None:
            if head.status == "completed":
                raise ConnectionError("store down")
            await super().append(run_id, entries, head)

    provider = ScriptedProvider([text("done")])  # 1 in + 1 out token
    agent = Agent(name="t", model=provider)
    parent_usage = Usage()
    with pytest.raises(ConnectionError):
        await Runner.run(
            agent,
            "go",
            checkpoint=CheckpointOptions(_FailsOnComplete(), "r1"),
            _parent_usage=parent_usage,
        )
    assert parent_usage.total_tokens == 2


async def test_bootstrap_failure_ends_the_stream_with_run_failed() -> None:
    # Plugin setup runs before the loop's failure handling; the handle must
    # still honor the terminal-event contract for consumers that only watch
    # the stream.
    from lovia import events
    from lovia.plugins.base import PluginInstance

    class _BrokenPlugin:
        name = "broken"

        async def setup(self, ctx: Any) -> PluginInstance:
            raise ValueError("setup exploded")

    agent = Agent(name="t", model=ScriptedProvider([]), plugins=[_BrokenPlugin()])
    handle = Runner.stream(agent, "go")
    seen = [ev async for ev in handle]
    assert len(seen) == 1 and isinstance(seen[0], events.RunFailed)
    assert isinstance(seen[0].error, ValueError)
    with pytest.raises(ValueError, match="setup exploded"):
        await handle.result()


async def test_resume_drains_pending_handoff_call() -> None:
    """A snapshot interrupted between persisting a handoff call and executing
    it: the resume drain must execute the transfer and continue as the target."""
    from lovia.checkpointer import RunHead
    from lovia.stores import InMemoryCheckpointer
    from lovia.transcript import InputEntry

    target_provider = ScriptedProvider([text("from-target")])
    target = Agent(name="target", model=target_provider)
    entry_provider = ScriptedProvider([])  # never called on resume
    entry = Agent(name="entry", model=entry_provider, handoffs=[target])

    cp = InMemoryCheckpointer()
    await cp.append(
        "r1",
        [
            InputEntry(role="user", content="go"),
            ToolCallEntry(call_id="h1", name="transfer_to_target", arguments="{}"),
        ],
        RunHead(agent_name="entry", usage=Usage(), turns=1, status="interrupted"),
    )

    result = await Runner.run(entry, "ignored", checkpoint=CheckpointOptions(cp, "r1"))
    assert result.output == "from-target"
    assert result.final_agent.name == "target"


async def test_explicit_tool_shadows_context_policy_recall() -> None:
    """An explicit tool named recall_tool_result wins over the policy's; the
    conflict is a debug-level skip, not an error."""
    from lovia.context import Compaction

    @tool
    def recall_tool_result(ref: str) -> str:
        return f"explicit:{ref}"

    provider = ScriptedProvider(
        [call("recall_tool_result", {"ref": "x"}), text("done")]
    )
    agent = Agent(name="t", model=provider, tools=[recall_tool_result])
    result = await Runner.run(
        agent, "go", context_policy=Compaction(context_window=100_000)
    )
    assert result.output == "done"
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert tool_msg.content == "explicit:x"
