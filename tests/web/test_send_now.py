"""``POST /api/chat/send_now``: a waiting steer is read now, cutting the run's
current tool calls (``Mailbox.interrupt``; design:
docs/design/web-steer-and-send-now.md, section 2.4)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, tool  # noqa: E402
from lovia.approvals import Approval  # noqa: E402
from lovia.runtime.tool_calls import CUT_FOR_MESSAGE  # noqa: E402
from lovia.tools import HumanChannel, ask_human  # noqa: E402
from lovia.transcript import InputEntry, ToolResultEntry  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402
from lovia.web.supervisor import NOT_APPROVED_FOR_MESSAGE  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_supervisor import _client, _spawn, _wait_run  # noqa: E402
from .test_web import _app, _parse_sse  # noqa: E402


def _stuck(started: asyncio.Event) -> Any:
    @tool
    async def build() -> str:
        """Run a long build."""
        started.set()
        await asyncio.sleep(60)
        return "built"

    return build


async def _steer(ac: Any, message: str, mine: str, sid: str = "s1") -> None:
    res = await ac.post(
        "/api/chat/inject", json={"session_id": sid, "message": message, "id": mine}
    )
    assert res.json() == {"accepted": True, "id": mine}


async def _send_now(ac: Any, run_id: str, mine: str, sid: str = "s1") -> Any:
    res = await ac.post(
        "/api/chat/send_now", json={"session_id": sid, "run_id": run_id, "id": mine}
    )
    assert res.status_code == 200
    return res.json()


@pytest.mark.asyncio
async def test_send_now_cuts_the_running_tool_and_the_run_reads_the_steer() -> None:
    started = asyncio.Event()
    provider = ScriptedProvider([call("build", {}, call_id="c1"), text("looked")])
    store = ChatStore.in_memory()
    agent = Agent(name="bot", model=provider, tools=[_stuck(started)])
    async with _client(_app(agent, store=store)) as ac:
        task, lines = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await asyncio.wait_for(started.wait(), timeout=5)
        run = await _wait_run(ac, "s1")
        await _steer(ac, "look at the logs first", "steer-1")
        assert await _send_now(ac, run["run_id"], "steer-1") == {"accepted": True}
        await asyncio.wait_for(task, timeout=5)  # long before the build's 60 s
        await _wait_run(ac, "s1", gone=True)
        history = (await ac.get("/api/sessions/s1")).json()

    frames = _parse_sse("\n".join(lines))
    kinds = [e for e, _ in frames]
    assert "tool_call_failed" not in kinds and "run_failed" not in kinds
    result = kinds.index("tool_call_completed")
    assert kinds.index("input_injected") > result
    assert (
        frames[result][1]["is_error"] and frames[result][1]["output"] == CUT_FOR_MESSAGE
    )
    # One run, completed, its usage the whole run's: both model calls.
    (row,) = await store.list_runs(session_id="s1")
    assert row.status == "completed"
    assert row.usage["input_tokens"] == 2
    # What the page drew is what the server keeps.
    entries = await store.session.load("s1")
    assert [str(e.content) for e in entries if isinstance(e, InputEntry)] == [
        "go",
        "look at the logs first",
    ]
    assert [e.output for e in entries if isinstance(e, ToolResultEntry)] == [
        CUT_FOR_MESSAGE
    ]
    assert "look at the logs first" in str(history)


@pytest.mark.asyncio
async def test_send_now_is_refused_where_it_cannot_act() -> None:
    started = asyncio.Event()
    provider = ScriptedProvider([call("build", {}, call_id="c1"), text("ok")])
    agent = Agent(name="bot", model=provider, tools=[_stuck(started)])
    async with _client(_app(agent)) as ac:
        # No run at all.
        assert await _send_now(ac, "r0", "steer-1") == {"accepted": False}
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await asyncio.wait_for(started.wait(), timeout=5)
        run = await _wait_run(ac, "s1")
        await _steer(ac, "steer", "steer-1")
        # Another run's click, a message that is not waiting.
        assert await _send_now(ac, "an-earlier-run", "steer-1") == {"accepted": False}
        assert await _send_now(ac, run["run_id"], "never-sent") == {"accepted": False}
        # Withdrawn: nothing left to read.
        await ac.post("/api/chat/uninject", json={"session_id": "s1", "id": "steer-1"})
        assert await _send_now(ac, run["run_id"], "steer-1") == {"accepted": False}
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        await asyncio.wait_for(task, timeout=5)


def _deploy() -> Any:
    @tool(permission="ask")
    async def deploy() -> str:
        """Deploy."""
        return "deployed"

    return deploy


@pytest.mark.asyncio
@pytest.mark.parametrize("then_stop", [False, True])
async def test_a_card_nobody_answered_is_superseded_not_stopped(
    then_stop: bool,
) -> None:
    provider = ScriptedProvider([call("deploy", {}, call_id="c1"), text("ok")])
    store = ChatStore.in_memory()
    agent = Agent(name="bot", model=provider, tools=[_deploy()])
    app = _app(agent, store=store)
    async with _client(app) as ac:
        task, lines = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", status="blocked_on_approval")
        await _steer(ac, "wait, not prod", "steer-1")
        # Twice before the run wakes (another tab, say): still the first's.
        ctrl = app.state.deps.supervisor.get("s1")
        assert ctrl.send_now("steer-1") and ctrl.send_now("steer-1")
        if then_stop:
            # A stop after send now settled the card: the card stays send
            # now's (a new message did come first), the run stops.
            ctrl.cancel_run(user=True)
        await asyncio.wait_for(task, timeout=5)
        await _wait_run(ac, "s1", gone=True)
        history = (await ac.get("/api/sessions/s1")).json()

    frames = _parse_sse("\n".join(lines))
    (settled,) = [d for e, d in frames if e == "approval_resolved"]
    assert settled == {
        "id": "c1",
        "approved": False,
        "cause": "cancel",
        "superseded": True,
    }
    (row,) = await store.list_approvals("s1")
    assert (row.outcome, row.cause) == ("superseded", "cancel")
    assert history["approvals"]["c1"]["outcome"] == "superseded"
    if not then_stop:
        entries = await store.session.load("s1")
        (result,) = [e for e in entries if isinstance(e, ToolResultEntry)]
        assert NOT_APPROVED_FOR_MESSAGE in str(result.output)
        assert "wait, not prod" in str(provider.calls[1])


@pytest.mark.asyncio
async def test_a_stop_on_a_card_still_reads_stopped_and_a_claim_stays_a_persons() -> (
    None
):
    """A stop's own card is ``cancel``; a card a person already denied keeps
    their denial and reason when a stop lands before the run wakes."""
    for claimed in (False, True):
        provider = ScriptedProvider([call("deploy", {}, call_id="c1"), text("ok")])
        store = ChatStore.in_memory()
        agent = Agent(name="bot", model=provider, tools=[_deploy()])
        app = _app(agent, store=store)
        async with _client(app) as ac:
            task, lines = _spawn(
                ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
            )
            await _wait_run(ac, "s1", status="blocked_on_approval")
            deps = app.state.deps
            ctrl = deps.supervisor.get("s1")
            if claimed:
                # The person's answer and the stop in one loop turn: the
                # waiter wakes only after both.
                assert deps.approvals.claim("s1", "c1")
                await deps.approvals.resolve("s1", "c1", Approval(False, "not today"))
            ctrl.cancel_run(user=True)
            await asyncio.wait_for(task, timeout=5)
            await _wait_run(ac, "s1", gone=True)

        frames = _parse_sse("\n".join(lines))
        (settled,) = [d for e, d in frames if e == "approval_resolved"]
        cause = "user" if claimed else "cancel"
        assert settled == {"id": "c1", "approved": False, "cause": cause}
        (row,) = await store.list_approvals("s1")
        assert (row.outcome, row.cause) == (
            ("deny", "user") if claimed else ("cancel", "cancel")
        )
        assert row.reason == ("not today" if claimed else "")


@pytest.mark.asyncio
async def test_a_question_cut_for_a_steer_closes_and_takes_no_answer() -> None:
    channel = HumanChannel()
    provider = ScriptedProvider(
        [call("ask_human", {"question": "Which branch?"}, call_id="q1"), text("ok")]
    )
    agent = Agent(name="bot", model=provider, tools=[ask_human(channel)])
    app = _app(agent, question_channel=channel)
    async with app.router.lifespan_context(app), _client(app) as ac:
        task, lines = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        run = None
        for _ in range(250):
            run = await _wait_run(ac, "s1")
            if (run.get("waits_on") or {}).get("kind") == "question":
                break
            await asyncio.sleep(0.02)
        assert run is not None
        await _steer(ac, "use main", "steer-1")
        assert await _send_now(ac, run["run_id"], "steer-1") == {"accepted": True}
        await asyncio.wait_for(task, timeout=5)
        await _wait_run(ac, "s1", gone=True)
        late = await ac.post(
            "/api/chat/answer", json={"session_id": "s1", "answer": "dev"}
        )
        assert late.status_code == 404

    frames = _parse_sse("\n".join(lines))
    (result,) = [d for e, d in frames if e == "tool_call_completed"]
    assert result["id"] == "q1" and result["is_error"]
    assert result["output"] == CUT_FOR_MESSAGE
    # The steer is read as a message, not as the question's answer.
    assert "use main" in str(provider.calls[1])
    assert "dev" not in str(provider.calls[1])
