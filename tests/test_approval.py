"""Tests for tool approval flows: streaming events, handlers, literal verdicts."""

from __future__ import annotations

import pytest

from lovia import Agent, Approval, Runner, Verdict, events, tool
from lovia.approvals import ApprovalChannel, as_verdict, merge_verdicts

from .scripted_provider import ScriptedProvider, call, text


@tool(permission="ask")
async def sensitive() -> str:
    """A sensitive tool."""
    return "did it"


# ---------- Streaming-event approval ----------


@pytest.mark.asyncio
async def test_streaming_approve_allows_tool() -> None:
    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("done")])
    agent = Agent(name="t", model=provider, tools=[sensitive])
    handle = Runner.stream(agent, "go")
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            ev.approve()
    result = await handle.result()
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert tool_msg.content == "did it"


@pytest.mark.asyncio
async def test_streaming_reject_blocks_tool() -> None:
    provider = ScriptedProvider(
        [call("sensitive", {}, call_id="c1"), text("understood")]
    )
    agent = Agent(name="t", model=provider, tools=[sensitive])
    handle = Runner.stream(agent, "go")
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            ev.reject()
    result = await handle.result()
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert tool_msg.content == "Tool sensitive was not approved."


@pytest.mark.asyncio
async def test_streaming_reject_with_reason_reaches_the_model() -> None:
    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("ok")])
    agent = Agent(name="t", model=provider, tools=[sensitive])
    handle = Runner.stream(agent, "go")
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            ev.reject("not on a Friday; open a PR instead")
    result = await handle.result()
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert tool_msg.content == (
        "Tool sensitive was not approved: not on a Friday; open a PR instead"
    )


# ---------- Verdicts: constants and predicates ----------


@pytest.mark.asyncio
async def test_static_verdict_puts_reason_and_scope_on_the_event() -> None:
    @tool(
        permission=Verdict("ask", "Sends mail outside the company.", ("mail:external",))
    )
    async def send() -> str:
        return "sent"

    provider = ScriptedProvider([call("send", {}, call_id="c1"), text("done")])
    agent = Agent(name="t", model=provider, tools=[send])
    handle = Runner.stream(agent, "go")
    seen: list[events.ApprovalRequired] = []
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            seen.append(ev)
            ev.approve()
    await handle.result()
    assert len(seen) == 1
    assert seen[0].reason == "Sends mail outside the company."
    assert seen[0].scopes == ("mail:external",)


@pytest.mark.asyncio
async def test_predicate_deny_is_refused_with_its_reason_before_running() -> None:
    ran: list[int] = []

    def policy(args, ctx):  # type: ignore[no-untyped-def]
        if args["amount_cents"] > 1_000_000:
            return Verdict("deny", "refunds above 10,000 USD go through finance")
        return "allow"

    @tool(permission=policy)
    async def refund(amount_cents: int) -> str:
        ran.append(amount_cents)
        return "refunded"

    provider = ScriptedProvider(
        [call("refund", {"amount_cents": 5_000_000}, call_id="c1"), text("ok")]
    )
    agent = Agent(name="t", model=provider, tools=[refund])
    handle = Runner.stream(agent, "go")
    asked = False
    async for ev in handle:
        asked = asked or isinstance(ev, events.ApprovalRequired)
    result = await handle.result()
    assert ran == [] and not asked  # deny never reaches a human
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert tool_msg.content == (
        "Tool refund was denied by policy: refunds above 10,000 USD go through finance"
    )


def test_as_verdict_accepts_literals_and_verdicts_only() -> None:
    assert as_verdict("ask") == Verdict("ask")
    assert as_verdict(Verdict("deny", "no")) == Verdict("deny", "no")
    with pytest.raises(TypeError):
        as_verdict(True)
    with pytest.raises(TypeError):
        as_verdict("maybe")


def test_verdict_rejects_an_invalid_action_at_construction() -> None:
    # The dataclass would otherwise accept "DENY" and preflight, matching
    # neither ask nor deny, would run the tool.
    with pytest.raises(ValueError):
        Verdict("DENY")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Verdict(False)  # type: ignore[arg-type]
    # A bare string would read as one scope per character.
    with pytest.raises(TypeError):
        Verdict("ask", "", "shell:ls")  # type: ignore[arg-type]
    assert Verdict("ask", "", ["shell:ls"]).scopes == ("shell:ls",)  # type: ignore[arg-type]
    # The reason is shown to a person and the scopes become grants: text only.
    with pytest.raises(TypeError):
        Verdict("ask", {"why": "x"})  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        Verdict("ask", "", (1, 2))  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_predicate_building_an_invalid_verdict_fails_closed() -> None:
    executed: list[int] = []

    @tool(permission=lambda _a, _c: Verdict("DENY"))  # type: ignore[arg-type]
    async def guarded() -> str:
        executed.append(1)
        return "ran"

    provider = ScriptedProvider([call("guarded", {}, call_id="g1"), text("done")])
    agent = Agent(name="t", model=provider, tools=[guarded])
    result = await Runner.run(agent, "go")
    assert executed == []
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "permission check failed" in tool_msg.content


