"""What a run ends with still queued in its mailbox (#603): a report or an
exit notice is delivered again, a person's message is dropped on a stop, and
nothing injected as a run finishes is accepted without being read."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, tool  # noqa: E402
from lovia.transcript import AssistantTextEntry, InputEntry  # noqa: E402
from lovia.web import create_app  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402


async def _poll(predicate, *, timeout: float = 5.0) -> None:
    async def loop() -> None:
        while not await predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(loop(), timeout=timeout)


def _gated_tool() -> tuple[Any, asyncio.Event, asyncio.Event]:
    entered, release = asyncio.Event(), asyncio.Event()

    @tool
    async def wait() -> str:
        """Block until released."""
        entered.set()
        await release.wait()
        return "released"

    return wait, entered, release


async def _start(deps: Any, agent: Agent, sid: str, message: str) -> None:
    await deps.supervisor.start(
        session_id=sid,
        agent=agent,
        input=message,
        is_new=False,
        title_message=None,
        autostart=True,
        source="user",
    )


async def _settled(deps: Any, sid: str) -> None:
    await _poll(lambda: _idle(deps, sid))
    await asyncio.gather(*list(deps.supervisor._redelivering))


async def _idle(deps: Any, sid: str) -> bool:
    return deps.supervisor.get(sid) is None and not deps.supervisor.stopping(sid)


async def test_a_stop_keeps_the_reports_it_left_unread() -> None:
    """A report queued during the stopped turn stays in the chat, below the
    turns the stop saved, with the stop's own write: a follow-up sent while
    the stopped tool still runs reads it. The user's queued message goes,
    and nothing runs."""
    wait, entered, release = _gated_tool()
    provider = ScriptedProvider([call("wait", {})])
    agent = Agent(name="bot", model=provider, tools=[wait])
    deps = create_app(agent, store=ChatStore.in_memory(), titles=False).state.deps
    await deps.store.upsert("s1", agent="bot", title="chat")
    await _start(deps, agent, "s1", "go")
    await asyncio.wait_for(entered.wait(), 5)
    live = deps.supervisor.get("s1")
    live.inject("[subagent t1] findings", origin="subagent")
    live.inject("one more thing")
    deps.supervisor.cancel("s1")
    await deps.supervisor.settle("s1")  # what a follow-up's start waits for

    def kept(entries: list[Any]) -> list[Any]:
        return [
            e for e in entries if isinstance(e, InputEntry) and e.origin == "subagent"
        ]

    entries = await deps.session.load("s1")
    assert kept(entries) == [entries[-1]]
    assert entries[-1].content == "[subagent t1] findings"
    release.set()
    assert await deps.supervisor.drain("s1")
    await asyncio.gather(*list(deps.supervisor._redelivering))

    entries = await deps.session.load("s1")
    assert len(kept(entries)) == 1
    assert not any("one more thing" in str(getattr(e, "content", "")) for e in entries)
    assert [r.status for r in await deps.store.list_runs()] == ["cancelled"]


async def test_a_run_out_of_turns_with_a_report_unread_waits_with_it() -> None:
    """Out of turns with a report queued: the report lifts no limit (#726).
    It waits with the run, as one arriving a moment later would, and the
    person's next message continues the run with it."""
    from lovia.web.waiting import find_interrupted, resume_interrupted

    wait, entered, release = _gated_tool()
    provider = ScriptedProvider([call("wait", {}), text("noted")])
    agent = Agent(name="bot", model=provider, tools=[wait])
    deps = create_app(
        agent, store=ChatStore.in_memory(), titles=False, max_turns=1
    ).state.deps
    await deps.store.upsert("s2", agent="bot", title="chat")
    await _start(deps, agent, "s2", "go")
    await asyncio.wait_for(entered.wait(), 5)
    deps.supervisor.get("s2").inject("[subagent t1] findings", origin="subagent")
    release.set()
    await _settled(deps, "s2")

    (record,) = await deps.store.list_runs()
    assert record.status == "interrupted" and len(provider.calls) == 1
    assert [e["content"] for e in record.waiting_for["queued"]] == [
        "[subagent t1] findings"
    ]
    assert await deps.session.load("s2") == []  # not above the run's own turns

    interrupted = await find_interrupted(deps, "s2")
    assert interrupted is not None
    await resume_interrupted(deps, "s2", interrupted, message="go on")

    async def continued() -> bool:  # the same record, resumed
        return [r.status for r in await deps.store.list_runs()] == ["completed"]

    await _poll(continued)
    said = [str(m.content) for m in provider.calls[-1] if m.role == "user"]
    assert said == ["go", "[subagent t1] findings", "go on"]


async def test_a_failed_runs_unread_report_starts_a_checked_run() -> None:
    """Not saved unchecked with the failed run's transcript: delivered again
    as one arriving now, a run's input its guardrails see."""
    deps: Any = None

    class Failing(ScriptedProvider):
        """Its first call fails terminally, a report arriving meanwhile."""

        async def stream(self, entries: Any, **kw: Any) -> Any:
            if not self.calls:
                self.calls.append([])
                deps.supervisor.get("s9").inject(
                    "[subagent t1] findings", origin="subagent"
                )
                raise RuntimeError("boom")
            async for delta in super().stream(entries, **kw):
                yield delta

    agent = Agent(name="bot", model=Failing([text("noted")]))
    deps = create_app(agent, store=ChatStore.in_memory(), titles=False).state.deps
    await deps.store.upsert("s9", agent="bot", title="chat")
    await _start(deps, agent, "s9", "go")

    async def woken() -> bool:
        return await deps.store.latest_run_for("subagent-report:unread") is not None

    await _poll(woken)
    first = (await deps.store.list_runs())[-1]
    assert first.source == "user" and first.status == "failed"


async def test_a_message_injected_as_the_run_finishes_is_read() -> None:
    """Accepted while the finished run clears its pointer: the run goes on
    with it rather than leave it unread."""
    provider = ScriptedProvider([text("first"), text("second")])
    agent = Agent(name="bot", model=provider)
    deps = create_app(agent, store=ChatStore.in_memory(), titles=False).state.deps
    await deps.store.upsert("s3", agent="bot", title="chat")
    clear = deps.store.clear_active_run_id
    injected = False

    async def clear_then_inject(sid: str, **kw: Any) -> Any:
        nonlocal injected
        result = await clear(sid, **kw)
        if not injected and (live := deps.supervisor.get(sid)) is not None:
            injected = True
            live.inject("late steer")
        return result

    deps.store.clear_active_run_id = clear_then_inject
    await _start(deps, agent, "s3", "go")
    await _settled(deps, "s3")
    assert injected
    assert len(provider.calls) == 2
    assert any("late steer" in str(m.content) for m in provider.calls[-1])


async def test_a_stop_after_the_leg_is_stored_still_keeps_the_report() -> None:
    """Stopped as its finished leg clears its pointer: the leg is stored
    already, so the stop's own write is a no-op — the report is saved on its
    own, and open pages are told."""
    agent = Agent(name="bot", model=ScriptedProvider([text("done")]))
    deps = create_app(agent, store=ChatStore.in_memory(), titles=False).state.deps
    emitted: list[str] = []
    emit = deps.emit
    deps.emit = lambda name, data: (emitted.append(name), emit(name, data))[1]
    await deps.store.upsert("s8", agent="bot", title="chat")
    clear = deps.store.clear_active_run_id
    stopped = False

    async def clear_then_stop(sid: str, **kw: Any) -> Any:
        nonlocal stopped
        if not stopped and (live := deps.supervisor.get(sid)) is not None:
            stopped = True
            live.inject("[subagent t1] findings", origin="subagent")
            deps.supervisor.cancel(sid)
        return await clear(sid, **kw)

    deps.store.clear_active_run_id = clear_then_stop
    await _start(deps, agent, "s8", "go")
    await _settled(deps, "s8")
    assert stopped
    entries = await deps.session.load("s8")
    assert isinstance(entries[-2], AssistantTextEntry)  # the leg, stored once
    assert entries[-1] == InputEntry(
        role="user", content="[subagent t1] findings", origin="subagent"
    )
    assert "session_appended" in emitted


async def test_a_stopped_run_is_stopping_until_its_record_says_so() -> None:
    """Between the eviction and the "cancelled" record a report must still
    find the chat stopped, or it would wake the run the user stopped."""
    wait, entered, release = _gated_tool()
    agent = Agent(name="bot", model=ScriptedProvider([call("wait", {})]), tools=[wait])
    deps = create_app(agent, store=ChatStore.in_memory(), titles=False).state.deps
    await deps.store.upsert("s4", agent="bot", title="chat")
    finish = deps.store.finish_run
    seen: list[bool] = []

    async def finish_run(record_id: str, **kw: Any) -> Any:
        seen.append(deps.supervisor.stopping("s4"))
        return await finish(record_id, **kw)

    deps.store.finish_run = finish_run
    await _start(deps, agent, "s4", "go")
    await asyncio.wait_for(entered.wait(), 5)
    deps.supervisor.cancel("s4")
    release.set()
    await _settled(deps, "s4")
    assert seen == [True]


async def test_a_message_left_unread_twice_is_only_kept() -> None:
    """Delivered again, a report is marked; left unread once more (its run
    cut off again before reading it) it is kept in the chat, never handed to
    another run — or a run that can't read it would be woken forever."""
    from lovia.steering import Injected
    from lovia.web.notify import redeliver

    agent = Agent(name="bot", model=ScriptedProvider([]))
    deps = create_app(agent, store=ChatStore.in_memory(), titles=False).state.deps
    await deps.store.upsert("s5", agent="bot", title="chat")
    await redeliver(
        deps, "s5", [Injected("[subagent t1] again", "subagent", "again:x")]
    )
    (kept,) = await deps.session.load("s5")
    assert isinstance(kept, InputEntry) and kept.content == "[subagent t1] again"
    assert await deps.store.list_runs() == []


async def test_a_delivery_again_marks_the_message() -> None:
    wait, entered, release = _gated_tool()
    agent = Agent(name="bot", model=ScriptedProvider([call("wait", {})]), tools=[wait])
    deps = create_app(agent, store=ChatStore.in_memory(), titles=False).state.deps
    await deps.store.upsert("s6", agent="bot", title="chat")
    await _start(deps, agent, "s6", "go")
    await asyncio.wait_for(entered.wait(), 5)
    from lovia.steering import Injected
    from lovia.web.notify import redeliver

    await redeliver(deps, "s6", [Injected("[subagent t1] late", "subagent", "x")])
    (queued,) = deps.supervisor.get("s6").mailbox.pending()
    assert queued.token == "again:x"
    deps.supervisor.cancel("s6")
    release.set()
    assert await deps.supervisor.drain("s6")


async def test_nothing_is_delivered_again_once_shutdown_begins() -> None:
    from lovia.steering import Injected

    agent = Agent(name="bot", model=ScriptedProvider([]))
    deps = create_app(agent, store=ChatStore.in_memory(), titles=False).state.deps
    await deps.supervisor.shutdown()
    deps.supervisor._redeliver_later("s7", [Injected("r", "subagent", "x")])
    assert not deps.supervisor._redelivering


class _Fails(ScriptedProvider):
    async def stream(self, entries: Any, **kw: Any) -> Any:
        self.calls.append([])
        raise RuntimeError("boom")
        yield  # pragma: no cover - an async generator


async def test_a_stop_during_a_failures_write_keeps_the_report_with_it() -> None:
    """The failed run is saving what it showed when the user stops it: the
    stop's report follows that write, inside what a follow-up waits for."""
    agent = Agent(name="bot", model=_Fails([]))
    deps = create_app(agent, store=ChatStore.in_memory(), titles=False).state.deps
    await deps.store.upsert("s10", agent="bot", title="chat")
    append, saving, release = deps.session.append, asyncio.Event(), asyncio.Event()

    async def gated(sid: str, entries: Any, **kw: Any) -> Any:
        if not saving.is_set():
            saving.set()
            await release.wait()
        return await append(sid, entries, **kw)

    deps.session.append = gated
    await _start(deps, agent, "s10", "go")
    await asyncio.wait_for(saving.wait(), 5)
    deps.supervisor.get("s10").inject("[subagent t1] findings", origin="subagent")
    deps.supervisor.cancel("s10")
    release.set()
    await deps.supervisor.settle("s10")  # what a follow-up's start waits for
    entries = await deps.session.load("s10")
    assert entries[-1] == InputEntry(
        role="user", content="[subagent t1] findings", origin="subagent"
    )


async def test_without_a_checkpointer_a_stops_report_comes_after_the_run() -> None:
    """The loop may still store the stopped leg itself: the report is kept
    once the run is over, below whatever it stored."""
    from lovia.stores.session import InMemorySession

    entered, release = asyncio.Event(), asyncio.Event()

    class Gated(ScriptedProvider):
        async def stream(self, entries: Any, **kw: Any) -> Any:
            entered.set()
            await release.wait()
            async for delta in super().stream(entries, **kw):
                yield delta

    agent = Agent(name="bot", model=Gated([text("the answer")]))
    store = ChatStore(InMemorySession(), meta_path=":memory:")
    deps = create_app(agent, store=store, titles=False).state.deps
    await deps.store.upsert("s11", agent="bot", title="chat")
    await _start(deps, agent, "s11", "go")
    await asyncio.wait_for(entered.wait(), 5)
    deps.supervisor.get("s11").inject("[subagent t1] findings", origin="subagent")
    deps.supervisor.cancel("s11")  # during the final answer: the run completes
    release.set()
    await _settled(deps, "s11")
    entries = await deps.session.load("s11")
    assert isinstance(entries[-2], AssistantTextEntry)  # the leg, stored by the loop
    assert entries[-1] == InputEntry(
        role="user", content="[subagent t1] findings", origin="subagent"
    )


async def test_a_shutdown_leaves_the_unread_report_with_the_run_it_cut() -> None:
    """The cut run stays resumable, and the report it had not read was
    dropped with its mailbox: it waits on the run's record instead, and the
    run reads it, once, when it is resumed after the restart."""
    from lovia.web.waiting import find_interrupted, resume_interrupted

    wait, entered, release = _gated_tool()
    provider = ScriptedProvider([call("wait", {}), text("noted")])
    agent = Agent(name="bot", model=provider, tools=[wait])
    store = ChatStore.in_memory()
    deps = create_app(agent, store=store, titles=False).state.deps
    await deps.store.upsert("s12", agent="bot", title="chat")
    await _start(deps, agent, "s12", "go")
    await asyncio.wait_for(entered.wait(), 5)
    deps.supervisor.get("s12").inject("[subagent t1] findings", origin="subagent")
    closing = asyncio.create_task(deps.supervisor.shutdown(grace=5.0))
    await asyncio.sleep(0)  # the run is told to stop, then its tool returns
    release.set()
    await closing

    (record,) = await store.list_runs()
    assert record.status == "interrupted"
    assert [e["content"] for e in record.waiting_for["queued"]] == [
        "[subagent t1] findings"
    ]
    assert await store.session.load("s12") == []

    again = create_app(agent, store=store, titles=False).state.deps  # the restart
    interrupted = await find_interrupted(again, "s12")
    assert interrupted is not None
    await resume_interrupted(again, "s12", interrupted, message="go on")

    async def finished() -> bool:
        return [r.status for r in await store.list_runs()] == ["completed"]

    await _poll(finished)
    said = [str(m.content) for m in provider.calls[-1] if m.role == "user"]
    assert said == ["go", "[subagent t1] findings", "go on"]
