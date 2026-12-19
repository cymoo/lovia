"""A run cut off by a limit or a failure is still the chat's run: the next
message continues it, with its limits counted afresh, and opening the chat
doesn't resume it on its own."""

from __future__ import annotations

import json
import time

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, tool  # noqa: E402
from lovia.checkpointer import RunSnapshot  # noqa: E402
from lovia.exceptions import ProviderError  # noqa: E402
from lovia.messages import Usage  # noqa: E402
from lovia.plugins.todo import Todo  # noqa: E402
from lovia.reliability import RetryPolicy, RunBudget  # noqa: E402
from lovia.web.scheduler import Scheduler  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402
from lovia.web.subagents import subagent_deliver  # noqa: E402
from lovia.web.supervisor import _counted_from  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_scheduler import _row  # noqa: E402
from .test_subagents import _report  # noqa: E402
from .test_supervisor import _client, _wait_run  # noqa: E402
from .test_web import _app, _parse_sse  # noqa: E402

TASK = "do the 3-step task"


class _Flaky(ScriptedProvider):
    """A script that may hold an exception: raised in that call's place."""

    def _pop(self, input):  # type: ignore[no-untyped-def]
        turn = super()._pop(input)
        if isinstance(turn, BaseException):
            raise turn
        return turn


def _gateway_down() -> ProviderError:
    err = ProviderError("upstream gateway restarting")
    err.status_code, err.retryable = 502, True
    return err


def _todos(*states: str) -> dict:
    return {
        "todos": [
            {"content": f"step {i + 1}", "status": s} for i, s in enumerate(states)
        ]
    }


async def _stream(ac, path, **kw) -> list[tuple[str, dict]]:
    lines: list[str] = []
    async with ac.stream("POST", path, **kw) as res:
        async for line in res.aiter_lines():
            lines.append(line)
    return _parse_sse("\n".join(lines))


def _saw(messages, needle: str) -> bool:
    """Whether the conversation (not the system prompt) holds ``needle``."""
    return any(
        needle in json.dumps(m.__dict__, default=str, ensure_ascii=False)
        for m in messages
        if m.role != "system"
    )


def _outage_agent(after: list) -> tuple[Agent, _Flaky]:
    provider = _Flaky(
        [
            call("todo_write", _todos("in_progress", "pending", "pending")),
            call("todo_write", _todos("completed", "in_progress", "pending")),
            _gateway_down(),
            *after,
        ]
    )
    return Agent(name="bot", model=provider, plugins=[Todo()]), provider


async def _cut_by_outage(ac, store) -> str:
    """Run until step 2 is in progress, then lose the gateway."""
    evs = await _stream(
        ac, "/api/chat/stream", json={"message": TASK, "session_id": "s1"}
    )
    await _wait_run(ac, "s1", gone=True)
    assert [e for e, _ in evs][-1] == "run_failed"
    rid = await store.get_active_run_id("s1")
    snap = await store.checkpointer.load(rid)
    assert snap is not None and snap.status == "interrupted"
    return rid