def test_merge_verdicts_keeps_every_scope_only_when_every_ask_has_one() -> None:
    x, y = Verdict("ask", "a", ("x",)), Verdict("ask", "b", ("y",))
    assert merge_verdicts(Verdict("allow"), x).scopes == ("x",)
    # Several asks: one grant naming them all, each once, in order.
    assert merge_verdicts(x, y, x) == Verdict("ask", "a; b", ("x", "y"))
    # An ask that offers no grant cannot be granted away by the others.
    assert merge_verdicts(x, Verdict("ask", "c")).scopes == ()
    assert merge_verdicts(x, Verdict("deny", "d")).action == "deny"


# ---------- Handler returning bool ----------


@pytest.mark.asyncio
async def test_handler_returning_true_allows() -> None:
    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("done")])

    async def allow_all(_request, _ctx):  # type: ignore[no-untyped-def]
        return True

    agent = Agent(
        name="t", model=provider, tools=[sensitive], approval_handler=allow_all
    )
    result = await Runner.run(agent, "go")
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert tool_msg.content == "did it"


@pytest.mark.asyncio
async def test_no_handler_in_non_streaming_run_default_denies() -> None:
    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("ok")])
    agent = Agent(name="t", model=provider, tools=[sensitive])
    result = await Runner.run(agent, "go")
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert tool_msg.content == "Tool sensitive was not approved: no approver available"


# ---------- Handler receives the request; literal and Approval verdicts ----------


@pytest.mark.asyncio
async def test_handler_sees_the_request_and_may_answer_with_a_reason() -> None:
    seen: list[events.ApprovalRequired] = []

    def handler(request, ctx):  # type: ignore[no-untyped-def]
        seen.append(request)
        return Approval(False, "handler says no")

    @tool(permission=Verdict("ask", "why", ("scope:x",)))
    async def dangerous() -> str:  # pragma: no cover
        return "ok"

    provider = ScriptedProvider([call("dangerous", {}), text("ack")])
    agent = Agent(name="a", model=provider, tools=[dangerous], approval_handler=handler)
    result = await Runner.run(agent, "go")
    assert seen[0].call.name == "dangerous"
    assert seen[0].reason == "why" and seen[0].scopes == ("scope:x",)
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert tool_msg.content == "Tool dangerous was not approved: handler says no"


@pytest.mark.asyncio
async def test_handler_literal_allow_runs_tool() -> None:
    ran: list[str] = []

    @tool(permission="ask")
    async def dangerous() -> str:
        ran.append("yes")
        return "ok"

    provider = ScriptedProvider([call("dangerous", {}), text("done")])
    agent = Agent(
        name="a",
        model=provider,
        tools=[dangerous],
        approval_handler=lambda req, ctx: "allow",
    )
    await Runner.run(agent, "go")
    assert ran == ["yes"]


@pytest.mark.asyncio
async def test_handler_literal_deny_blocks_tool() -> None:
    ran: list[str] = []

    @tool(permission="ask")
    async def dangerous() -> str:  # pragma: no cover
        ran.append("yes")
        return "ok"

    provider = ScriptedProvider([call("dangerous", {}), text("ack")])
    agent = Agent(
        name="a",
        model=provider,
        tools=[dangerous],
        approval_handler=lambda req, ctx: "deny",
    )
    result = await Runner.run(agent, "go")
    assert ran == []
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert tool_msg.content == "Tool dangerous was not approved."


@pytest.mark.asyncio
async def test_handler_invalid_decision_denies_with_reason() -> None:
    @tool(permission="ask")
    async def dangerous() -> str:  # pragma: no cover
        return "ok"

    provider = ScriptedProvider([call("dangerous", {}), text("ack")])
    agent = Agent(
        name="a",
        model=provider,
        tools=[dangerous],
        approval_handler=lambda req, ctx: "maybe",  # type: ignore[arg-type,return-value]
    )
    result = await Runner.run(agent, "go")
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "invalid decision" in tool_msg.content


@pytest.mark.asyncio
async def test_handler_literal_ask_defers_to_streaming_consumer() -> None:
    @tool(permission="ask")
    async def dangerous() -> str:
        return "ok"

    provider = ScriptedProvider([call("dangerous", {}), text("done")])
    agent = Agent(
        name="a",
        model=provider,
        tools=[dangerous],
        approval_handler=lambda req, ctx: "ask",
    )
    handle = Runner.stream(agent, "go")
    async for event in handle:
        if isinstance(event, events.ApprovalRequired):
            event.approve()
    result = await handle.result()
    assert result.output == "done"


