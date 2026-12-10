"""Tests for the flat tool policies (``retries`` / ``timeout`` / ``wrap`` /
``result_renderer``) and RunContext annotation-based injection."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import BaseModel

from lovia import Agent, RunContext, Runner, UserError, tool
from lovia.tools import output_limit
from lovia.tools.base import result_to_text
from lovia.tools.base import render_tool_result, run_tool, truncate_tool_output

from ..scripted_provider import ScriptedProvider, batch, call, text


@pytest.mark.asyncio
async def test_tool_policies_compose_in_order() -> None:
    seen: dict[str, Any] = {}

    async def normalize(invoke, args, ctx):
        return await invoke({"city": args["city"].lower()}, ctx)

    async def tag(invoke, args, ctx):
        return f"tag:{await invoke(args, ctx)}"

    @tool(policies=[tag, normalize])
    async def weather(city: str) -> str:
        seen["city"] = city
        return f"sunny in {city}"

    provider = ScriptedProvider([call("weather", {"city": "PARIS"}), text("done")])
    agent = Agent(name="a", model=provider, tools=[weather])
    result = await Runner.run(agent, "hi")

    assert seen["city"] == "paris"
    last_tool = next(m for m in reversed(result.messages) if m.role == "tool")
    assert last_tool.content == "tag:sunny in paris"


@pytest.mark.asyncio
async def test_retries_then_success() -> None:
    attempts = {"n": 0}

    @tool(retries=2)
    async def flaky() -> str:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise RuntimeError("nope")
        return "ok"

    provider = ScriptedProvider([call("flaky", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[flaky])
    result = await Runner.run(agent, "go")
    assert attempts["n"] == 3
    last_tool = next(m for m in reversed(result.messages) if m.role == "tool")
    assert last_tool.content == "ok"


@pytest.mark.asyncio
async def test_retries_receive_fresh_top_level_args() -> None:
    seen: list[dict[str, Any]] = []
    attempts = {"n": 0}

    async def mutate(invoke, args, ctx):
        seen.append(dict(args))
        args["value"] = "mutated"
        return await invoke(args, ctx)

    @tool(retries=1, policies=[mutate])
    async def flaky(value: str) -> str:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("try again")
        return value

    ctx = RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    assert await run_tool(flaky, {"value": "original"}, ctx) == "mutated"
    assert seen == [{"value": "original"}, {"value": "original"}]


@pytest.mark.asyncio
async def test_run_tool_does_not_retry_run_control_signals() -> None:
    # RunCancelled / BudgetExceeded are run-control signals: the condition
    # won't clear on its own, so retrying only delays termination.
    from lovia.exceptions import BudgetExceeded, RunCancelled

    attempts = {"cancelled": 0, "budget": 0}

    @tool(retries=2)
    async def cancelled_tool() -> str:
        attempts["cancelled"] += 1
        raise RunCancelled("stop now")

    @tool(retries=2)
    async def over_budget_tool() -> str:
        attempts["budget"] += 1
        raise BudgetExceeded("out of tokens")

    ctx = RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    with pytest.raises(RunCancelled):
        await run_tool(cancelled_tool, {}, ctx)
    with pytest.raises(BudgetExceeded):
        await run_tool(over_budget_tool, {}, ctx)
    assert attempts == {"cancelled": 1, "budget": 1}  # single attempt each


@pytest.mark.asyncio
async def test_invalid_arguments_are_not_retried() -> None:
    # Bad arguments are deterministic: retrying re-validates the same args and
    # burns backoff sleeps before the model gets the message it needs.
    from lovia.exceptions import InvalidToolArguments

    attempts = {"n": 0}

    async def probe(invoke, args, ctx):
        attempts["n"] += 1
        return await invoke(args, ctx)

    @tool(retries=3, policies=[probe])
    async def needs_int(count: int) -> str:
        return str(count)

    ctx = RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    with pytest.raises(InvalidToolArguments, match="count"):
        await run_tool(needs_int, {"count": {"not": "an int"}}, ctx)
    assert attempts["n"] == 1


@pytest.mark.asyncio
async def test_invalid_arguments_message_reaches_model() -> None:
    @tool
    async def needs_int(count: int) -> str:
        return str(count)

    provider = ScriptedProvider(
        [call("needs_int", {"count": "not-an-int"}), text("done")]
    )
    agent = Agent(name="a", model=provider, tools=[needs_int])
    result = await Runner.run(agent, "go")
    last_tool = next(m for m in reversed(result.messages) if m.role == "tool")
    # The model sees which argument failed and why — without pydantic doc URLs.
    assert "Tool error" in last_tool.content
    assert "count" in last_tool.content
    assert "integer" in last_tool.content
    assert "https://errors.pydantic.dev" not in last_tool.content


@pytest.mark.asyncio
async def test_invalid_arguments_name_misnamed_keys() -> None:
    # A misnamed argument must not read as merely "missing", or the model
    # resends the same call: the error names the stray keys and the real ones.
    from lovia.exceptions import InvalidToolArguments

    @tool
    async def edit(path: str, old: str, new: str) -> str:
        return path

    ctx = RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    with pytest.raises(InvalidToolArguments) as info:
        await edit.invoke({"path": "a", "old_text": "x", "new_text": "y"}, ctx)
    assert str(info.value) == (
        "Invalid arguments for tool 'edit': old: Field required; "
        "new: Field required; unexpected arguments: old_text, new_text "
        "(parameters: path, old, new)"
    )


@pytest.mark.asyncio
async def test_retries_exhausted_surfaces_as_tool_error() -> None:
    @tool(retries=1)
    async def always_fail() -> str:
        raise RuntimeError("boom")

    provider = ScriptedProvider([call("always_fail", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[always_fail])
    result = await Runner.run(agent, "go")
    last_tool = next(m for m in reversed(result.messages) if m.role == "tool")
    assert "Tool error" in last_tool.content and "boom" in last_tool.content


@pytest.mark.asyncio
async def test_policy_can_short_circuit_without_invoking() -> None:
    calls = {"n": 0}

    async def cache(invoke, args, ctx):
        return "cached"  # never calls invoke

    @tool(policies=[cache])
    async def expensive() -> str:
        calls["n"] += 1
        return "fresh"

    ctx = RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    assert await run_tool(expensive, {}, ctx) == "cached"
    assert calls["n"] == 0


@pytest.mark.asyncio
async def test_timeout_applies_per_attempt_with_retries() -> None:
    # The timeout is per attempt, not for the whole retry loop: a first
    # attempt that times out still leaves the retry a full budget.
    attempts = {"n": 0}

    @tool(timeout=0.05, retries=1)
    async def slow_then_fast() -> str:
        attempts["n"] += 1
        if attempts["n"] == 1:
            await asyncio.sleep(1.0)
        return "ok"

    ctx = RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    assert await run_tool(slow_then_fast, {}, ctx) == "ok"
    assert attempts["n"] == 2


@pytest.mark.asyncio
async def test_timeout_triggers_tool_error() -> None:
    @tool(timeout=0.05)
    async def slow() -> str:
        await asyncio.sleep(0.5)
        return "never"

    provider = ScriptedProvider([call("slow", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[slow])
    result = await Runner.run(agent, "go")
    last_tool = next(m for m in reversed(result.messages) if m.role == "tool")
    assert "Tool error" in last_tool.content


@pytest.mark.asyncio
async def test_result_renderer_controls_string_sent_to_model() -> None:
    @tool(result_renderer=lambda r, ctx: f"<{r['n']}>")
    async def make_obj() -> dict[str, int]:
        return {"n": 42}

    provider = ScriptedProvider([call("make_obj", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[make_obj])
    result = await Runner.run(agent, "go")
    last_tool = next(m for m in reversed(result.messages) if m.role == "tool")
    assert last_tool.content == "<42>"


@pytest.mark.asyncio
async def test_tool_error_bypasses_custom_renderer() -> None:
    # Renderers format a tool's return value; a raised error must reach the
    # model as the runner's "Tool error: ..." string. Before, the error string
    # was routed through the renderer, so a success-shape renderer crashed and
    # masked the real cause behind "result rendering failed".
    @tool(result_renderer=lambda r, ctx: f"<{r['n']}>")
    async def broken() -> dict[str, int]:
        raise ValueError("db unreachable")

    provider = ScriptedProvider([call("broken", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[broken])
    result = await Runner.run(agent, "go")
    last_tool = next(m for m in reversed(result.messages) if m.role == "tool")
    assert last_tool.content == "Tool error: db unreachable"


@pytest.mark.asyncio
async def test_message_less_tool_error_still_names_the_failure() -> None:
    # Some libraries raise with no message at all (httpx/primp do it for a
    # dropped connection). "Tool error: " alone tells the model nothing, so
    # the class name stands in.
    class ConnectError(Exception):
        pass

    @tool
    async def broken() -> str:
        raise ConnectError()

    provider = ScriptedProvider([call("broken", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[broken])
    result = await Runner.run(agent, "go")
    last_tool = next(m for m in reversed(result.messages) if m.role == "tool")
    assert last_tool.content == "Tool error: ConnectError"


@pytest.mark.asyncio
async def test_tool_error_bypasses_agent_level_renderer() -> None:
    seen: list[Any] = []

    def agent_renderer(r: Any, ctx: Any) -> str:
        seen.append(r)
        return f"[{r}]"

    @tool
    async def broken() -> str:
        raise ValueError("boom")

    provider = ScriptedProvider([call("broken", {}), text("done")])
    agent = Agent(
        name="a", model=provider, tools=[broken], tool_result_renderer=agent_renderer
    )
    result = await Runner.run(agent, "go")
    last_tool = next(m for m in reversed(result.messages) if m.role == "tool")
    assert last_tool.content == "Tool error: boom"
    assert seen == []  # the renderer never saw the error string


@pytest.mark.asyncio
async def test_result_renderer_non_string_result_uses_default_rendering() -> None:
    @tool(result_renderer=lambda r, ctx: {"wrapped": r})
    async def make_obj() -> dict[str, int]:
        return {"n": 42}

    ctx = RunContext(deps=None, entries=[], agent=None)  # type: ignore[arg-type]
    rendered = await render_tool_result(make_obj, {"n": 42}, ctx)
    assert json.loads(rendered) == {"wrapped": {"n": 42}}


@pytest.mark.asyncio
async def test_agent_default_tool_retries_apply_when_tool_unset() -> None:
    attempts = {"n": 0}

    @tool  # retries unset → inherit from agent default
    async def flaky() -> str:
        attempts["n"] += 1
        if attempts["n"] < 2:
            raise RuntimeError("nope")
        return "ok"

    provider = ScriptedProvider([call("flaky", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[flaky], default_tool_retries=1)
    await Runner.run(agent, "go")
    assert attempts["n"] == 2


def test_result_to_text_handles_common_python_values() -> None:
    class Color(Enum):
        RED = "red"

    @dataclass
    class Payload:
        when: datetime
        tags: tuple[str, ...]

    class Profile(BaseModel):
        created: datetime
        home: Path

    rendered = result_to_text(
        {
            Color.RED: {
                "payload": Payload(datetime(2026, 6, 10, 12, 30), ("a", "b")),
                "profile": Profile(
                    created=datetime(2026, 6, 10, 12, 31),
                    home=Path("/tmp/lovia"),
                ),
                "day": date(2026, 6, 10),
                "amount": Decimal("12.50"),
                "id": UUID("12345678-1234-5678-1234-567812345678"),
                "blob": b"hello",
            }
        }
    )

    assert json.loads(rendered) == {
        "red": {
            "payload": {"when": "2026-06-10T12:30:00", "tags": ["a", "b"]},
            "profile": {
                "created": "2026-06-10T12:31:00",
                "home": "/tmp/lovia",
            },
            "day": "2026-06-10",
            "amount": "12.50",
            "id": "12345678-1234-5678-1234-567812345678",
            "blob": "hello",
        }
    }


def test_result_to_text_fallbacks() -> None:
    # Sets become lists (element order not guaranteed).
    assert sorted(json.loads(result_to_text({2, 1}))) == [1, 2]
    # A leaf json.dumps can't handle falls back to str() of the converted tree
    # rather than raising into the runner.
    rendered = result_to_text({"obj": object()})
    assert isinstance(rendered, str) and "object object" in rendered


def test_clip_text_variants() -> None:
    from lovia.workspace.local import clip_text

    text_in = "H" * 80 + "T" * 20
    # Within the limit: untouched, not flagged.
    assert clip_text(text_in, 100) == (text_in, False)
    # Head-only mode keeps the first `limit` chars plus an explicit notice.
    out, truncated = clip_text(text_in, 10)
    assert truncated and out.startswith("H" * 10)
    assert "showing 10 of 100 chars" in out
    assert (
        "try a smaller range" in clip_text(text_in, 10, hint="try a smaller range")[0]
    )
    # keep_tail mode preserves both ends around the notice.
    out, truncated = clip_text(text_in, 10, keep_tail=True)
    assert truncated and out.startswith("H" * 5) and out.endswith("T" * 5)
    # Degenerate limit: only the notice survives.
    out, truncated = clip_text(text_in, 0)
    assert truncated and "showing 0 of 100 chars" in out


# ---- RunContext annotation injection (carried over from Phase 1) ----


@dataclass
class _Deps:
    user_id: int


@pytest.mark.asyncio
async def test_run_context_injected_by_annotation() -> None:
    seen: dict[str, Any] = {}

    @tool
    async def whoami(ctx: RunContext[_Deps]) -> str:
        seen["user_id"] = ctx.deps.user_id if ctx.deps else None
        return "ok"

    provider = ScriptedProvider([call("whoami", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[whoami])
    await Runner.run(agent, "hi", deps=_Deps(user_id=42))
    assert seen["user_id"] == 42


def test_tool_rejects_multiple_run_context_parameters() -> None:
    async def bad(ctx1: RunContext[_Deps], ctx2: RunContext[_Deps]) -> str:
        return "bad"

    with pytest.raises(UserError, match="at most one RunContext"):
        tool(bad)


def test_tool_respects_explicit_empty_description() -> None:
    @tool(description="")
    async def documented() -> str:
        """This docstring should not be used."""
        return "ok"

    assert documented.description == ""


@pytest.mark.asyncio
async def test_param_named_ctx_without_annotation_is_a_regular_arg() -> None:
    """Bare ``ctx: str`` (no RunContext annotation) is a normal LLM-supplied arg."""

    captured: dict[str, Any] = {}

    @tool
    async def echo(ctx: str) -> str:
        captured["ctx"] = ctx
        return ctx

    provider = ScriptedProvider([call("echo", {"ctx": "hello"}), text("done")])
    agent = Agent(name="a", model=provider, tools=[echo])
    await Runner.run(agent, "hi")
    assert captured["ctx"] == "hello"


# ---------------------------------------------------------------------------
# Tool-output caps (memory bound at the transcript boundary)
# ---------------------------------------------------------------------------


def test_truncate_tool_output_helper() -> None:
    assert truncate_tool_output("short", 100) == "short"
    text_in = "H" * 8_000 + "T" * 2_000
    out = truncate_tool_output(text_in, 1_000)
    assert out.startswith("H" * 800)
    assert out.endswith("T" * 200)
    assert "truncated: kept 1,000 of 10,000 chars" in out
    assert len(out) < 1_200  # limit plus the marker


async def test_agent_level_output_cap_truncates_and_drops_raw() -> None:
    from lovia.transcript import ToolResultEntry

    @tool
    def big() -> str:
        """Return a huge payload."""
        return "x" * 50_000

    provider = ScriptedProvider([call("big", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[big], max_tool_output_chars=2_000)
    result = await Runner.run(agent, "go")

    entry = next(e for e in result.entries if isinstance(e, ToolResultEntry))
    assert len(entry.output) < 2_200
    assert "truncated" in entry.output
    assert entry.raw is None  # the giant raw value is not retained
    # The model saw the truncated version too.
    tool_msg = next(m for m in provider.calls[1] if m.role == "tool")
    assert "truncated" in tool_msg.content


async def test_per_tool_cap_overrides_agent_default() -> None:
    from lovia.transcript import ToolResultEntry

    @tool(max_output_chars=500)
    def big() -> str:
        """Return a huge payload."""
        return "y" * 50_000

    provider = ScriptedProvider([call("big", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[big], max_tool_output_chars=100_000)
    result = await Runner.run(agent, "go")
    entry = next(e for e in result.entries if isinstance(e, ToolResultEntry))
    assert len(entry.output) < 700


async def test_output_under_default_cap_keeps_full_output_and_raw() -> None:
    from lovia.transcript import ToolResultEntry

    @tool
    def big() -> dict:
        """Return a structured payload."""
        return {"data": "z" * 10_000}

    provider = ScriptedProvider([call("big", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[big])
    result = await Runner.run(agent, "go")
    entry = next(e for e in result.entries if isinstance(e, ToolResultEntry))
    assert "z" * 10_000 in entry.output
    assert entry.raw == {"data": "z" * 10_000}


async def test_default_cap_truncates_runaway_output() -> None:
    # The 200K default is a tripwire for pathological payloads that would
    # otherwise bloat every checkpoint and session write.
    from lovia.transcript import ToolResultEntry

    @tool
    def runaway() -> str:
        """Return a pathological payload."""
        return "z" * 250_000

    provider = ScriptedProvider([call("runaway", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[runaway])
    result = await Runner.run(agent, "go")
    entry = next(e for e in result.entries if isinstance(e, ToolResultEntry))
    assert len(entry.output) < 250_000
    assert "tool output truncated" in entry.output


async def test_cap_none_opts_out_of_the_default() -> None:
    from lovia.transcript import ToolResultEntry

    @tool
    def runaway() -> str:
        """Return a pathological payload."""
        return "z" * 250_000

    provider = ScriptedProvider([call("runaway", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[runaway], max_tool_output_chars=None)
    result = await Runner.run(agent, "go")
    entry = next(e for e in result.entries if isinstance(e, ToolResultEntry))
    assert "z" * 250_000 in entry.output  # stored in full


async def test_large_output_drops_raw_even_under_cap() -> None:
    # raw mirrors the output, so retaining it for a large result doubles run
    # memory and every checkpoint/session serialization; the output itself
    # stays untouched (well under the default cap).
    from lovia.transcript import ToolResultEntry

    @tool
    def big() -> dict:
        """Return a huge structured payload."""
        return {"data": "z" * 30_000}

    provider = ScriptedProvider([call("big", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[big])
    result = await Runner.run(agent, "go")
    entry = next(e for e in result.entries if isinstance(e, ToolResultEntry))
    assert "z" * 30_000 in entry.output  # not truncated
    assert entry.raw is None  # but the mirrored object tree is not retained


async def test_small_output_not_touched_by_cap() -> None:
    from lovia.transcript import ToolResultEntry

    @tool
    def small() -> str:
        """Return a small payload."""
        return "tiny result"

    provider = ScriptedProvider([call("small", {}), text("done")])
    agent = Agent(name="a", model=provider, tools=[small], max_tool_output_chars=2_000)
    result = await Runner.run(agent, "go")
    entry = next(e for e in result.entries if isinstance(e, ToolResultEntry))
    assert entry.output == "tiny result"
    assert entry.raw == "tiny result"


async def test_output_limit_is_the_running_calls_cap() -> None:
    seen: dict[str, int | None] = {}

    @tool(max_output_chars=500)
    async def own() -> str:
        """Own cap."""
        seen["own"] = output_limit()
        return "ok"

    @tool
    def inherits() -> str:
        """Agent's cap; a sync tool runs in a worker thread."""
        seen["inherits"] = output_limit()
        return "ok"

    @tool
    async def uncapped() -> str:
        """No cap."""
        seen["uncapped"] = output_limit()
        return "ok"

    def render(result: object, ctx: object) -> str:
        seen["renderer"] = output_limit()  # part of the call too
        return str(result)

    @tool(max_output_chars=700, result_renderer=render)
    async def rendered() -> int:
        """Rendered by its own renderer."""
        return 1

    assert output_limit() is None
    capped = Agent(
        name="a",
        model=ScriptedProvider(
            [call("own", {}), call("inherits", {}), call("rendered", {}), text("done")]
        ),
        tools=[own, inherits, rendered],
        max_tool_output_chars=2_000,
    )
    await Runner.run(capped, "go")
    free = Agent(
        name="b",
        model=ScriptedProvider([call("uncapped", {}), text("done")]),
        tools=[uncapped],
        max_tool_output_chars=None,
    )
    await Runner.run(free, "go")
    assert seen == {
        "own": 500,
        "inherits": 2_000,
        "renderer": 700,
        "uncapped": None,
    }
    assert output_limit() is None


