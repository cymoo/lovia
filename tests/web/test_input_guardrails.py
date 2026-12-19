"""Input guardrails through ``lovia web``: a refused message reaches neither
the model nor the Session the next run reads, and its sender is told."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, tool  # noqa: E402
from lovia.messages import Message  # noqa: E402
from lovia.transcript import InputEntry, entry_to_dict  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_supervisor import _client, _spawn, _wait_run  # noqa: E402
from .test_suspend import _agent as _asking_agent, _suspend  # noqa: E402
from .test_web import _app, _parse_sse  # noqa: E402


def _banned(message: Message, ctx: Any) -> str | None:
    return "banned word" if "banned" in message.text else None


def _user_texts(entries: list[Any]) -> list[str]:
    return [str(e.content) for e in entries if isinstance(e, InputEntry)]


async def _send(ac: Any, message: str, sid: str = "s1") -> list[tuple[str, Any]]:
    task, lines = _spawn(
        ac, "/api/chat/stream", json={"message": message, "session_id": sid}
    )
    await asyncio.wait_for(task, timeout=5)
    await _wait_run(ac, sid, gone=True)
    return _parse_sse("\n".join(lines))


@pytest.mark.asyncio
async def test_a_refused_message_is_not_what_the_next_run_reads() -> None:
    provider = ScriptedProvider([text("hello")])
    agent = Agent(name="bot", model=provider, input_guardrails=[_banned])
    store = ChatStore.in_memory()
    async with _client(_app(agent, store=store)) as ac:
        frames = await _send(ac, "a banned request")
        assert any(e == "run_failed" and "banned word" in str(d) for e, d in frames)
        # Not kept as the chat's history, though the failed run froze.
        assert await store.session.load("s1") == []
        await _send(ac, "hi")
    assert "banned" not in str(provider.calls)
    assert _user_texts(await store.session.load("s1")) == ["hi"]


@pytest.mark.asyncio
async def test_a_failure_past_the_check_still_keeps_the_message() -> None:
    # The freeze that a refused input skips is the one a later failure needs:
    # the chat keeps the message the model failed on.
    agent = Agent(name="bot", model=ScriptedProvider([]), input_guardrails=[_banned])
    store = ChatStore.in_memory()
    async with _client(_app(agent, store=store)) as ac:
        frames = await _send(ac, "hello")
    assert any(e == "run_failed" for e, _ in frames)
    assert _user_texts(await store.session.load("s1")) == ["hello"]


@pytest.mark.asyncio
async def test_a_refused_steer_is_reported_by_the_id_its_sender_gave() -> None:
    release = asyncio.Event()

    @tool
    async def block() -> str:
        """Block until the test releases the run."""
        await release.wait()
        return "unblocked"

    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("after")])
    agent = Agent(name="bot", model=provider, tools=[block], input_guardrails=[_banned])
    store = ChatStore.in_memory()
    async with _client(_app(agent, store=store)) as ac:
        task, lines = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        for _ in range(250):
            if provider.calls:
                break
            await asyncio.sleep(0.02)
        for message, mine in (
            ("a banned steer", "steer-1"),
            ("a fine steer", "steer-2"),
        ):
            res = await ac.post(
                "/api/chat/inject",
                json={"session_id": "s1", "message": message, "id": mine},
            )
            # Queued, under the sender's own id: the run decides the rest.
            assert res.json() == {"accepted": True, "id": mine}
        release.set()
        await asyncio.wait_for(task, timeout=5)
        await _wait_run(ac, "s1", gone=True)

    frames = _parse_sse("\n".join(lines))
    (rejected,) = [d for e, d in frames if e == "input_rejected"]
    assert rejected["token"] == "steer-1" and rejected["reason"] == "banned word"
    assert "content" not in rejected
    (accepted,) = [d for e, d in frames if e == "input_injected"]
    assert accepted["token"] == "steer-2"
    assert _user_texts(await store.session.load("s1")) == ["go", "a fine steer"]
    assert "banned" not in str(provider.calls)


@pytest.mark.asyncio
async def test_a_leg_started_on_a_refused_leftover_calls_no_model() -> None:
    # A steer that arrives during the last model call starts a next leg, with
    # no input of its own. Refused, that leg has nothing to act on.
    provider = ScriptedProvider([text("done"), text("never")])
    pushed = asyncio.Event()

    class PushDuringCall:
        """The scripted provider, pushing the steer while its call streams."""

        name = "late"
        supports_json_schema = False

        def __init__(self, deps: Any) -> None:
            self.deps = deps

        async def stream(self, entries: Any, **kw: Any) -> Any:
            if not pushed.is_set():
                pushed.set()
                self.deps.supervisor.get("s1").inject("a banned leftover")
            async for delta in provider.stream(entries, **kw):
                yield delta

    store = ChatStore.in_memory()
    agent = Agent(name="bot", model=provider, input_guardrails=[_banned])
    app = _app(agent, store=store)
    served = app.state.deps.agents["bot"]
    app.state.deps.agents["bot"] = served.clone(model=PushDuringCall(app.state.deps))
    async with _client(app) as ac:
        await _send(ac, "go")
    assert pushed.is_set()
    assert len(provider.calls) == 1  # the first leg's; the second made none
    assert _user_texts(await store.session.load("s1")) == ["go"]


@pytest.mark.asyncio
async def test_a_stop_drops_what_the_user_queued_for_a_waiting_run() -> None:
    runs: list[str] = []
    provider = ScriptedProvider([call("push", {}, call_id="c1"), text("fresh")])
    store = ChatStore.in_memory()
    app = _app(_asking_agent(provider, runs), suspend_after=0.2, store=store)
    async with _client(app) as ac:
        await _suspend(ac)
        record = await store.waiting_run("s1")
        assert record is not None
        for content, origin in (
            ("typed, unchecked", "user"),
            ("a schedule's instruction", "scheduler"),
            ("a report", "subagent"),
        ):
            entry = entry_to_dict(
                InputEntry(role="user", content=content, origin=origin)
            )
            assert await store.queue_for_run(record.id, entry)
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
    # No guardrail saw what was queued, so the next run must not find it as
    # history. Only a report is kept, as one arriving after a stop is.
    assert _user_texts(await store.session.load("s1")) == ["go", "a report"]