# ---------- Reviewing a request before asking ----------


async def _reviewed(handler, *, settle=None, deps=None):  # type: ignore[no-untyped-def]
    """Run one asking call whose consumer reviews it, then settles it with
    ``settle(event, advice)`` (or leaves it). Returns the advice and the
    call's result."""
    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("done")])
    agent = Agent(name="t", model=provider, tools=[sensitive], approval_handler=handler)
    handle = Runner.stream(agent, "go", deps=deps)
    advice: list[str] = []
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            advice.append(await ev.review())
            # Advice only: the request still waits on whoever reviewed.
            assert handle.approvals.is_pending(ev.call.id)
            if settle is not None:
                settle(ev, advice[-1])
    result = await handle.result()
    tool_msg = next(m for m in result.messages if m.role == "tool")
    return advice, tool_msg.content


async def _raises(_request, _ctx):  # type: ignore[no-untyped-def]
    raise RuntimeError("reviewer down")


async def _suspends(request, _ctx):  # type: ignore[no-untyped-def]
    request.suspend("later")  # the copy has no channel: raises


@pytest.mark.parametrize(
    ("answer", "advice"),
    [
        (lambda r, c: True, "allow"),
        (lambda r, c: "allow", "allow"),
        (lambda r, c: " Allow ", "allow"),
        (lambda r, c: Approval(True), "allow"),
        (lambda r, c: False, "ask"),
        (lambda r, c: "deny", "ask"),
        (lambda r, c: "ask", "ask"),
        (lambda r, c: Approval(False, "no"), "ask"),
        (lambda r, c: "maybe", "ask"),
        (lambda r, c: 1, "ask"),  # truthy is not a yes
        (lambda r, c: object(), "ask"),
        (lambda r, c: None, "ask"),
        (_raises, "ask"),
        (_suspends, "ask"),
    ],
)
async def test_review_reads_only_an_explicit_yes_as_allow(answer, advice) -> None:  # type: ignore[no-untyped-def]
    calls: list[object] = []

    def handler(request, ctx):  # type: ignore[no-untyped-def]
        calls.append(request)
        return answer(request, ctx)

    async def async_handler(request, ctx):  # type: ignore[no-untyped-def]
        out = handler(request, ctx)
        return await out if hasattr(out, "__await__") else out

    for h in (handler, async_handler):
        calls.clear()
        got, _ = await _reviewed(
            h, settle=lambda ev, a: ev.approve() if a == "allow" else ev.reject()
        )
        assert got == [advice]
        assert len(calls) == 1  # asked once, never again by the fallback


async def test_review_hands_the_handler_a_detached_copy_and_the_run_context() -> None:
    seen: list[tuple[events.ApprovalRequired, object]] = []
    raised: list[str] = []

    def handler(request, ctx):  # type: ignore[no-untyped-def]
        seen.append((request, ctx))
        for settle in (request.approve, request.reject, request.suspend):
            try:
                settle()
            except RuntimeError:
                raised.append(settle.__name__)
        return "allow"

    events_seen: list[events.ApprovalRequired] = []

    def settle(ev, advice):  # type: ignore[no-untyped-def]
        events_seen.append(ev)
        ev.approve()

    advice, output = await _reviewed(handler, settle=settle, deps={"user": "u1"})
    assert advice == ["allow"] and output == "did it"
    ((copy, ctx),) = seen
    (real,) = events_seen
    assert copy is not real and copy.call is not real.call
    assert (copy.call, copy.reason, copy.scopes) == (
        real.call,
        real.reason,
        real.scopes,
    )
    assert copy._channel is None and copy._judge is None and copy._review is None
    assert raised == ["approve", "reject", "suspend"]
    assert ctx.deps == {"user": "u1"}  # the run's own context


async def test_a_reviewed_request_left_undecided_is_denied() -> None:
    calls: list[object] = []

    def handler(request, ctx):  # type: ignore[no-untyped-def]
        calls.append(request)
        return "allow"

    advice, output = await _reviewed(handler)  # reviewed, then left alone
    assert advice == ["allow"]
    assert calls and len(calls) == 1  # the fallback did not ask again
    assert output == "Tool sensitive was not approved: no approver available"


@pytest.mark.parametrize("approved", ["deny", "false", 1, None])
async def test_a_malformed_approval_never_approves(approved: object) -> None:
    # Approval.approved read by truthiness would let Approval("deny") through.
    def handler(request, ctx):  # type: ignore[no-untyped-def]
        return Approval(approved)  # type: ignore[arg-type]

    advice, _ = await _reviewed(handler, settle=lambda ev, a: ev.reject())
    assert advice == ["ask"]
    # The runner's own fallback: denied as an invalid decision.
    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("ok")])
    agent = Agent(name="t", model=provider, tools=[sensitive], approval_handler=handler)
    result = await Runner.run(agent, "go")
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert "invalid decision" in tool_msg.content