async def test_output_limit_parallel_calls_each_see_their_own() -> None:
    started: set[str] = set()
    both_started = asyncio.Event()
    seen: dict[str, int | None] = {}

    async def overlap(name: str) -> None:
        started.add(name)
        if len(started) == 2:
            both_started.set()
        await both_started.wait()
        seen[name] = output_limit()

    @tool(max_output_chars=111)
    async def small() -> str:
        """Small cap."""
        await overlap("small")
        return "ok"

    @tool(max_output_chars=222)
    async def large() -> str:
        """Large cap."""
        await overlap("large")
        return "ok"

    provider = ScriptedProvider([batch(("small", {}), ("large", {})), text("done")])
    agent = Agent(name="a", model=provider, tools=[small, large])
    await asyncio.wait_for(Runner.run(agent, "go"), timeout=5)
    assert seen == {"small": 111, "large": 222}


async def test_output_limit_restored_after_a_nested_run() -> None:
    seen: dict[str, int | None] = {}

    # Serial, so the sub-run's call runs in outer's own context, not a task.
    @tool(max_output_chars=300, parallel=False)
    async def inner() -> str:
        """Inner tool."""
        seen["inner"] = output_limit()
        return "ok"

    sub = Agent(
        name="sub",
        model=ScriptedProvider([call("inner", {}), text("sub done")]),
        tools=[inner],
    )

    @tool(max_output_chars=900)
    async def outer() -> str:
        """Runs a sub-agent in the foreground."""
        seen["before"] = output_limit()
        await Runner.run(sub, "go")
        seen["after"] = output_limit()
        return "ok"

    provider = ScriptedProvider([call("outer", {}), text("done")])
    await Runner.run(Agent(name="a", model=provider, tools=[outer]), "go")
    assert seen == {"before": 900, "inner": 300, "after": 900}


async def test_output_limit_reset_after_error_timeout_and_retry() -> None:
    # Serial calls run in the stream consumer's context, so a missed reset
    # would show up here between events. Retries share the one call's value.
    attempts: list[int | None] = []

    @tool(parallel=False, retries=1, max_output_chars=50)
    async def flaky() -> str:
        """Fails once, then succeeds."""
        attempts.append(output_limit())
        if len(attempts) == 1:
            raise RuntimeError("transient")
        return "ok"

    @tool(parallel=False)
    async def broken() -> str:
        """Always fails."""
        raise RuntimeError("boom")

    @tool(parallel=False, timeout=0.05)
    async def slow() -> str:
        """Times out."""
        await asyncio.sleep(1)
        return "never"

    provider = ScriptedProvider(
        [call("flaky", {}), call("broken", {}), call("slow", {}), text("done")]
    )
    agent = Agent(name="a", model=provider, tools=[flaky, broken, slow])
    failed = 0
    async for ev in Runner.stream(agent, "go"):
        assert output_limit() is None
        failed += type(ev).__name__ == "ToolCallFailed"
    assert attempts == [50, 50]
    assert failed == 2