async def test_a_message_continues_a_run_cut_off_by_an_outage() -> None:
    """User A: "continue" after the gateway came back picks the run up at
    step 2 — the model sees the task and its todo progress, once."""
    agent, provider = _outage_agent([text("carrying on with step 2")])
    store = ChatStore.in_memory()
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    async with _client(app) as ac:
        rid = await _cut_by_outage(ac, store)
        # Opening the chat shows a notice, not a reconnect pointer.
        detail = (await ac.get("/api/sessions/s1")).json()
        assert detail["active_run_id"] is None
        assert detail["waiting"]["kind"] == "message"
        assert detail["waiting"]["reason"] == "error"
        assert "gateway" in detail["waiting"]["error"]
        # The code its error frame carried; a run to continue is no last_error.
        assert detail["waiting"]["code"] == "provider_error"
        assert detail["last_error"] is None

        evs = await _stream(
            ac, "/api/chat/stream", json={"message": "继续", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", gone=True)
    kinds = [e for e, _ in evs]
    assert kinds[-1] == "run_completed"
    assert "snapshot" in kinds and "input_injected" in kinds
    seen = provider.calls[-1]
    assert _saw(seen, "todo_write") and _saw(seen, "[~] step 2")  # its progress
    users = [m.content for m in seen if m.role == "user"]
    assert users == [TASK, "继续"]  # the task once, then the message
    assert await store.checkpointer.load(rid) is None  # finished into the chat
    kept = repr(await store.session.load("s1"))
    assert "todo_write" in kept and "carrying on" in kept


async def test_a_reconnect_does_not_resume_a_run_cut_off_by_an_outage() -> None:
    agent, provider = _outage_agent([])
    store = ChatStore.in_memory()
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    async with _client(app) as ac:
        rid = await _cut_by_outage(ac, store)
        calls = len(provider.calls)
        res = await ac.post("/api/chat/reconnect", params={"session_id": "s1"})
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "run_interrupted"
    assert len(provider.calls) == calls  # nothing spent
    assert await store.checkpointer.load(rid) is not None


async def test_a_report_waits_while_a_card_answer_is_claimed(monkeypatch) -> None:
    """A suspended run whose card was just answered reads "running" before
    its resume registers: a report then waits for it, never continues the
    run in the answer's place."""
    from lovia.web import notify

    agent, provider = _outage_agent([text("never")])
    store = ChatStore.in_memory()
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    deps = app.state.deps
    async with _client(app) as ac:
        rid = await _cut_by_outage(ac, store)
        calls = len(provider.calls)
        real_latest = store.latest_runs

        async def claimed(sids):  # type: ignore[no-untyped-def]
            rows = await real_latest(sids)
            return {sid: row._replace(status="running") for sid, row in rows.items()}

        resumes: list[object] = []

        async def resume(**kwargs):  # type: ignore[no-untyped-def]
            resumes.append(kwargs)

        monkeypatch.setattr(store, "latest_runs", claimed)
        monkeypatch.setattr(deps.supervisor, "start_resume", resume)
        monkeypatch.setattr(notify, "_RETRY_DELAYS", (0.0, 0.0))
        await subagent_deliver(deps)(_report("s1"))
    assert resumes == [] and len(provider.calls) == calls  # nothing resumed
    assert await store.get_active_run_id("s1") == rid


async def test_a_resume_never_bypasses_a_card_it_meets(monkeypatch) -> None:
    """Resumed by someone else and suspended on a card while this resume's
    hook ran (same checkpoint): it leaves that run to the card's queue."""
    from lovia.web import waiting

    agent, provider = _outage_agent([text("never")])
    store = ChatStore.in_memory()
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    deps = app.state.deps
    async with _client(app) as ac:
        rid = await _cut_by_outage(ac, store)
        found = await waiting.find_interrupted(deps, "s1")
        assert found is not None
        calls = len(provider.calls)

        async def a_card(deps, sid):  # type: ignore[no-untyped-def]
            return object()

        monkeypatch.setattr(waiting, "find_waiting", a_card)
        resumed = await waiting.resume_interrupted(
            deps, "s1", found, message="news", origin="subagent"
        )
    assert resumed is None and len(provider.calls) == calls
    snap = await store.checkpointer.load(rid)
    assert snap is not None and snap.status == "interrupted"


@pytest.mark.parametrize("stream", [True, False])
async def test_a_message_that_loses_the_race_to_an_interruption_is_refused(
    monkeypatch, stream: bool
) -> None:
    """The route looked before the run was cut off (its hook was running):
    start() refuses rather than orphan the run, and the run stays the
    chat's — the next message continues it. (Continuing it from here would
    run the hook a second time for one message.)"""
    from lovia.web.api import chat as chat_api

    agent, provider = _outage_agent([text("carrying on with step 2")])
    store = ChatStore.in_memory()
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    supervisor = app.state.deps.supervisor
    async with _client(app) as ac:
        rid = await _cut_by_outage(ac, store)
        real_find, real_start = chat_api.find_interrupted, supervisor.start
        started = False

        async def find(deps, sid):  # type: ignore[no-untyped-def]
            return await real_find(deps, sid) if started else None

        async def start(*args, **kwargs):  # type: ignore[no-untyped-def]
            nonlocal started
            started = True
            return await real_start(*args, **kwargs)

        monkeypatch.setattr(chat_api, "find_interrupted", find)
        monkeypatch.setattr(supervisor, "start", start)
        calls = len(provider.calls)
        body = {"message": "继续", "session_id": "s1"}
        path = "/api/chat/stream" if stream else "/api/chat"
        res = await ac.post(path, json=body)
        assert started
        assert res.status_code == 409
        assert res.json()["detail"]["code"] == "run_interrupted"
        assert len(provider.calls) == calls  # nothing ran
        assert await store.get_active_run_id("s1") == rid  # still the chat's run

        monkeypatch.undo()  # sent again, it continues the run
        evs = await _stream(ac, "/api/chat/stream", json=body)
        await _wait_run(ac, "s1", gone=True)
    assert [e for e, _ in evs][-1] == "run_completed"
    users = [m.content for m in provider.calls[-1] if m.role == "user"]
    assert users == [TASK, "继续"]


async def test_a_schedule_skips_a_chat_whose_run_was_cut_off() -> None:
    """A fire into the chat would orphan the run's work, and continuing it
    unattended could hit the same wall on every fire: it is skipped, said so,
    and the run stays the chat's to continue."""
    agent, provider = _outage_agent([])
    store = ChatStore.in_memory()
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    sched = Scheduler(app.state.deps)
    async with _client(app) as ac:
        rid = await _cut_by_outage(ac, store)
        calls = len(provider.calls)
        now = time.time()
        await store.add_schedule(
            _row(id="sc", agent="bot", session_id="s1", next_fire=now - 1, now=now)
        )
        await sched.run_due()
    assert len(provider.calls) == calls  # no run started
    assert await store.get_active_run_id("s1") == rid  # still the chat's run
    snap = await store.checkpointer.load(rid)
    assert snap is not None and snap.status == "interrupted"
    skipped = [r for r in await store.list_runs(source="schedule:sc")]
    assert [r.status for r in skipped] == ["skipped"]
    assert "interrupted" in (skipped[0].error or "")


async def test_a_task_report_continues_a_run_cut_off_by_an_outage(
    monkeypatch,
) -> None:
    """The report is the chat's next message: it continues the run, which
    still knows its task and progress — a fresh run would see neither."""
    agent, provider = _outage_agent([text("noted; carrying on with step 2")])
    store = ChatStore.in_memory()
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    supervisor = app.state.deps.supervisor
    real_resume, sources = supervisor.start_resume, []

    async def resume(**kwargs):  # type: ignore[no-untyped-def]
        sources.append(kwargs.get("source"))
        return await real_resume(**kwargs)

    monkeypatch.setattr(supervisor, "start_resume", resume)
    async with _client(app) as ac:
        rid = await _cut_by_outage(ac, store)
        news = "[subagent t1: done] news"
        await subagent_deliver(app.state.deps)(_report("s1", text=news))
        await _wait_run(ac, "s1", gone=True)
    # Said as a report's run, so an open chat reloads what it added.
    assert sources == ["subagent-report:t1"]
    seen = provider.calls[-1]
    assert _saw(seen, TASK) and _saw(seen, "[~] step 2") and _saw(seen, news)
    assert await store.checkpointer.load(rid) is None  # finished into the chat
    entries = await store.session.load("s1")
    (report,) = [e for e in entries if getattr(e, "content", None) == news]
    assert report.origin == "subagent"  # shown as a report, not as the user


@tool
async def noop() -> str:
    """Do nothing."""
    return "ok"


async def test_a_message_continues_a_run_cut_off_by_max_turns() -> None:
    """User B: the message continues *this* chat's run with fresh turns, even
    under the limit it hit — no restart, no raised limit needed."""
    store = ChatStore.in_memory()
    provider = ScriptedProvider(
        [
            call("noop", {}, call_id="c1"),
            call("noop", {}, call_id="c2"),
            call("noop", {}, call_id="c3"),
            text("finished"),
        ]
    )
    app = _app(
        Agent(name="bot", model=provider, tools=[noop]), store=store, max_turns=2
    )
    async with _client(app) as ac:
        evs = await _stream(
            ac, "/api/chat/stream", json={"message": "long task", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", gone=True)
        assert [d["code"] for e, d in evs if e == "run_failed"] == ["max_turns"]
        detail = (await ac.get("/api/sessions/s1")).json()
        assert detail["waiting"]["reason"] == "max_turns"
        assert detail["active_run_id"] is None

        evs = await _stream(
            ac, "/api/chat/stream", json={"message": "go on", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", gone=True)
    assert [e for e, _ in evs][-1] == "run_completed"
    seen = provider.calls[-1]
    assert _saw(seen, "c1") and _saw(seen, "c3")  # the same run, carried on
    assert [m.content for m in seen if m.role == "user"] == ["long task", "go on"]


async def _cut_by_max_turns(ac, sid: str = "s1") -> None:
    await _stream(
        ac, "/api/chat/stream", json={"message": "long task", "session_id": sid}
    )
    await _wait_run(ac, sid, gone=True)


async def test_an_agent_served_under_another_key_is_continued() -> None:
    """The run's record keeps the registry key ("alpha"); the snapshot names
    the agent ("bot") — the message still continues the run."""
    store = ChatStore.in_memory()
    provider = ScriptedProvider(
        [call("noop", {}, call_id="c1"), call("noop", {}, call_id="c2"), text("ok")]
    )
    agent = Agent(name="bot", model=provider, tools=[noop])
    app = _app({"alpha": agent}, store=store, max_turns=1)
    async with _client(app) as ac:
        await _cut_by_max_turns(ac)
        evs = await _stream(
            ac, "/api/chat/stream", json={"message": "go on", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", gone=True)
    assert "snapshot" in [e for e, _ in evs]  # resumed, not started afresh
    assert _saw(provider.calls[-1], "c1")


async def test_a_queued_message_is_not_read_by_an_interrupted_run() -> None:
    store = ChatStore.in_memory()
    provider = ScriptedProvider([call("noop", {}, call_id="c1"), text("ok")])
    app = _app(
        Agent(name="bot", model=provider, tools=[noop]), store=store, max_turns=1
    )
    async with _client(app) as ac:
        await _cut_by_max_turns(ac)
        rid = await store.get_active_run_id("s1")
        res = await ac.post(
            "/api/chat/stream",
            json={"message": "next", "session_id": "s1", "busy": "reject"},
        )
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "run_interrupted"
    assert await store.checkpointer.load(rid) is not None


async def test_a_continuing_message_is_held_to_the_run_cap() -> None:
    """Continuing a run is new work: at the cap it is refused (429), the
    interrupted run left as it was."""
    import asyncio

    from .test_supervisor import _blocking_tool, _spawn

    store = ChatStore.in_memory()
    release = asyncio.Event()
    provider = ScriptedProvider(
        [
            call("noop", {}, call_id="c1"),  # s1, cut by max_turns=1
            call("block", {}, call_id="b1"),  # s2 holds the one slot
        ]
    )
    agent = Agent(name="bot", model=provider, tools=[noop, _blocking_tool(release)])
    app = _app(agent, store=store, max_turns=1, max_background_runs=1)
    async with _client(app) as ac:
        await _cut_by_max_turns(ac)
        rid = await store.get_active_run_id("s1")
        other, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s2"}
        )
        await _wait_run(ac, "s2")
        res = await ac.post(
            "/api/chat/stream", json={"message": "go on", "session_id": "s1"}
        )
        assert res.status_code == 429
        assert await store.get_active_run_id("s1") == rid
        assert await store.checkpointer.load(rid) is not None
        release.set()
        await asyncio.wait_for(other, timeout=5)


async def test_a_run_cut_off_by_a_shutdown_still_reconnects() -> None:
    """A shutdown's cut is not the person's to answer: the pointer stays, and
    opening the chat resumes the run as before."""
    from lovia.checkpointer import RunHead
    from lovia.transcript import InputEntry

    store = ChatStore.in_memory()
    await store.upsert("s1", agent="bot")
    await store.checkpointer.append(
        "run-1",
        [InputEntry(role="user", content="q")],
        RunHead(
            agent_name="bot",
            usage=Usage(),
            turns=1,
            status="interrupted",
            error={"type": "RunCancelled", "message": "server shutting down"},
        ),
    )
    await store.set_active_run_id("s1", "run-1")
    app = _app(
        Agent(name="bot", model=ScriptedProvider([text("resumed")])), store=store
    )
    async with _client(app) as ac:
        detail = (await ac.get("/api/sessions/s1")).json()
        assert detail["active_run_id"] == "run-1" and detail["waiting"] is None
        evs = await _stream(ac, "/api/chat/reconnect", params={"session_id": "s1"})
    assert [e for e, _ in evs][-1] == "run_completed"


def test_a_continued_runs_budget_counts_from_where_it_stopped() -> None:
    snap = RunSnapshot(
        run_id="r",
        agent_name="a",
        entries=[],
        usage=Usage(input_tokens=100, output_tokens=20),
        turns=3,
        tool_calls=4,
        elapsed=7.5,
    )
    budget = RunBudget(
        max_input_tokens=1000,
        max_total_tokens=None,
        max_tool_calls=5,
        max_seconds=60,
    )
    fresh = _counted_from(budget, snap)
    assert fresh is not None and fresh is not budget
    assert fresh.max_input_tokens == 1100
    assert fresh.max_output_tokens is None and fresh.max_total_tokens is None
    assert fresh.max_tool_calls == 9
    assert fresh.max_seconds == 67.5
    assert _counted_from(None, snap) is None
    # A pending call replays (and counts) again: it is not carried.
    from lovia.transcript import ToolCallEntry

    pending = RunSnapshot(
        run_id="p",
        agent_name="a",
        entries=[ToolCallEntry(call_id="x", name="noop", arguments="{}")],
        usage=Usage(),
        turns=1,
        tool_calls=4,
    )
    assert _counted_from(budget, pending).max_tool_calls == 8  # type: ignore[union-attr]


async def test_a_message_for_a_run_that_stops_meanwhile_continues_it(
    monkeypatch,
) -> None:
    """The live run a message came to join stops at its limit while the
    request is under way: the message continues it, not a fresh run that
    would drop its checkpoint."""
    store = ChatStore.in_memory()
    provider = ScriptedProvider(
        [call("noop", {}, call_id="c1"), call("noop", {}, call_id="c2"), text("ok")]
    )
    app = _app(
        Agent(name="bot", model=provider, tools=[noop]), store=store, max_turns=1
    )
    async with _client(app) as ac:
        await _cut_by_max_turns(ac)
        # Seen live when the request decides; stopped by the time it acts.
        supervisor = app.state.deps.supervisor
        real_get, upsert = supervisor.get, store.upsert
        state = {"live": True}

        def get(sid):
            return object() if state["live"] else real_get(sid)

        async def upsert_then_stop(*a, **k):
            state["live"] = False
            return await upsert(*a, **k)

        monkeypatch.setattr(supervisor, "get", get)
        monkeypatch.setattr(store, "upsert", upsert_then_stop)
        evs = await _stream(
            ac, "/api/chat/stream", json={"message": "go on", "session_id": "s1"}
        )
        monkeypatch.undo()
        await _wait_run(ac, "s1", gone=True)
    assert "snapshot" in [e for e, _ in evs]  # resumed
    assert _saw(provider.calls[-1], "c1")  # with the run's work


async def _cut_off_by_shutdown(
    store: ChatStore, *, key: str, name: str, why: str = "RunCancelled"
) -> None:
    """Chat ``s1``'s run of the agent served as ``key`` (``Agent.name``
    ``name``), as a shutdown leaves it: a record, a checkpoint, a pointer.
    ``why``: the exception that cut it, when it was no shutdown."""
    from lovia.checkpointer import RunHead
    from lovia.transcript import InputEntry
    from lovia.web.store import RunRow

    await store.upsert("s1", agent=key)
    await store.start_run(
        RunRow(
            id="run-1",
            session_id="s1",
            agent=key,
            source="user",
            status="interrupted",
            error="cancelled",
            started_at=time.time(),
            finished_at=None,
            usage=None,
        )
    )
    await store.checkpointer.append(
        "run-1",
        [InputEntry(role="user", content="q")],
        RunHead(
            agent_name=name,
            usage=Usage(),
            turns=1,
            status="interrupted",
            error={"type": why, "message": "server shutting down"},
        ),
    )
    await store.set_active_run_id("s1", "run-1")


async def test_a_reconnect_finds_the_agent_by_the_key_it_is_served_under() -> None:
    """A checkpoint names the agent by ``Agent.name``; served under another
    key, the run was refused as unregistered and its checkpoint deleted."""
    store = ChatStore.in_memory()
    await _cut_off_by_shutdown(store, key="alpha", name="bot")
    provider = ScriptedProvider([text("resumed")])
    app = _app({"alpha": Agent(name="bot", model=provider)}, store=store)
    async with _client(app) as ac:
        evs = await _stream(ac, "/api/chat/reconnect", params={"session_id": "s1"})
    assert [e for e, _ in evs][-1] == "run_completed"
    assert len(provider.calls) == 1


async def test_a_reconnect_resumes_on_the_chats_agent_not_its_namesake() -> None:
    """Two served agents cloned from one share its name, which is also the
    first one's key: the second's run must not resume on the first."""
    store = ChatStore.in_memory()
    await _cut_off_by_shutdown(store, key="smart", name="assistant")
    base = Agent(name="assistant")
    first = ScriptedProvider([text("wrong agent")])
    smart = ScriptedProvider([text("resumed")])
    app = _app(
        {"assistant": base.clone(model=first), "smart": base.clone(model=smart)},
        store=store,
    )
    async with _client(app) as ac:
        evs = await _stream(ac, "/api/chat/reconnect", params={"session_id": "s1"})
    assert [e for e, _ in evs][-1] == "run_completed"
    assert (len(first.calls), len(smart.calls)) == (0, 1)


# -- a message kept while the run is cut off waits with it (#726, #732) ------ #

NEWS = "[subagent t1: done] news"


async def _waiting_with_run(store: ChatStore, sid: str = "s1") -> list[str]:
    """What waits on the record of the chat's run, oldest first."""
    (record,) = await store.list_runs(session_id=sid)
    return [e["content"] for e in (record.waiting_for or {}).get("queued", [])]


def _said(provider: ScriptedProvider) -> list[str]:
    """The non-model messages of the last call, in the order the model read them."""
    return [str(m.content) for m in provider.calls[-1] if m.role == "user"]


async def _kept_in_a_shutdown(deps, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """Deliver the report as a stopping server does: nothing continues."""
    monkeypatch.setattr(deps.supervisor, "_closing", True)
    await subagent_deliver(deps)(_report("s1", text=NEWS))
    monkeypatch.setattr(deps.supervisor, "_closing", False)


async def test_a_report_kept_for_a_cut_off_run_is_read_after_its_turns(
    monkeypatch,
) -> None:
    """#732: kept in the chat, the report sat above the turns still in the
    run's checkpoint, and the resumed run never read it as new."""
    agent, provider = _outage_agent([text("carrying on with step 2")])
    store = ChatStore.in_memory()
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    async with _client(app) as ac:
        await _cut_by_outage(ac, store)
        await _kept_in_a_shutdown(app.state.deps, monkeypatch)
        assert await _waiting_with_run(store) == [NEWS]
        assert NEWS not in repr(await store.session.load("s1"))

        await _stream(
            ac, "/api/chat/stream", json={"message": "继续", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", gone=True)
    # After the run's own turns, before the message that continued it.
    assert _said(provider) == [TASK, NEWS, "继续"]
    entries = await store.session.load("s1")
    kept = [e.content for e in entries if getattr(e, "role", None) == "user"]
    assert kept == [TASK, NEWS, "继续"]
    assert await _waiting_with_run(store) == []


async def test_a_reconnect_reads_what_waited_with_the_run() -> None:
    """A reconnect hands the run no message of its own: it still reads the
    report kept for it (here by a second delivery, which only keeps)."""
    from lovia.steering import Injected
    from lovia.web.notify import redeliver

    store = ChatStore.in_memory()
    await _cut_off_by_shutdown(store, key="bot", name="bot")
    provider = ScriptedProvider([text("resumed")])
    app = _app(Agent(name="bot", model=provider), store=store)
    async with _client(app) as ac:
        await redeliver(app.state.deps, "s1", [Injected(NEWS, "subagent", "again:x")])
        assert await _waiting_with_run(store) == [NEWS]
        assert await store.session.load("s1") == []
        evs = await _stream(ac, "/api/chat/reconnect", params={"session_id": "s1"})
    assert [e for e, _ in evs][-1] == "run_completed"
    assert _said(provider) == ["q", NEWS]


@pytest.mark.parametrize("limit", ["MaxTurnsExceeded", "BudgetExceeded"])
async def test_a_report_does_not_lift_a_limit(limit: str) -> None:
    """#726: a run cut off by a limit waits for a person. A report neither
    continues it nor grants it a fresh allowance; it is read, once, when the
    person's message continues the run."""
    store = ChatStore.in_memory()
    await _cut_off_by_shutdown(store, key="bot", name="bot", why=limit)
    provider = ScriptedProvider([text("carrying on")])
    app = _app(Agent(name="bot", model=provider), store=store)
    async with _client(app) as ac:
        await subagent_deliver(app.state.deps)(_report("s1", text=NEWS))
        assert provider.calls == [] and (await ac.get("/api/runs")).json() == []
        assert await _waiting_with_run(store) == [NEWS]
        assert await store.session.load("s1") == []

        await _stream(
            ac, "/api/chat/stream", json={"message": "go on", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", gone=True)
    assert _said(provider) == ["q", NEWS, "go on"]


async def test_a_discarded_run_takes_what_waited_with_it(monkeypatch) -> None:
    """Cleared instead of continued, the run's own turns go, the call that
    spawned the task among them: its report goes with them."""
    agent, provider = _outage_agent([text("a fresh start")])
    store = ChatStore.in_memory()
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    async with _client(app) as ac:
        await _cut_by_outage(ac, store)
        await _kept_in_a_shutdown(app.state.deps, monkeypatch)
        assert await _waiting_with_run(store) == [NEWS]
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        await _stream(
            ac, "/api/chat/stream", json={"message": "anew", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", gone=True)
    assert _said(provider) == ["anew"]
    assert NEWS not in repr(await store.session.load("s1"))


async def test_a_report_does_not_lift_a_limit_met_while_it_was_checked() -> None:
    """The report set out to continue a run a failure cut. While its
    run_deps hook ran, the person continued that run and it met its turn
    limit: the report waits with it, and grants no fresh allowance."""
    from lovia.checkpointer import RunHead

    store = ChatStore.in_memory()
    await _cut_off_by_shutdown(store, key="bot", name="bot", why="ProviderError")

    async def meanwhile(trigger) -> None:  # type: ignore[no-untyped-def]
        if trigger.source.startswith("subagent-report"):
            await store.checkpointer.append(
                "run-1",
                [],
                RunHead(
                    agent_name="bot",
                    usage=Usage(),
                    turns=2,
                    status="interrupted",
                    error={"type": "MaxTurnsExceeded", "message": "out of turns"},
                ),
            )

    provider = ScriptedProvider([text("never")])
    app = _app(Agent(name="bot", model=provider), store=store, run_deps=meanwhile)
    async with _client(app) as ac:
        await subagent_deliver(app.state.deps)(_report("s1", text=NEWS))
        assert (await ac.get("/api/runs")).json() == []
    assert provider.calls == []
    assert await _waiting_with_run(store) == [NEWS]