async def test_one_review_per_request_whoever_asks() -> None:
    # A hook reviews before the consumer, and the consumer twice, at once:
    # the handler is asked one time, and everyone gets its answer.
    import asyncio

    from lovia.hooks import AgentHooks

    calls: list[object] = []

    async def handler(request, ctx):  # type: ignore[no-untyped-def]
        calls.append(request)
        await asyncio.sleep(0.01)
        return "allow"

    hooks = AgentHooks()
    heard: list[str] = []

    @hooks.on(events.ApprovalRequired)
    async def early(ev, ctx):  # type: ignore[no-untyped-def]
        heard.append(await ev.review())

    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("done")])
    agent = Agent(
        name="t",
        model=provider,
        tools=[sensitive],
        approval_handler=handler,
        hooks=hooks,
    )
    handle = Runner.stream(agent, "go")
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            heard.extend(await asyncio.gather(ev.review(), ev.review()))
            ev.approve()
    await handle.result()
    assert heard == ["allow", "allow", "allow"] and len(calls) == 1

    # Two at once, with nobody before them: still one call.
    calls.clear()
    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("done")])
    agent = Agent(name="t", model=provider, tools=[sensitive], approval_handler=handler)
    handle = Runner.stream(agent, "go")
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            assert await asyncio.gather(ev.review(), ev.review()) == ["allow", "allow"]
            ev.approve()
    await handle.result()
    assert len(calls) == 1


async def test_review_without_a_handler_asks() -> None:
    from lovia.messages import ToolCall

    advice, output = await _reviewed(None, settle=lambda ev, a: ev.approve())
    assert advice == ["ask"] and output == "did it"
    built = events.ApprovalRequired(call=ToolCall(id="c", name="t", arguments="{}"))
    assert await built.review() == "ask"


# ---------- Out-of-band ApprovalChannel ----------


@pytest.mark.asyncio
async def test_approval_channel_resolves_by_call_id() -> None:
    """A caller outside the event stream can approve via handle.approvals."""
    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("done")])
    agent = Agent(name="t", model=provider, tools=[sensitive])
    handle = Runner.stream(agent, "go")
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            # Resolve via the channel rather than ev.approve().
            handle.approvals.approve(ev.call.id)
    result = await handle.result()
    tool_msg = next(m for m in result.messages if m.role == "tool")
    assert tool_msg.content == "did it"


@pytest.mark.asyncio
async def test_approval_channel_supports_scopes_and_reasons() -> None:
    channel = ApprovalChannel()
    fut_a = channel.register("c1", scope="a")
    fut_b = channel.register("c1", scope="b")

    assert channel.resolve("c1", True, scope="a") is True
    assert fut_a.result() == Approval(True)
    assert not fut_b.done()

    channel.release(scope="b", reason="the run ended")
    assert fut_b.result() == Approval(False, "the run ended")


# ---------- Judging a waiting request again ----------


@pytest.mark.asyncio
async def test_a_waiting_request_can_be_judged_again() -> None:
    # The permission it was asked under can change while it waits (a serving
    # layer switching the conversation's mode): recheck runs the tool's own
    # check again, with the call's arguments and the run's context.
    mood = {"verdict": Verdict("ask", "Not yet.")}
    seen: list[dict] = []

    @tool(permission=lambda args, ctx: (seen.append(args), mood["verdict"])[1])
    async def gated(path: str) -> str:
        return f"wrote {path}"

    provider = ScriptedProvider(
        [call("gated", {"path": "x"}, call_id="c1"), text("ok")]
    )
    handle = Runner.stream(Agent(name="t", model=provider, tools=[gated]), "go")
    rechecked: list[Verdict] = []
    async for ev in handle:
        if isinstance(ev, events.ApprovalRequired):
            rechecked.append(await ev.recheck())
            mood["verdict"] = Verdict("allow")
            rechecked.append(await ev.recheck())
            ev.approve()
    await handle.result()
    assert [v.action for v in rechecked] == ["ask", "allow"]
    assert seen[-1] == {"path": "x"}


@pytest.mark.asyncio
async def test_a_request_with_nothing_to_rejudge_still_asks() -> None:
    from lovia.messages import ToolCall

    req = events.ApprovalRequired(
        call=ToolCall(id="c", name="t", arguments="{}"),
        reason="Why.",
        scopes=("shell:x",),
    )
    # Built outside the runner: nothing to judge by.
    assert await req.recheck() == Verdict("ask", "Why.", ("shell:x",))

    def broken() -> Verdict:
        raise RuntimeError("policy gone")

    req._judge = broken
    # A check that fails settles nothing.
    assert (await req.recheck()).action == "ask"
