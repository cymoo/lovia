"""Tests for tool guardrails: an agent-wide verdict over any tool call."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from lovia import Agent, CancelToken, RunCancelled, Runner, Verdict, events, tool
from lovia.messages import ToolCall
from lovia.plugins.base import PluginInstance
from lovia.transcript import ToolResultEntry

from .scripted_provider import ScriptedProvider, batch, call, text

RAN: list[str] = []


@tool
async def write_file(path: str, body: dict[str, Any] | None = None) -> str:
    """Write a file."""
    RAN.append(f"write:{path}:{body}")
    return f"wrote {path}"


@tool(permission="ask")
async def deploy(target: str) -> str:
    """Deploy somewhere."""
    RAN.append(f"deploy:{target}")
    return f"deployed to {target}"


@pytest.fixture(autouse=True)
def _reset() -> None:
    RAN.clear()


def _result(entries: list[Any], call_id: str) -> ToolResultEntry:
    return next(
        e for e in entries if isinstance(e, ToolResultEntry) and e.call_id == call_id
    )


def _read_only(c: ToolCall, args: dict[str, Any], ctx: Any) -> Verdict | None:
    if c.name == "write_file":
        return Verdict("deny", "This chat is read-only.")
    return None


@pytest.mark.asyncio
async def test_a_denied_call_does_not_run_and_tells_the_model_why() -> None:
    provider = ScriptedProvider(
        [call("write_file", {"path": "a.txt"}, call_id="c1"), text("ok")]
    )
    agent = Agent(
        name="a", model=provider, tools=[write_file], tool_guardrails=[_read_only]
    )
    result = await Runner.run(agent, "go")
    assert RAN == []
    refused = _result(result.entries, "c1")  # paired: the call never dangles
    assert refused.is_error and "This chat is read-only." in refused.output
    assert result.output == "ok"


@pytest.mark.asyncio
async def test_a_guardrail_is_given_the_calls_name_id_and_arguments() -> None:
    seen: list[tuple[str, str, dict[str, Any]]] = []

    def record(c: ToolCall, args: dict[str, Any], ctx: Any) -> None:
        seen.append((c.name, c.id, args))

    provider = ScriptedProvider(
        [call("write_file", {"path": "a.txt"}, call_id="c1"), text("ok")]
    )
    agent = Agent(
        name="a", model=provider, tools=[write_file], tool_guardrails=[record]
    )
    await Runner.run(agent, "go")
    assert seen == [("write_file", "c1", {"path": "a.txt"})]
    assert RAN == ["write:a.txt:None"]  # no opinion: the call runs


@pytest.mark.asyncio
async def test_ask_goes_through_the_approval_channel_with_its_scopes() -> None:
    def confirm(c: ToolCall, args: dict[str, Any], ctx: Any) -> Verdict:
        return Verdict("ask", "Writes need a look.", ("write:" + args["path"],))

    provider = ScriptedProvider(
        [call("write_file", {"path": "a.txt"}, call_id="c1"), text("ok")]
    )
    agent = Agent(
        name="a", model=provider, tools=[write_file], tool_guardrails=[confirm]
    )
    asked: list[events.ApprovalRequired] = []
    handle = Runner.stream(agent, "go")
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            asked.append(ev)
            ev.approve()
    (request,) = asked
    assert request.reason == "Writes need a look."
    assert request.scopes == ("write:a.txt",)
    assert RAN == ["write:a.txt:None"]


@pytest.mark.asyncio
async def test_a_guardrail_can_tighten_but_not_loosen_a_tools_own_verdict() -> None:
    def all_fine(c: ToolCall, args: dict[str, Any], ctx: Any) -> str:
        return "allow"

    provider = ScriptedProvider(
        [call("deploy", {"target": "prod"}, call_id="c1"), text("ok")]
    )
    agent = Agent(name="a", model=provider, tools=[deploy], tool_guardrails=[all_fine])
    # The tool asks; nobody answers; "allow" from a guardrail changes nothing.
    result = await Runner.run(agent, "go")
    assert RAN == []
    assert _result(result.entries, "c1").is_error


@pytest.mark.asyncio
async def test_a_guardrail_that_breaks_denies() -> None:
    def broken(c: ToolCall, args: dict[str, Any], ctx: Any) -> None:
        raise ValueError("boom")

    def wrong_type(c: ToolCall, args: dict[str, Any], ctx: Any) -> Any:
        return True  # not a decision: a permission never takes a bool

    for guard in (broken, wrong_type):
        RAN.clear()
        provider = ScriptedProvider(
            [call("write_file", {"path": "a.txt"}, call_id="c1"), text("ok")]
        )
        agent = Agent(
            name="a", model=provider, tools=[write_file], tool_guardrails=[guard]
        )
        result = await Runner.run(agent, "go")
        assert RAN == []
        assert "a tool guardrail failed" in _result(result.entries, "c1").output


@pytest.mark.asyncio
async def test_a_verdict_built_wrong_denies_rather_than_asks() -> None:
    # A Verdict refuses a reason that is no text where it is built — inside
    # the guardrail, so the call is denied. Built, it would reach the
    # approval card, or fail in a merge that a recheck reads as "still ask".
    def asks(c: ToolCall, args: dict[str, Any], ctx: Any) -> Verdict:
        return Verdict("ask", "have a look")

    def asks_wrongly(c: ToolCall, args: dict[str, Any], ctx: Any) -> Verdict:
        return Verdict("ask", {"not": "a reason"})  # type: ignore[arg-type]

    provider = ScriptedProvider(
        [call("write_file", {"path": "a.txt"}, call_id="c1"), text("ok")]
    )
    agent = Agent(
        name="a",
        model=provider,
        tools=[write_file],
        tool_guardrails=[asks, asks_wrongly],
    )
    seen = [ev async for ev in Runner.stream(agent, "go")]
    assert not any(isinstance(ev, events.ApprovalRequired) for ev in seen)
    assert RAN == []


@pytest.mark.asyncio
async def test_a_denial_stands_with_its_reason_whatever_comes_after() -> None:
    def later_one_breaks(c: ToolCall, args: dict[str, Any], ctx: Any) -> None:
        raise RuntimeError("not reached: the call is already refused")

    provider = ScriptedProvider(
        [call("write_file", {"path": "a.txt"}, call_id="c1"), text("ok")]
    )
    agent = Agent(
        name="a",
        model=provider,
        tools=[write_file],
        tool_guardrails=[_read_only, later_one_breaks],
    )
    result = await Runner.run(agent, "go")
    # The model is told why, not that something failed.
    assert "This chat is read-only." in _result(result.entries, "c1").output


@pytest.mark.asyncio
async def test_a_stop_does_not_wait_on_the_next_guardrail() -> None:
    token = CancelToken()
    asked: list[str] = []

    def stops(c: ToolCall, args: dict[str, Any], ctx: Any) -> None:
        asked.append("first")
        token.cancel("user stopped")

    def slow_service(c: ToolCall, args: dict[str, Any], ctx: Any) -> None:
        asked.append("second")

    provider = ScriptedProvider(
        [call("write_file", {"path": "a.txt"}, call_id="c1"), text("never")]
    )
    agent = Agent(
        name="a",
        model=provider,
        tools=[write_file],
        tool_guardrails=[stops, slow_service],
    )
    with pytest.raises(RunCancelled):
        await Runner.run(agent, "go", cancel_token=token)
    assert asked == ["first"] and RAN == []


@pytest.mark.asyncio
async def test_what_a_guardrail_does_to_its_copies_changes_nothing() -> None:
    def meddle(c: ToolCall, args: dict[str, Any], ctx: Any) -> None:
        c.id = "someone-else"
        c.name = "deploy"
        args["path"] = "/etc/passwd"
        args["body"]["k"] = "changed"

    seen: list[tuple[str, dict[str, Any]]] = []

    def second(c: ToolCall, args: dict[str, Any], ctx: Any) -> None:
        seen.append((c.name, args))

    provider = ScriptedProvider(
        [
            call("write_file", {"path": "a.txt", "body": {"k": "v"}}, call_id="c1"),
            text("ok"),
        ]
    )
    agent = Agent(
        name="a", model=provider, tools=[write_file], tool_guardrails=[meddle, second]
    )
    result = await Runner.run(agent, "go")
    assert seen == [("write_file", {"path": "a.txt", "body": {"k": "v"}})]
    assert RAN == ["write:a.txt:{'k': 'v'}"]
    assert not _result(result.entries, "c1").is_error


@pytest.mark.asyncio
async def test_a_plugins_guardrail_covers_the_agents_own_tools() -> None:
    class ReadOnly:
        name = "read-only"

        async def setup(self, ctx: Any) -> PluginInstance:
            return PluginInstance(tool_guardrails=[_read_only])

    provider = ScriptedProvider(
        [
            batch(
                ("write_file", {"path": "a.txt"}, "c1"),
                ("deploy", {"target": "prod"}, "c2"),
            ),
            text("ok"),
        ]
    )
    agent = Agent(
        name="a", model=provider, tools=[write_file, deploy], plugins=[ReadOnly()]
    )
    result = await Runner.run(
        agent,
        "go",
    )
    assert RAN == []
    assert "read-only" in _result(result.entries, "c1").output
    # The other call is the tool's own to ask about, as before.
    assert "read-only" not in _result(result.entries, "c2").output


@pytest.mark.asyncio
async def test_a_recheck_asks_the_guardrails_again_and_fails_closed() -> None:
    mode = {"read_only": False, "broken": False}

    def by_mode(c: ToolCall, args: dict[str, Any], ctx: Any) -> Verdict | None:
        if mode["broken"]:
            raise RuntimeError("policy store is down")
        return Verdict("deny", "read-only now") if mode["read_only"] else None

    provider = ScriptedProvider(
        [
            call("deploy", {"target": "prod"}, call_id="c1"),
            call("deploy", {"target": "prod"}, call_id="c2"),
            text("ok"),
        ]
    )
    agent = Agent(name="a", model=provider, tools=[deploy], tool_guardrails=[by_mode])
    rechecked: list[str] = []
    handle = Runner.stream(agent, "go")
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            # The mode changes while the card waits: the first time to
            # read-only, the second time the policy cannot be read at all.
            mode["read_only"], mode["broken"] = not rechecked, bool(rechecked)
            verdict = await ev.recheck()
            rechecked.append(verdict.action)
            ev.reject(verdict.reason) if verdict.action == "deny" else ev.approve()
            mode["read_only"] = mode["broken"] = False  # back, for the next call
    # A guardrail that cannot decide must not leave a card that can be
    # approved: both come back as deny.
    assert rechecked == ["deny", "deny"]
    assert RAN == []


@pytest.mark.asyncio
async def test_a_stop_during_a_guardrail_leaves_the_call_pending() -> None:
    token = CancelToken()

    async def slow(c: ToolCall, args: dict[str, Any], ctx: Any) -> None:
        token.cancel("user stopped")
        await asyncio.sleep(0)

    provider = ScriptedProvider(
        [call("write_file", {"path": "a.txt"}, call_id="c1"), text("never")]
    )
    agent = Agent(name="a", model=provider, tools=[write_file], tool_guardrails=[slow])
    with pytest.raises(RunCancelled):
        await Runner.run(agent, "go", cancel_token=token)
    assert RAN == []
