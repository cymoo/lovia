"""Integration tests for the run supervisor: detach, re-attach, cancel, cap.

httpx's ASGITransport buffers the whole SSE body, so a blocked run is consumed
in a concurrent task while the test drives release/approve/cancel from the main
flow (the same shape as the approval test in ``test_web``).
"""

from __future__ import annotations

import asyncio
import contextlib
import time

import pytest

pytest.importorskip("fastapi")

import httpx  # noqa: E402

from lovia import Agent, Mailbox, Runner, events, tool  # noqa: E402
from lovia.checkpointer import RunHead  # noqa: E402
from lovia.exceptions import ProviderError  # noqa: E402
from lovia.messages import AssistantTurn, ToolCall, Usage  # noqa: E402
from lovia.reliability import RetryPolicy, RunBudget  # noqa: E402
from lovia.context.policy import CompactionRequest, ContextResult  # noqa: E402
from lovia.session import NOTICE_META_KEY, STATE_META_KEY, TIMING_META_KEY  # noqa: E402
from lovia.transcript import InputEntry, TextDelta, ToolResultEntry  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_subagents import GatedProvider  # noqa: E402
from .test_web import _app, _parse_sse  # noqa: E402


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


def _blocking_tool(release: asyncio.Event):
    @tool
    async def block() -> str:
        """Block until the test releases it."""
        await release.wait()
        return "unblocked"

    return block


async def _finish_through_a_stop(release: asyncio.Event) -> None:
    """Wait for ``release`` even through a cut, then let the cut go on: a
    tool with a step it must finish. A stop cuts running tools at once, so
    this is what keeps a stopped run winding down until the test says so."""
    cut = False
    while not release.is_set():
        try:
            await release.wait()
        except asyncio.CancelledError:
            cut = True
    if cut:
        raise asyncio.CancelledError


def _finishing_tool(release: asyncio.Event):
    @tool
    async def block() -> str:
        """Block until the test releases it, even through a stop."""
        await _finish_through_a_stop(release)
        return "unblocked"

    return block


def _spawn(ac, path, *, params=None, json=None):
    """Consume an SSE endpoint in a task; returns (task, lines)."""
    lines: list[str] = []

    async def run() -> None:
        async with ac.stream("POST", path, params=params, json=json) as res:
            async for line in res.aiter_lines():
                lines.append(line)

    return asyncio.create_task(run()), lines


async def _wait_run(ac, sid, *, status=None, gone=False):
    for _ in range(250):
        runs = (await ac.get("/api/runs")).json()
        match = next((r for r in runs if r["session_id"] == sid), None)
        if gone and match is None:
            return None
        if (
            not gone
            and match is not None
            and (status is None or match["status"] == status)
        ):
            return match
        await asyncio.sleep(0.02)
    raise AssertionError(
        f"run condition not met (sid={sid}, status={status}, gone={gone})"
    )


async def _kill(task) -> None:
    task.cancel()
    # Only swallow the expected cancellation — a timeout (hung task) or an
    # unexpected error should surface and fail the test, not be hidden.
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=3)


async def _wait_session_entries(store, sid, *, timeout=5.0):
    """Poll until the session holds persisted entries.

    A failed run's terminal persist runs in the run task's ``finally``, after
    the controller is evicted — so a test can't sync on ``_wait_run(gone=True)``
    for it. (A user stop is saved by the time the cancel endpoint returns.)
    """
    for _ in range(int(timeout / 0.02)):
        entries = await store.session.load(sid)
        if entries:
            return entries
        await asyncio.sleep(0.02)
    raise AssertionError(f"session {sid} never persisted any entries")


async def _wait_calls(provider, n, *, timeout=5.0):
    """Poll until the scripted provider has been called at least ``n`` times."""
    for _ in range(int(timeout / 0.02)):
        if len(provider.calls) >= n:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"provider reached {len(provider.calls)} calls, wanted {n}")


class _ScriptThenFail(ScriptedProvider):
    """Replay the script, then raise a non-retryable :class:`ProviderError` on the
    next model call — a 'failed', non-resumable run end (not a clean cancel)."""

    async def stream(self, entries, *, tools=None, response_format=None, settings=None):
        if not self._script:
            err = ProviderError("scripted non-retryable failure")
            err.retryable = False
            raise err
        async for delta in super().stream(
            entries, tools=tools, response_format=response_format, settings=settings
        ):
            yield delta


@pytest.mark.asyncio
async def test_run_survives_disconnect_and_completes_headless() -> None:
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    app = _app(agent)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1")  # the supervised run came alive
        await _kill(task)  # DISCONNECT
        await _wait_run(ac, "s1")  # survived the disconnect (not cancelled)
        release.set()
        await _wait_run(ac, "s1", gone=True)  # ran to completion with no client
        detail = (await ac.get("/api/sessions/s1")).json()
    assert len(provider.calls) == 2
    assert any(
        m["role"] == "assistant" and "done" in str(m.get("content"))
        for m in detail["entries"]
    )


@pytest.mark.asyncio
async def test_reattach_and_co_watch() -> None:
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    app = _app(agent)
    async with _client(app) as ac:
        t0, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1")
        # Two more clients re-attach to the same live run.
        t1, l1 = _spawn(ac, "/api/chat/reconnect", params={"session_id": "s1"})
        t2, l2 = _spawn(ac, "/api/chat/reconnect", params={"session_id": "s1"})
        await asyncio.sleep(0.1)  # let both attach
        release.set()
        await asyncio.wait_for(asyncio.gather(t0, t1, t2), timeout=5)
    for lines in (l1, l2):
        kinds = [e for e, _ in _parse_sse("\n".join(lines))]
        assert "snapshot" in kinds  # authoritative re-attach snapshot
        assert kinds[-1] == "run_completed"


@pytest.mark.asyncio
async def test_a_failed_timing_read_back_still_completes_the_run(monkeypatch) -> None:
    """The timing read-back runs after the answer is saved: failing it costs the
    live footer its duration, never the run its success."""
    store = ChatStore.in_memory()
    append, segments = store.session.append, store.session.segments
    saved = failed = False

    async def appending(*args, **kwargs):
        nonlocal saved
        await append(*args, **kwargs)
        saved = True

    async def flaky(session_id: str):
        nonlocal failed
        if saved and not failed:  # the first read once the answer is saved
            failed = True
            raise OSError("disk hiccup")
        return await segments(session_id)

    monkeypatch.setattr(store.session, "append", appending)
    monkeypatch.setattr(store.session, "segments", flaky)
    provider = ScriptedProvider([text("answer")])
    app = _app(Agent(name="bot", model=provider), store=store)
    async with _client(app) as ac:
        async with ac.stream(
            "POST", "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        ) as res:
            lines = [line async for line in res.aiter_lines()]
    kinds = [e for e, _ in _parse_sse("\n".join(lines))]
    assert failed and kinds[-1] == "run_completed" and "timing" not in kinds
    (rec,) = await store.list_runs(session_id="s1")
    rec = await _wait_record(store, rec.id)
    assert rec.status == "completed" and rec.usage is not None


@pytest.mark.asyncio
async def test_reattach_snapshot_reads_in_order_over_mixed_history() -> None:
    """A segment from before timing ahead of a timed one: the snapshot spreads
    it from the chat's creation, never "now" ahead of the timed run."""
    from lovia.transcript import AssistantTextEntry

    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    store = ChatStore.in_memory()
    await store.upsert("s1", agent="bot")
    meta = await store.get("s1")
    assert meta is not None
    t0 = meta.created_at
    for n, timing in ((0, None), (1, (t0 + 1, t0 + 2))):
        await store.session.append(
            "s1",
            [
                InputEntry(role="user", content=f"q{n}"),
                AssistantTextEntry(content=f"a{n}"),
            ],
            meta=None
            if timing is None
            else {TIMING_META_KEY: {"started_at": timing[0], "finished_at": timing[1]}},
        )
    started_at = time.time()
    app = _app(agent, store=store)
    async with _client(app) as ac:
        t, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_calls(provider, 1)
        r, lines = _spawn(ac, "/api/chat/reconnect", params={"session_id": "s1"})
        await asyncio.sleep(0.1)  # let it attach
        release.set()
        await asyncio.wait_for(asyncio.gather(t, r), timeout=5)
    evs = _parse_sse("\n".join(lines))
    (snap,) = [d for e, d in evs if e == "snapshot"]
    stamps = [m["timestamp"] for m in snap["entries"]]
    assert stamps == sorted(stamps) and t0 <= stamps[0] < t0 + 1
    # The re-attached view gets the finished run's timing — the segment's own.
    (timing,) = [d for e, d in evs if e == "timing"]
    seg = (await store.session.segments("s1"))[-1]
    recorded = (seg.meta or {})[TIMING_META_KEY]
    assert timing == {
        "finished_at": recorded["finished_at"],
        "duration": recorded["finished_at"] - recorded["started_at"],
    }
    assert recorded["started_at"] >= started_at


@pytest.mark.asyncio
async def test_reattach_shows_a_compaction_only_while_it_is_running() -> None:
    compacting, finish, answer = (asyncio.Event() for _ in range(3))

    class _SlowPolicy:
        async def compact(self, req: CompactionRequest) -> ContextResult:
            req.announce_compacting()
            compacting.set()
            await finish.wait()
            return ContextResult(entries=req.entries)

    class _Gated:
        name = "gated"
        model = "fake-model"

        async def stream(self, entries, **kwargs):
            from lovia.transcript import FinishDelta

            await answer.wait()
            yield TextDelta(text="hi")
            yield FinishDelta(reason="stop")

    agent = Agent(name="bot", model=_Gated(), context_policy=_SlowPolicy())
    async with _client(_app(agent)) as ac:
        t0, live = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await asyncio.wait_for(compacting.wait(), timeout=3)
        await asyncio.sleep(0.05)
        t1, during = _spawn(ac, "/api/chat/reconnect", params={"session_id": "s1"})
        await asyncio.sleep(0.1)
        finish.set()
        await asyncio.sleep(0.1)
        t2, after = _spawn(ac, "/api/chat/reconnect", params={"session_id": "s1"})
        await asyncio.sleep(0.1)
        answer.set()
        await asyncio.wait_for(asyncio.gather(t0, t1, t2), timeout=5)

    def flags(lines: list[str]) -> list[bool]:
        return [
            d["active"]
            for e, d in _parse_sse("\n".join(lines))
            if e == "context_compacting"
        ]

    assert flags(live) == [True, False]
    # Joined mid-summary: told so, then told it ended.
    assert flags(during) == [True, False]
    # Joined after: the notice is stale, and its closing frame was never kept.
    assert flags(after) == []


async def test_reattach_replays_a_retry_only_while_it_is_current() -> None:
    from lovia.transcript import FinishDelta, TextDelta

    in_backoff, end_backoff, answer = (asyncio.Event() for _ in range(3))

    class _CutOffOnce:
        """Attempt 1 streams half an answer and drops; attempt 2 waits on the
        test, then answers."""

        name = "cut-off-once"
        model = "fake-model"
        calls = 0

        async def stream(self, entries, **kwargs):
            self.calls += 1
            if self.calls == 1:
                yield TextDelta(text="half")
                raise ProviderError("connection reset", retryable=True)
            await answer.wait()
            yield TextDelta(text="whole")
            yield FinishDelta(reason="stop")

    async def gated_sleep(_delay: float) -> None:
        in_backoff.set()
        await end_backoff.wait()

    provider = _CutOffOnce()
    agent = Agent(
        name="bot", model=provider, retry=RetryPolicy(max_attempts=2, sleep=gated_sleep)
    )
    async with _client(_app(agent)) as ac:
        t0, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await asyncio.wait_for(in_backoff.wait(), timeout=3)
        t1, during = _spawn(ac, "/api/chat/reconnect", params={"session_id": "s1"})
        await asyncio.sleep(0.1)
        end_backoff.set()
        for _ in range(150):  # attempt 2 has begun: its reset is published
            if provider.calls == 2:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.05)
        t2, after = _spawn(ac, "/api/chat/reconnect", params={"session_id": "s1"})
        await asyncio.sleep(0.1)
        answer.set()
        await asyncio.wait_for(asyncio.gather(t0, t1, t2), timeout=5)
    kinds = [e for e, _ in _parse_sse("\n".join(during))]
    # Replayed after the stale partial text, so the client shows the retry.
    assert kinds.count("model_call_retrying") == 1
    assert kinds.index("text_delta") < kinds.index("model_call_retrying")
    # Past the backoff the notice is stale: a later reconnect doesn't get it.
    assert "model_call_retrying" not in [e for e, _ in _parse_sse("\n".join(after))]


@pytest.mark.asyncio
async def test_reattach_replays_a_running_calls_latest_progress_only() -> None:
    from lovia.tools import progress_reporter
    from lovia.tools.progress import PROGRESS_INTERVAL

    reported, release = asyncio.Event(), asyncio.Event()

    @tool
    async def build() -> str:
        """Report twice, then wait for the test."""
        report = progress_reporter()
        report("step 1", 1, 2)
        await asyncio.sleep(PROGRESS_INTERVAL + 0.1)
        report("step 2\nlinking", 2, 2)
        await asyncio.sleep(PROGRESS_INTERVAL + 0.1)
        reported.set()
        await release.wait()
        return "built"

    provider = ScriptedProvider([call("build", {}, call_id="c1"), text("done")])
    async with _client(_app(Agent(name="bot", model=provider, tools=[build]))) as ac:
        t0, live = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await asyncio.wait_for(reported.wait(), timeout=5)
        t1, during = _spawn(ac, "/api/chat/reconnect", params={"session_id": "s1"})
        await asyncio.sleep(0.1)
        release.set()
        await asyncio.wait_for(asyncio.gather(t0, t1), timeout=5)
        t2, after = _spawn(ac, "/api/chat/reconnect", params={"session_id": "s1"})
        await asyncio.wait_for(t2, timeout=5)
    frames = _parse_sse("\n".join(live))
    assert [d["message"] for e, d in frames if e == "tool_call_progress"] == [
        "step 1",
        "step 2\nlinking",
    ]
    replayed = _parse_sse("\n".join(during))
    assert [d for e, d in replayed if e == "tool_call_progress"][0] == {
        "id": "c1",
        "message": "step 2\nlinking",
        "progress": 2,
        "total": 2,
    }
    kinds = [e for e, _ in replayed]
    assert kinds.count("tool_call_progress") == 1
    assert kinds.index("tool_call_started") < kinds.index("tool_call_progress")
    assert kinds.index("tool_call_progress") < kinds.index("tool_call_completed")
    # The replayed card says how long the call has run; the live one began.
    (again,) = [d for e, d in replayed if e == "tool_call_started"]
    assert 2 * PROGRESS_INTERVAL < again["elapsed"] < 5
    assert all("elapsed" not in d for e, d in frames if e == "tool_call_started")
    # Over: nothing of it is replayed.
    after_frames = _parse_sse("\n".join(after))
    assert "tool_call_progress" not in [e for e, _ in after_frames]


@pytest.mark.asyncio
async def test_detached_approval_blocks_then_resolves_on_reattach() -> None:
    @tool(permission="ask")
    async def sensitive() -> str:
        """Sensitive."""
        return "did it"

    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("ack")])
    agent = Agent(name="bot", model=provider, tools=[sensitive])
    app = _app(agent)
    async with _client(app) as ac:
        t0, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", status="blocked_on_approval")  # parked, not denied
        await _kill(t0)  # disconnect while awaiting approval
        await _wait_run(ac, "s1", status="blocked_on_approval")  # still pending

        t1, l1 = _spawn(ac, "/api/chat/reconnect", params={"session_id": "s1"})
        await asyncio.sleep(0.1)  # let it attach (re-emits the pending approval)
        await ac.post(
            "/api/chat/approve",
            json={"session_id": "s1", "call_id": "c1", "decision": "approve"},
        )
        await asyncio.wait_for(t1, timeout=5)
    evs = _parse_sse("\n".join(l1))
    kinds = [e for e, _ in evs]
    assert "approval_required" in kinds  # re-emitted on re-attach
    assert kinds[-1] == "run_completed"
    assert any(
        d.get("output") == "did it" for (e, d) in evs if e == "tool_call_completed"
    )


@pytest.mark.asyncio
async def test_cancel_a_detached_run() -> None:
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    app = _app(agent)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        # Listed live once registered, before turn 1: stop it only once it ran.
        await _wait_calls(provider, 1)
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        release.set()
        await _wait_run(ac, "s1", gone=True)  # cancelled run is gone
        await _kill(task)
    assert len(provider.calls) == 1  # never reached turn 2


@pytest.mark.asyncio
async def test_concurrency_cap_rejects_new_runs() -> None:
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    app = _app(agent, max_background_runs=1)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1")
        r = await ac.post(
            "/api/chat/stream", json={"message": "go", "session_id": "s2"}
        )
        assert r.status_code == 429
        release.set()
        await _kill(task)


@pytest.mark.asyncio
async def test_refused_stream_keeps_the_interrupted_run() -> None:
    """A run left behind that a message can't continue (its agent no longer
    served) is deleted only once a new run has taken the chat: a stream
    refused at the run cap leaves it in place (#254)."""
    store = ChatStore.in_memory()
    await store.upsert("s1", agent="bot")
    await store.checkpointer.append(
        "run-1",
        [InputEntry(role="user", content="q")],
        RunHead(agent_name="gone", usage=Usage(), turns=1, status="interrupted"),
    )
    await store.set_active_run_id("s1", "run-1")
    release = asyncio.Event()
    provider = ScriptedProvider(
        [call("block", {}, call_id="c1"), text("other done"), text("s1 done")]
    )
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    app = _app(agent, store=store, max_background_runs=1)
    async with _client(app) as ac:
        other, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s2"}
        )
        await _wait_run(ac, "s2")  # the one slot is taken
        r = await ac.post(
            "/api/chat/stream", json={"message": "hi", "session_id": "s1"}
        )
        assert r.status_code == 429
        assert await store.checkpointer.load("run-1") is not None
        assert await store.get_active_run_id("s1") == "run-1"

        release.set()
        await asyncio.wait_for(other, timeout=5)
        r = await ac.post(
            "/api/chat/stream", json={"message": "hi", "session_id": "s1"}
        )
    assert r.status_code == 200, r.text
    assert await store.checkpointer.load("run-1") is None  # superseded: dropped


@pytest.mark.asyncio
async def test_configured_supervised_budget_trips_a_run() -> None:
    @tool
    async def noop() -> str:
        """noop."""
        return "ok"

    provider = ScriptedProvider([call("noop", {}, call_id=f"c{i}") for i in range(6)])
    agent = Agent(name="bot", model=provider, tools=[noop])
    app = _app(agent, budget=RunBudget(max_total_tokens=1))
    async with _client(app) as ac:
        lines: list[str] = []
        async with ac.stream(
            "POST", "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        ) as res:
            async for line in res.aiter_lines():
                lines.append(line)
    kinds = [e for e, _ in _parse_sse("\n".join(lines))]
    assert "run_failed" in kinds  # budget exceeded surfaced as a clean error
    assert len(provider.calls) <= 2


def test_configured_budget_is_copied_per_run() -> None:
    # A configured ``budget`` is a template: ``fresh_budget`` hands each run its
    # own copy, so a RunBudget's wall-clock/tool-call state never bleeds across
    # runs (the failure mode when one instance was passed to every run).
    agent = Agent(name="bot", model=ScriptedProvider([text("hi")]))
    deps = _app(agent, budget=RunBudget(max_tool_calls=3)).state.deps
    a, b = deps.fresh_budget(), deps.fresh_budget()
    assert a is not b and a is not deps.budget  # a fresh copy per run...
    assert a.max_tool_calls == 3  # ...with the configured limits preserved
    assert _app(agent).state.deps.fresh_budget() is None  # unset -> unbounded


@pytest.mark.asyncio
async def test_restart_reconnect_resumes_from_checkpoint() -> None:
    from lovia.checkpointer import RunHead
    from lovia.messages import Usage
    from lovia.transcript import AssistantTextEntry, InputEntry

    store = ChatStore.in_memory()
    sid = "s1"
    # Prior history + an interrupted run in the checkpoint (no live controller —
    # as if the process restarted with an empty supervisor). The history mixes
    # a segment from before timing with a timed one after it.
    await store.upsert(sid, agent="bot")
    # Created 100 s ago, so every time below is in the past.
    t0 = time.time() - 100
    await store._write(
        "UPDATE chat_sessions SET created_at = ? WHERE id = ?", (t0, sid)
    )
    await store.session.append(
        sid,
        [InputEntry(role="user", content="q0"), AssistantTextEntry(content="a0")],
    )
    await store.session.append(
        sid,
        [InputEntry(role="user", content="q1"), AssistantTextEntry(content="a1")],
        meta={TIMING_META_KEY: {"started_at": t0 + 60, "finished_at": t0 + 70}},
    )
    await store.checkpointer.append(
        "run-1",
        [InputEntry(role="user", content="q2")],
        RunHead(
            agent_name="bot",
            usage=Usage(),
            turns=1,
            status="interrupted",
            started_at=t0 + 80,
        ),
    )
    await store.set_active_run_id(sid, "run-1")

    provider = ScriptedProvider([text("resumed-answer")])
    app = _app(Agent(name="bot", model=provider), store=store)
    async with _client(app) as ac:
        lines: list[str] = []
        async with ac.stream(
            "POST", "/api/chat/reconnect", params={"session_id": sid}
        ) as res:
            async for line in res.aiter_lines():
                lines.append(line)
    evs = _parse_sse("\n".join(lines))
    kinds = [e for e, _ in evs]
    assert kinds[-1] == "run_completed"
    assert (
        "".join(d["delta"] for (e, d) in evs if e == "text_delta") == "resumed-answer"
    )
    # A resume opens with a snapshot, exactly like a re-attach: session history
    # spliced with the checkpoint's own entries, which is the same view
    # ``_session_view`` just served. Without it the client had nothing to anchor
    # the continuation to and started a second bubble for one run.
    snaps = [d for (e, d) in evs if e == "snapshot"]
    assert kinds[1] == "snapshot", kinds  # after `session`, before any run event
    assert [(m["role"], m["content"]) for m in snaps[0]["entries"]] == [
        ("user", "q0"),
        ("assistant", "a0"),
        ("user", "q1"),
        ("assistant", "a1"),
        ("user", "q2"),
    ]
    # Times read in order: the untimed history from the chat's creation up to
    # the timed run, not "now" ahead of it.
    stamps = [m["timestamp"] for m in snaps[0]["entries"]]
    assert stamps == sorted(stamps) and t0 <= stamps[0] < t0 + 60
    # The resumed run is timed live from its original start, as on reload.
    (timing,) = [d for (e, d) in evs if e == "timing"]
    assert timing["duration"] == timing["finished_at"] - (t0 + 80)
    # The record is keyed by the snapshot's run_id (via resolved_run_id), so the
    # resumed run finalizes ONE row under the original id — no duplicate.
    rec = await _wait_record(store, "run-1")
    assert rec.status == "completed"
    assert [r.id for r in await store.list_runs(session_id=sid)] == ["run-1"]


@pytest.mark.asyncio
async def test_resume_snapshot_carries_the_pending_tool_call() -> None:
    """The snapshot must include the call the resumed run is about to drain.

    ``_drain_pending_calls`` re-announces those calls over ``tool_call``, and
    the client reconciles them against cards it has already drawn. If the
    snapshot omitted the call, the client would draw a second card for it and
    strand the replayed one without a result forever.
    """
    from lovia.checkpointer import RunHead
    from lovia.messages import Usage
    from lovia.transcript import InputEntry, ToolCallEntry

    store = ChatStore.in_memory()
    sid = "s1"
    await store.upsert(sid, agent="bot")
    # Interrupted *inside* the tool phase: the call is persisted, its result is
    # not — exactly what a kill during tool execution leaves behind.
    await store.checkpointer.append(
        "run-1",
        [
            InputEntry(role="user", content="go"),
            ToolCallEntry(call_id="c1", name="ping", arguments="{}"),
        ],
        RunHead(agent_name="bot", usage=Usage(), turns=1, status="interrupted"),
    )
    await store.set_active_run_id(sid, "run-1")

    @tool
    async def ping() -> str:
        """Answer."""
        return "pong"

    provider = ScriptedProvider([text("all done")])
    app = _app(Agent(name="bot", model=provider, tools=[ping]), store=store)
    async with _client(app) as ac:
        lines: list[str] = []
        async with ac.stream(
            "POST", "/api/chat/reconnect", params={"session_id": sid}
        ) as res:
            async for line in res.aiter_lines():
                lines.append(line)
    evs = _parse_sse("\n".join(lines))
    snaps = [d for (e, d) in evs if e == "snapshot"]
    assert len(snaps) == 1, [e for e, _ in evs]
    # The pending call rides in the snapshot...
    assert [
        c["id"] for m in snaps[0]["entries"] for c in (m.get("tool_calls") or [])
    ] == ["c1"]
    # ...and the drain re-announces the SAME id, so the client can match them up
    # rather than draw a second card.
    assert [d["id"] for (e, d) in evs if e == "tool_call_started"] == ["c1"]
    assert [d["output"] for (e, d) in evs if e == "tool_call_completed"] == ["pong"]


@pytest.mark.asyncio
async def test_shutdown_leaves_a_resumable_checkpoint() -> None:
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    store = ChatStore.in_memory()
    app = _app(agent, store=store)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1")
        # Graceful shutdown (deploy/restart): cooperative stop, short grace.
        await app.state.deps.supervisor.shutdown(grace=0.2)
        await _kill(task)
        # Drained from the supervisor, but left resumable (pointer + a
        # running/interrupted checkpoint — only a user cancel deletes it).
        assert app.state.deps.supervisor.get("s1") is None
    rid = await store.get_active_run_id("s1")
    assert rid is not None
    snap = await store.checkpointer.load(rid)
    assert snap is not None and snap.status in ("interrupted", "running")
    # A resumable interrupt stays ONLY in the checkpoint — never also written to
    # the Session, or a resume (history + snapshot) would double-count the run.
    assert await store.session.load("s1") == []


@pytest.mark.asyncio
async def test_cancel_during_auto_chain_hop_does_not_revive(monkeypatch) -> None:
    """A user cancel landing in the auto-chain transition must not revive.

    On an auto-chain hop the next leg's checkpoint pointer is advanced
    (set_active_run_id) one step before ``self.run_id`` catches up, so the cancel
    endpoint's eager clear reads a stale ``ctrl.run_id`` and its guarded clear
    no-ops against the already-advanced pointer. The supervised loop must then
    bail at the top of the next leg, so that leg never starts and never persists
    an ``interrupted`` checkpoint a reconnect could revive. We pin the fix by
    asserting the chained leg never runs (``Runner.stream`` is called once) and
    that nothing is left to reconnect to.
    """
    from lovia.messages import Usage
    from lovia.transcript import FinishDelta, TextDelta, UsageDelta
    from lovia.web import supervisor as sup_mod

    # One mailbox for the controller so the provider can leave an auto-chain
    # leftover: a push *during* the model call lands after the turn-start drain,
    # so it stays queued for the next leg (same shape as test_steering's late
    # push). That queued message is what makes leg 1 auto-chain to leg 2.
    mailbox = Mailbox()
    monkeypatch.setattr(sup_mod, "Mailbox", lambda: mailbox)

    class LatePushProvider:
        name = "bot"
        supports_json_schema = False

        async def stream(
            self, entries, *, tools=None, response_format=None, settings=None
        ):
            mailbox.push("q2")  # after the turn-start drain → queued as leftover
            yield TextDelta(text="done")
            yield UsageDelta(usage=Usage(input_tokens=1, output_tokens=1))
            yield FinishDelta(reason="stop")

    # Park the task at the auto-chain pointer advance (the 2nd set_active_run_id,
    # i.e. the leg 1 → leg 2 hop) with the DB pointer already moved, so a cancel
    # fired now sees the stale-ctrl.run_id / advanced-pointer window.
    store = ChatStore.in_memory()
    parked = asyncio.Event()
    release_hop = asyncio.Event()
    orig_set = store.set_active_run_id
    sets = 0

    async def gated_set(sid, run_id, *, context=None, record_id=None):
        nonlocal sets
        # Advance the DB pointer first.
        await orig_set(sid, run_id, context=context, record_id=record_id)
        sets += 1
        if sets == 2:
            parked.set()
            await release_hop.wait()

    monkeypatch.setattr(store, "set_active_run_id", gated_set)

    # Count legs that actually start. The runner checks cancel at the top of the
    # turn *before* the model call, so the provider isn't a reliable leg counter;
    # Runner.stream (one call per leg) is.
    streams = 0
    orig_stream = Runner.stream

    def counting_stream(*a, **k):
        nonlocal streams
        streams += 1
        return orig_stream(*a, **k)

    monkeypatch.setattr(Runner, "stream", counting_stream)

    agent = Agent(name="bot", model=LatePushProvider())
    app = _app(agent, store=store)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await asyncio.wait_for(parked.wait(), timeout=5)  # leg 1 done, at the hop
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        release_hop.set()
        await asyncio.wait_for(task, timeout=5)  # winds down, hub closes the SSE

        assert streams == 1  # the chained leg never started
        assert await store.get_active_run_id("s1") is None  # pointer cleared
        r = await ac.post("/api/chat/reconnect", params={"session_id": "s1"})
        assert r.status_code == 404  # nothing to revive


@pytest.mark.asyncio
async def test_cancel_persists_partial_transcript() -> None:
    """A user stop folds the run's completed turns into the Session, so a page
    reload shows the partial chat instead of just its title over an empty body.

    The first turn (``ping``) completes before the second (``block``) parks the
    run, so the mirror holds a whole, finished turn to persist.
    """
    release = asyncio.Event()

    @tool
    async def ping() -> str:
        """Return immediately."""
        return "pong"

    provider = ScriptedProvider(
        [call("ping", {}, call_id="c1"), call("block", {}, call_id="c2"), text("end")]
    )
    agent = Agent(name="bot", model=provider, tools=[ping, _blocking_tool(release)])
    store = ChatStore.in_memory()
    app = _app(agent, store=store)
    started_at = time.time()
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_calls(provider, 2)  # ping turn done; block turn now parked
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        release.set()  # let the parked tool unwind so the run task can finish
        await _wait_run(ac, "s1", gone=True)
        await _kill(task)
        # The stopped run's completed turn survives in the durable Session...
        entries = await _wait_session_entries(store, "s1")
        assert any(isinstance(e, InputEntry) and e.content == "go" for e in entries)
        assert any(
            isinstance(e, ToolResultEntry) and e.output == "pong" for e in entries
        )
        # ...and nothing is left to reconnect to (one durable copy, no resume).
        assert await store.get_active_run_id("s1") is None
        detail = (await ac.get("/api/sessions/s1")).json()
    assert detail["active_run_id"] is None
    assert detail["entries"]  # the chat is no longer empty on reload
    # Timed like a finished run's segment, from the run's own start.
    (seg,) = await store.session.segments("s1")
    timing = (seg.meta or {})[TIMING_META_KEY]
    assert started_at <= timing["started_at"] <= timing["finished_at"]


def _said_and_called(content: str, name: str, call_id: str) -> AssistantTurn:
    """A scripted turn that says something, then requests one tool call."""
    return AssistantTurn(
        content=content,
        tool_calls=[ToolCall(id=call_id, name=name, arguments="{}")],
        usage=Usage(input_tokens=1, output_tokens=1),
    )


class _GatedMidAnswer:
    """Streams the first ``shown`` characters of its answer, then waits for
    ``gate`` before the rest — a stop lands mid-answer."""

    name = "gated"
    model = None
    supports_json_schema = False

    def __init__(self, inner: ScriptedProvider, gate: asyncio.Event, shown: int):
        self.inner, self.gate, self.shown = inner, gate, shown
        self.calls = inner.calls

    async def stream(self, entries, **kwargs):
        sent = 0
        async for delta in self.inner.stream(entries, **kwargs):
            if isinstance(delta, TextDelta):
                if sent == self.shown:
                    await self.gate.wait()
                sent += 1
            yield delta


@pytest.mark.asyncio
async def test_stop_cuts_the_tool_the_run_is_parked_in() -> None:
    """The run winds down without its tool returning: the record says
    cancelled, the session keeps the frozen turn, the checkpoint is gone."""
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("end")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    store = ChatStore.in_memory()
    app = _app(agent, store=store)
    sup = app.state.deps.supervisor
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_calls(provider, 1)
        run = await _wait_run(ac, "s1")
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        assert await sup.drain("s1", timeout=5)
        assert not sup.stopping("s1") and not release.is_set()
        history = (
            await ac.get("/api/runs/history", params={"session_id": "s1"})
        ).json()
        await _kill(task)
    assert history[0]["status"] == "cancelled"
    assert await store.checkpointer.load(run["run_id"]) is None
    stopped = (await store.session.load("s1"))[-1]
    assert isinstance(stopped, ToolResultEntry) and stopped.is_error


@pytest.mark.asyncio
async def test_stop_is_saved_before_the_stopped_tool_returns() -> None:
    """A reload right after a stop shows the chat as it was on screen — without
    waiting for the tool the run was parked in, which may take minutes. The
    turn it was stopped in is kept: its text and its call, the call answered
    as interrupted."""
    release = asyncio.Event()

    @tool
    async def ping() -> str:
        """Return immediately."""
        return "pong"

    provider = ScriptedProvider(
        [
            call("ping", {}, call_id="c1"),
            _said_and_called("waiting now", "block", "c2"),
            text("end"),
        ]
    )
    agent = Agent(name="bot", model=provider, tools=[ping, _blocking_tool(release)])
    store = ChatStore.in_memory()
    async with _client(_app(agent, store=store)) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_calls(provider, 2)
        await _wait_run(ac, "s1")  # parked in block
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        detail = (await ac.get("/api/sessions/s1")).json()  # block still running
        release.set()
        await _kill(task)
    assert detail["active_run_id"] is None
    entries = await store.session.load("s1")
    assert [type(e).__name__ for e in entries] == [
        "InputEntry",
        "ToolCallEntry",
        "ToolResultEntry",
        "AssistantTextEntry",
        "ToolCallEntry",
        "ToolResultEntry",
    ]
    assert entries[3].content == "waiting now"
    stopped = entries[5]
    assert isinstance(stopped, ToolResultEntry)
    assert stopped.call_id == "c2" and stopped.is_error
    assert detail["entries"]  # and the reload drew them


@pytest.mark.asyncio
async def test_message_after_stop_sees_the_stopped_run() -> None:
    """Sending right after a stop continues the chat on screen: the new run's
    model sees the stopped one, and the session keeps them in order — even
    though the stopped run is still waiting on its tool."""
    release = asyncio.Event()
    provider = ScriptedProvider(
        [call("block", {}, call_id="c1"), text("next answer"), text("unused")]
    )
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    store = ChatStore.in_memory()
    async with _client(_app(agent, store=store)) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_calls(provider, 1)
        await _wait_run(ac, "s1")
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        r = await ac.post(
            "/api/chat/stream", json={"message": "next", "session_id": "s1"}
        )
        assert r.status_code == 200
        release.set()
        await _kill(task)
    seen = [(m.role, m.content) for m in provider.calls[1]]
    assert seen[0] == ("user", "go") and seen[-1] == ("user", "next")
    segments = await store.session.segments("s1")
    inputs = [
        [e.content for e in s.entries if isinstance(e, InputEntry)] for s in segments
    ]
    assert inputs == [["go"], ["next"]]


class _CountingPolicy:
    """Counts its calls in the carried scratch and records what each saw."""

    def __init__(self) -> None:
        self.seen: list[int] = []

    async def compact(self, req: CompactionRequest) -> ContextResult:
        n = int(req.scratch.get("calls", 0))
        self.seen.append(n)
        req.scratch["calls"] = n + 1
        return ContextResult(entries=list(req.entries))


@pytest.mark.asyncio
async def test_the_run_after_a_stop_keeps_the_context_policys_state() -> None:
    """A stopped run's segment carries the context policy's state, as a
    finished run's does: the next run in the chat starts from it — its
    calibration and sticky decisions — instead of from nothing."""
    release = asyncio.Event()
    provider = ScriptedProvider(
        [call("block", {}, call_id="c1"), text("next answer"), text("unused")]
    )
    policy = _CountingPolicy()
    agent = Agent(
        name="bot",
        model=provider,
        tools=[_blocking_tool(release)],
        context_policy=policy,
    )
    store = ChatStore.in_memory()
    async with _client(_app(agent, store=store)) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_calls(provider, 1)
        await _wait_run(ac, "s1")
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        await ac.post("/api/chat/stream", json={"message": "next", "session_id": "s1"})
        release.set()
        await _kill(task)
    stopped, _ = await store.session.segments("s1")
    assert (stopped.meta or {})[STATE_META_KEY] == {"calls": 1}
    assert policy.seen == [0, 1]  # the second run picked up where the first left


class _CompactingPolicy:
    """Reports a compaction before every model call."""

    async def compact(self, req: CompactionRequest) -> ContextResult:
        return ContextResult(entries=list(req.entries), compacted=True, reason="r")


@pytest.mark.asyncio
async def test_a_stopped_run_keeps_its_compactions_where_they_happened() -> None:
    """A stopped run's segment carries its compaction notices, each with its
    position, as a finished run's does: a reload draws its cards again."""
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("unused")])
    agent = Agent(
        name="bot",
        model=provider,
        tools=[_blocking_tool(release)],
        context_policy=_CompactingPolicy(),
    )
    store = ChatStore.in_memory()
    async with _client(_app(agent, store=store)) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_calls(provider, 1)
        await _wait_run(ac, "s1")
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        release.set()
        await _kill(task)
        detail = (await ac.get("/api/sessions/s1")).json()
    [stopped] = await store.session.segments("s1")
    notices = (stopped.meta or {})[NOTICE_META_KEY]
    assert [(n["reason"], n["position"]) for n in notices] == [("r", 1)]
    # Above the call it shaped, under the question.
    assert [e["role"] for e in detail["entries"]][:3] == [
        "user",
        "context_compacted",
        "assistant",
    ]


@pytest.mark.asyncio
async def test_stop_mid_answer_keeps_only_what_streamed() -> None:
    """A stop mid-answer saves the answer as far as it streamed and cuts the
    model call there: the rest is never read (the gate stays shut), the run
    reads as cancelled at once, and an edit-and-resend does not wait."""
    gate = asyncio.Event()
    provider = _GatedMidAnswer(ScriptedProvider([text("Hello world")]), gate, 5)
    store = ChatStore.in_memory()
    app = _app(Agent(name="bot", model=provider), store=store)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        ctrl = await _live_ctrl(app, "s1")
        for _ in range(250):  # the first five characters reach the mirror
            if sum(isinstance(e, events.TextDelta) for e in ctrl.in_flight_buffer) == 5:
                break
            await asyncio.sleep(0.02)
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        assert ctrl.task is not None
        await asyncio.wait_for(ctrl.task, timeout=5)
        await _kill(task)
        record = (await ac.get("/api/runs/history")).json()[0]
        assert not ctrl.succeeded
        assert record["status"] == "cancelled"
        entries = await store.session.load("s1")
        assert [(type(e).__name__, e.content) for e in entries] == [
            ("InputEntry", "go"),
            ("AssistantTextEntry", "Hello"),
        ]
        rewound = await asyncio.wait_for(
            ac.post("/api/sessions/s1/rewind", json={"user_turn": 0}), timeout=5
        )
    assert rewound.status_code == 200, rewound.text
    assert rewound.json()["removed"] == 2
    assert not gate.is_set()


async def _live_ctrl(app, sid):
    supervisor = app.state.deps.supervisor
    for _ in range(250):
        if (ctrl := supervisor.get(sid)) is not None:
            return ctrl
        await asyncio.sleep(0.02)
    raise AssertionError(f"no live run for {sid}")


@pytest.mark.asyncio
async def test_a_stops_slow_write_lands_though_the_run_ends_first() -> None:
    """The stop's write is slow (here: its checkpoint read) and the run, cut
    mid-answer, is over before it lands: the run's wind-down waits for the
    write, so what was on screen is saved before the checkpoint goes."""
    gate = asyncio.Event()
    provider = _GatedMidAnswer(ScriptedProvider([text("Hello world")]), gate, 5)
    store = ChatStore.in_memory()
    assert store.checkpointer is not None
    real_load = store.checkpointer.load

    async def slow_load(run_id):
        await asyncio.sleep(0.2)
        return await real_load(run_id)

    store.checkpointer.load = slow_load  # type: ignore[method-assign]
    app = _app(Agent(name="bot", model=provider), store=store)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        ctrl = await _live_ctrl(app, "s1")
        for _ in range(250):
            if sum(isinstance(e, events.TextDelta) for e in ctrl.in_flight_buffer) == 5:
                break
            await asyncio.sleep(0.02)
        app.state.deps.supervisor.cancel("s1")  # frozen, not yet written
        assert ctrl.task is not None
        await asyncio.wait_for(ctrl.task, timeout=5)
        await _kill(task)
    entries = await store.session.load("s1")
    assert [e.content for e in entries] == ["go", "Hello"]


@pytest.mark.asyncio
async def test_stop_answers_a_call_whose_id_an_earlier_turn_used() -> None:
    """Some providers reuse call ids across turns. A stop in the second ``c1``
    must still answer it: the first ``c1``'s result is not its result."""
    release = asyncio.Event()

    @tool
    async def ping() -> str:
        """Return immediately."""
        return "pong"

    provider = ScriptedProvider(
        [
            _said_and_called("first", "ping", "c1"),
            _said_and_called("second", "block", "c1"),
            text("end"),
        ]
    )
    agent = Agent(name="bot", model=provider, tools=[ping, _blocking_tool(release)])
    store = ChatStore.in_memory()
    async with _client(_app(agent, store=store)) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_calls(provider, 2)
        await _wait_run(ac, "s1")
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        release.set()
        await _kill(task)
    entries = await store.session.load("s1")
    results = [e for e in entries if isinstance(e, ToolResultEntry)]
    assert [(r.call_id, r.is_error) for r in results] == [("c1", False), ("c1", True)]
    assert results[1].output.startswith("Interrupted")


def _calls(*calls: tuple[str, str, str]) -> AssistantTurn:
    """A scripted turn requesting ``(call_id, name, arguments)`` calls."""
    return AssistantTurn(
        content=None,
        tool_calls=[ToolCall(id=i, name=n, arguments=a) for i, n, a in calls],
        usage=Usage(input_tokens=1, output_tokens=1),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "script",
    [
        # The bad call shares the turn the stop lands in...
        [_calls(("c1", "block", "{}"), ("c2", "ping", "{bad")), text("x")],
        # ...or sits in a turn that finished, rejected by core's preflight.
        [_calls(("c1", "ping", "{bad")), _calls(("c2", "block", "{}")), text("x")],
    ],
    ids=["same-turn", "earlier-turn"],
)
async def test_stop_saves_wire_safe_call_arguments(script) -> None:
    """Malformed arguments the model emitted must not reach the Session raw:
    history is replayed as is, and every later request would fail on them."""
    import json

    from lovia.providers.anthropic import _to_anthropic_messages
    from lovia.transcript import ToolCallEntry

    release = asyncio.Event()

    @tool
    async def ping() -> str:
        """Return immediately."""
        return "pong"

    provider = ScriptedProvider(script)
    agent = Agent(name="bot", model=provider, tools=[ping, _blocking_tool(release)])
    store = ChatStore.in_memory()
    async with _client(_app(agent, store=store)) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_calls(provider, len(script) - 1)
        await _wait_run(ac, "s1")
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        release.set()
        await _kill(task)
    entries = await store.session.load("s1")
    args = [e.arguments for e in entries if isinstance(e, ToolCallEntry)]
    assert len(args) == 2
    assert all(isinstance(json.loads(a), dict) for a in args)
    assert {"_raw": "{bad"} in [json.loads(a) for a in args]  # original kept
    _to_anthropic_messages(entries, reasoning_provider="anthropic")  # no raise


@pytest.mark.asyncio
async def test_programmatic_stop_retires_the_reconnect_pointer() -> None:
    """A stop that bypasses the HTTP cancel (``cancel_subagent`` calls
    ``supervisor.cancel`` directly) must not leave the pointer: the run is in
    the Session now, and its checkpoint lives until the tool returns, so a
    reload would show the turns twice and offer to resume a stopped run."""
    release = asyncio.Event()

    @tool
    async def ping() -> str:
        """Return immediately."""
        return "pong"

    provider = ScriptedProvider(
        [call("ping", {}, call_id="c1"), call("block", {}, call_id="c2"), text("x")]
    )
    agent = Agent(name="bot", model=provider, tools=[ping, _blocking_tool(release)])
    store = ChatStore.in_memory()
    app = _app(agent, store=store)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_calls(provider, 2)
        await _wait_run(ac, "s1")
        app.state.deps.supervisor.cancel("s1")
        detail = (await ac.get("/api/sessions/s1")).json()
        assert detail["active_run_id"] is None
        users = [m for m in detail["entries"] if m["role"] == "user"]
        assert len(users) == 1  # the stopped turns once, not spliced in again
        # Bounded: a resumed run would park in block and never end the stream.
        r = await asyncio.wait_for(
            ac.post("/api/chat/reconnect", params={"session_id": "s1"}), timeout=3
        )
        assert r.status_code == 404
        release.set()
        await _kill(task)


@pytest.mark.asyncio
async def test_failed_run_persists_partial_transcript() -> None:
    """A non-resumable failure (non-retryable provider error) folds the run's
    completed turns into the Session and leaves nothing to reconnect to — the
    'failed' checkpoint would otherwise be silently dropped by the next GET."""

    @tool
    async def ping() -> str:
        """Return immediately."""
        return "pong"

    # Turn 1 (ping) completes; the turn-2 model call raises a non-retryable error.
    provider = _ScriptThenFail([call("ping", {}, call_id="c1")])
    agent = Agent(
        name="bot", model=provider, tools=[ping], context_policy=_CountingPolicy()
    )
    store = ChatStore.in_memory()
    app = _app(agent, store=store, retry=RetryPolicy(max_attempts=1))
    async with _client(app) as ac:
        lines: list[str] = []
        async with ac.stream(
            "POST", "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        ) as res:
            async for line in res.aiter_lines():
                lines.append(line)
        assert "run_failed" in [e for e, _ in _parse_sse("\n".join(lines))]
        entries = await _wait_session_entries(store, "s1")
        assert any(
            isinstance(e, ToolResultEntry) and e.output == "pong" for e in entries
        )
        # The non-resumable run is folded into the Session, not stranded in a
        # checkpoint: no pointer, and reconnect finds nothing.
        assert await store.get_active_run_id("s1") is None
        r = await ac.post("/api/chat/reconnect", params={"session_id": "s1"})
        assert r.status_code == 404
        detail = (await ac.get("/api/sessions/s1")).json()
    assert detail["active_run_id"] is None
    assert detail["entries"]
    # Saved like a stopped run's: with the context policy's carried state.
    (seg,) = await store.session.segments("s1")
    assert STATE_META_KEY in (seg.meta or {})


@pytest.mark.asyncio
async def test_freeze_answers_dangling_resumed_tool_call() -> None:
    """A *resumed* run seeds its mirror with the checkpoint's entries, which can
    end on a tool call the restored run had not yet executed. Frozen before it
    drains that call, the saved transcript keeps the call — it was on screen —
    with an interrupted result, never an unmatched ``tool_use`` (a provider
    would reject it on the next turn)."""
    from lovia.transcript import AssistantTextEntry, ToolCallEntry
    from lovia.web.supervisor import RunController

    store = ChatStore.in_memory()
    agent = Agent(name="bot", model=ScriptedProvider([]))
    deps = _app(agent, store=store).state.deps
    ctrl = RunController(
        deps=deps,
        supervisor=deps.supervisor,
        session_id="s1",
        agent=agent,
        agent_name="bot",
        first_input="",
        first_checkpoint=None,
        seed_entries=[],
        is_new=False,
        title_message=None,
        source="user",
    )
    # The mirror a resumed-then-stopped run would carry: a pending, unexecuted call.
    ctrl.run_id = ctrl._mirror_run_id = "run-x"
    ctrl._admitted = True  # resumed: its input passed before it was saved
    ctrl.completed_mirror = [
        InputEntry(role="user", content="go"),
        AssistantTextEntry(content="on it"),
        ToolCallEntry(call_id="c1", name="block", arguments="{}"),
    ]
    ctrl.freeze()
    assert ctrl._frozen is not None
    await ctrl._frozen

    entries = await store.session.load("s1")
    assert [type(e).__name__ for e in entries] == [
        "InputEntry",
        "AssistantTextEntry",
        "ToolCallEntry",
        "ToolResultEntry",
    ]
    result = entries[-1]
    assert isinstance(result, ToolResultEntry)
    assert result.call_id == "c1" and result.is_error
    assert result.output.startswith("Interrupted")


@pytest.mark.asyncio
async def test_rewind_waits_out_a_cancelled_run_still_winding_down() -> None:
    """Edit-and-resend right after a stop must not race the wind-down.

    Stopping is cooperative: a run parked in a tool keeps going until that tool
    returns. A rewind in that window used to map the client's ordinal over a
    transcript still missing the stopped turn -> 404 for a message plainly on
    screen. The stop now saves that turn at once, but the rewind still waits
    the run out: a run that finished in the background would otherwise append
    itself back once the cut removed the segment that made its write a no-op.
    The tool here never returns until the test says so (a stop cuts it, but it
    finishes its step first), so the rewind can only pass by waiting.
    """
    release = asyncio.Event()
    provider = ScriptedProvider(
        [text("a1"), call("block", {}, call_id="c1"), text("a2")]
    )
    agent = Agent(name="bot", model=provider, tools=[_finishing_tool(release)])
    store = ChatStore.in_memory()
    app = _app(agent, store=store)
    async with _client(app) as ac:
        await ac.post("/api/chat", json={"message": "one", "session_id": "s1"})
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "two", "session_id": "s1"}
        )
        await _wait_calls(provider, 2)  # the "two" turn is parked in the tool
        # Only "one" is durable — "two" lives in the controller's mirror.
        stored = await store.session.load("s1")
        assert [e.content for e in stored if isinstance(e, InputEntry)] == ["one"]

        await _kill(task)  # ESC aborts the SSE...
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})  # ...and stops

        rewind = asyncio.create_task(
            ac.post("/api/sessions/s1/rewind", json={"user_turn": 1})
        )
        await asyncio.sleep(0.1)
        assert not rewind.done()  # blocked on the still-running tool
        release.set()
        res = await asyncio.wait_for(rewind, timeout=5)

    assert res.status_code == 200, res.text
    # The "two" turn, persisted then cut: its input, and the call it was
    # stopped in with that call's interrupted result.
    assert res.json()["removed"] == 3
    assert [m["content"] for m in res.json()["entries"]] == ["one", "a1"]
    # And it stays cut: the wind-down had already landed, so nothing appends
    # "two" back underneath the rewind.
    left = await store.session.load("s1")
    assert [e.content for e in left if isinstance(e, InputEntry)] == ["one"]


@pytest.mark.asyncio
async def test_rewind_waits_out_every_run_still_winding_down() -> None:
    """Two stopped runs can be winding down at once, and both can still write.

    Stopping evicts a run immediately, so the very next message starts a
    replacement — stop that one just as fast and the session has two tails in
    flight. Waiting for only the newer one leaves the older free to append its
    user turn back after the cut.
    """
    release_a, release_b = asyncio.Event(), asyncio.Event()

    @tool
    async def block_a() -> str:
        """Block until the test releases it."""
        await _finish_through_a_stop(release_a)
        return "a"

    @tool
    async def block_b() -> str:
        """Block until the test releases it."""
        await _finish_through_a_stop(release_b)
        return "b"

    provider = ScriptedProvider(
        [call("block_a", {}, call_id="c1"), call("block_b", {}, call_id="c2")]
    )
    agent = Agent(name="bot", model=provider, tools=[block_a, block_b])
    store = ChatStore.in_memory()
    app = _app(agent, store=store)
    async with _client(app) as ac:
        first, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "one", "session_id": "s1"}
        )
        await _wait_calls(provider, 1)
        await _kill(first)
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        # The replacement starts while its predecessor is still in its tool.
        second, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "two", "session_id": "s1"}
        )
        await _wait_calls(provider, 2)
        await _kill(second)
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})

        rewind = asyncio.create_task(
            ac.post("/api/sessions/s1/rewind", json={"user_turn": 0})
        )
        release_b.set()  # only the newer tail unwinds
        await asyncio.sleep(0.1)
        assert not rewind.done()  # the older one can still write — keep waiting
        release_a.set()
        res = await asyncio.wait_for(rewind, timeout=5)

    assert res.status_code == 200, res.text
    assert res.json()["entries"] == []
    assert await store.session.load("s1") == []  # neither tail came back


@pytest.mark.asyncio
async def test_rewind_waits_out_a_run_stopped_while_it_was_waiting() -> None:
    """A tail that appears *during* the wait must extend it, not slip under it.

    Draining is not a one-shot snapshot: the session is free the moment its
    run is cancelled, so a second client can start — and stop — a replacement
    while the rewind is still parked on the first one.
    """
    release_a, release_b = asyncio.Event(), asyncio.Event()

    @tool
    async def block_a() -> str:
        """Block until the test releases it."""
        await _finish_through_a_stop(release_a)
        return "a"

    @tool
    async def block_b() -> str:
        """Block until the test releases it."""
        await _finish_through_a_stop(release_b)
        return "b"

    provider = ScriptedProvider(
        [call("block_a", {}, call_id="c1"), call("block_b", {}, call_id="c2")]
    )
    agent = Agent(name="bot", model=provider, tools=[block_a, block_b])
    store = ChatStore.in_memory()
    app = _app(agent, store=store)
    async with _client(app) as ac:
        first, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "one", "session_id": "s1"}
        )
        await _wait_calls(provider, 1)
        await _kill(first)
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})

        rewind = asyncio.create_task(
            ac.post("/api/sessions/s1/rewind", json={"user_turn": 0})
        )
        await asyncio.sleep(0.1)
        assert not rewind.done()  # parked on the first run

        # Another tab sends and stops while the rewind is still waiting.
        second, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "two", "session_id": "s1"}
        )
        await _wait_calls(provider, 2)
        await _kill(second)
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})

        release_a.set()  # what the rewind was originally waiting for
        await asyncio.sleep(0.1)
        assert not rewind.done()  # …but the newcomer can still write too
        release_b.set()
        res = await asyncio.wait_for(rewind, timeout=5)

    assert res.status_code == 200, res.text
    assert res.json()["entries"] == []
    assert await store.session.load("s1") == []


@pytest.mark.asyncio
async def test_rewind_refuses_when_the_wind_down_outlasts_the_drain() -> None:
    """A tool that never returns must not hold the rewind request open forever.

    409 (not 404): the transcript is intact and retrying is the right move —
    which is exactly what the message tells the client.
    """
    release = asyncio.Event()
    started = asyncio.Event()

    @tool
    async def block() -> str:
        """Block until the test releases it."""
        started.set()
        await _finish_through_a_stop(release)
        return "unblocked"

    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("end")])
    agent = Agent(name="bot", model=provider, tools=[block])
    store = ChatStore.in_memory()
    app = _app(agent, store=store)
    deps = app.state.deps
    drain = deps.supervisor.drain
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        # Cancel once the tool is running, not once the model was asked: a
        # cancel landing before the tool starts winds down without it, fast
        # enough on a quiet loop to beat the 0.05s drain (a flaky 200).
        await asyncio.wait_for(started.wait(), timeout=5)
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        deps.supervisor.drain = lambda sid, **kw: drain(sid, timeout=0.05)
        res = await ac.post("/api/sessions/s1/rewind", json={"user_turn": 0})
        assert res.status_code == 409
        assert res.json()["detail"]["code"] == "run_stopping"
        # The timed-out wait left the run alone rather than killing it.
        deps.supervisor.drain = drain
        release.set()
        await _wait_run(ac, "s1", gone=True)
        await _kill(task)
        entries = await _wait_session_entries(store, "s1")
        assert any(isinstance(e, InputEntry) and e.content == "go" for e in entries)


# ------------------------------------------------------------------ phase-1 -


@pytest.mark.asyncio
async def test_start_conflicts_when_session_already_reserved() -> None:
    from fastapi import HTTPException

    agent = Agent(name="bot", model=ScriptedProvider([text("hi")]))
    app = _app(agent)
    deps = app.state.deps
    await deps.supervisor.start(
        session_id="s1", agent=agent, input="go", is_new=True, title_message=None
    )
    # A second start for the same session must 409, not silently orphan the
    # first controller (two tabs submitting at once race exactly like this).
    with pytest.raises(HTTPException) as ei:
        await deps.supervisor.start(
            session_id="s1",
            agent=agent,
            input="again",
            is_new=False,
            title_message=None,
        )
    assert ei.value.status_code == 409
    assert deps.supervisor.cancel("s1")


@pytest.mark.asyncio
async def test_delete_session_stops_live_run_without_orphan_transcript() -> None:
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    app = _app(agent)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        # Listed live once registered, before turn 1: stop it only once it ran.
        await _wait_calls(provider, 1)
        # The delete waits out the parked tool's wind-down.
        delete = asyncio.create_task(ac.delete("/api/sessions/s1"))
        await _wait_run(ac, "s1", gone=True)
        release.set()
        assert (await asyncio.wait_for(delete, timeout=5)).status_code == 200
        # The SSE closes only after the run task's finally (persist decision
        # included) has executed — safe to assert "nothing re-appeared" after.
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
    store = app.state.deps.store
    assert await store.get("s1") is None  # metadata stays gone
    assert await store.session.load("s1") == []  # no orphan transcript rows
    assert len(provider.calls) == 1  # the run never reached turn 2


@pytest.mark.asyncio
async def test_delete_all_sessions_stops_live_runs() -> None:
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    app = _app(agent)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1")
        delete = asyncio.create_task(ac.delete("/api/sessions"))
        await _wait_run(ac, "s1", gone=True)
        release.set()
        assert (await asyncio.wait_for(delete, timeout=5)).status_code == 200
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
        assert (await ac.get("/api/sessions")).json() == []
    assert await app.state.deps.store.session.load("s1") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/sessions/s1", "/api/sessions"])
async def test_delete_outlasts_a_final_model_call_in_flight(path) -> None:
    """A stop lands only at the run's next safe point: a final text-only model
    call already in flight completes, and the run appends itself to the
    Session. Deleting the chat must wait that out, or the transcript comes
    back under a chat that no longer exists (#255)."""
    gate = asyncio.Event()
    agent = Agent(
        name="bot", model=GatedProvider(ScriptedProvider([text("done")]), gate)
    )
    store = ChatStore.in_memory()
    async with _client(_app(agent, store=store)) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1")  # parked in the model call
        delete = asyncio.create_task(ac.delete(path))
        await asyncio.sleep(0.1)
        gate.set()
        assert (await asyncio.wait_for(delete, timeout=5)).status_code == 200
        # The SSE closes only after the run task's finally has run.
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
    assert await store.get("s1") is None
    assert await store.session.load("s1") == []


@pytest.mark.asyncio
async def test_delete_all_outlasts_a_run_stopped_before_it() -> None:
    """A run stopped earlier is no longer live, but its wind-down can still
    write: deleting every chat waits it out too (#257)."""
    gate = asyncio.Event()
    agent = Agent(
        name="bot", model=GatedProvider(ScriptedProvider([text("done")]), gate)
    )
    store = ChatStore.in_memory()
    async with _client(_app(agent, store=store)) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1")  # parked in the model call
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        delete = asyncio.create_task(ac.delete("/api/sessions"))
        await asyncio.sleep(0.1)
        gate.set()
        assert (await asyncio.wait_for(delete, timeout=5)).status_code == 200
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
    assert await store.session.load("s1") == []


@pytest.mark.asyncio
async def test_a_reattach_replays_a_decided_card_as_settled() -> None:
    # Reloading while the approved tool still runs replays the current turn:
    # the card must come back decided, not as an open question.
    release = asyncio.Event()

    @tool(permission="ask")
    async def gated() -> str:
        """Gated and slow."""
        await release.wait()
        return "done"

    provider = ScriptedProvider([call("gated", {}, call_id="c1"), text("ack")])
    agent = Agent(name="bot", model=provider, tools=[gated])
    async with _client(_app(agent)) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        blocked = await _wait_run(ac, "s1", status="blocked_on_approval")
        assert blocked["waits_on"] == {
            "kind": "approval",
            "id": "c1",
            "name": "gated",
            "arguments": "{}",
        }
        await ac.post(
            "/api/chat/approve",
            json={"session_id": "s1", "call_id": "c1", "decision": "approve"},
        )
        await _wait_run(ac, "s1", status="running")
        t2, lines = _spawn(ac, "/api/chat/reconnect", params={"session_id": "s1"})
        await asyncio.sleep(0.1)
        release.set()
        await asyncio.wait_for(asyncio.gather(task, t2), timeout=5)
    kinds = [e for e, _ in _parse_sse("\n".join(lines))]
    assert kinds.index("approval_required") < kinds.index("approval_resolved")


@pytest.mark.asyncio
async def test_a_stop_settles_the_pending_card_as_cancelled() -> None:
    @tool(permission="ask")
    async def sensitive() -> str:
        """Sensitive."""
        return "did it"

    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("ack")])
    agent = Agent(name="bot", model=provider, tools=[sensitive])
    async with _client(_app(agent)) as ac:
        task, lines = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        blocked = await _wait_run(ac, "s1", status="blocked_on_approval")
        assert blocked["waits_on"]["kind"] == "approval"
        assert blocked["waits_on"]["id"] == "c1"
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        await asyncio.wait_for(task, timeout=5)
        await _wait_run(ac, "s1", gone=True)
    evs = _parse_sse("\n".join(lines))
    (asked,) = [d for (e, d) in evs if e == "approval_required"]
    assert asked["expires_at"] is None  # no suspend_after: waits for an answer
    (settled,) = [d for (e, d) in evs if e == "approval_resolved"]
    assert settled == {"id": "c1", "approved": False, "cause": "cancel"}


@pytest.mark.asyncio
async def test_blocking_chat_conflicts_with_live_run() -> None:
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    app = _app(agent)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1")
        # The non-streaming endpoint must not race a second run onto the session.
        res = await ac.post("/api/chat", json={"message": "hi", "session_id": "s1"})
        assert res.status_code == 409
        release.set()
        await asyncio.wait_for(task, timeout=5)


@pytest.mark.asyncio
async def test_failed_start_releases_window_attachers(monkeypatch) -> None:
    """If checkpoint init fails mid-start, a subscriber that attached during the
    reservation window must be released (hub closed), not left hanging on a
    task that will never begin."""
    agent = Agent(name="bot", model=ScriptedProvider([text("hi")]))
    app = _app(agent)
    deps = app.state.deps

    entered = asyncio.Event()
    proceed = asyncio.Event()

    async def failing_set_active(self, session_id, run_id, **_):
        entered.set()
        await proceed.wait()
        raise RuntimeError("db down")

    monkeypatch.setattr(type(deps.store), "set_active_run_id", failing_set_active)

    start_task = asyncio.create_task(
        deps.supervisor.start(
            session_id="s1", agent=agent, input="go", is_new=True, title_message=None
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=5)
    live = deps.supervisor.get("s1")
    assert live is not None  # reserved during the window
    attachment = live.attach(with_snapshot=True)

    proceed.set()
    with pytest.raises(RuntimeError, match="db down"):
        await start_task
    assert deps.supervisor.get("s1") is None  # reservation rolled back
    # The window attacher's subscription ends promptly instead of hanging.
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(attachment.subscription.__anext__(), timeout=2)


@pytest.mark.asyncio
async def test_attach_before_the_task_begins_sees_the_history() -> None:
    """A page re-attaches on the run_started event of a run another client
    sent (a bridge posting to /api/chat): its snapshot replaces the transcript
    on screen, so one taken before the task loaded the history wiped it."""
    agent = Agent(name="bot", model=ScriptedProvider([text("hi")]))
    deps = _app(agent).state.deps
    await deps.session.append(
        "s1",
        [InputEntry(role="user", content="earlier")],
        run_id="r0",
    )
    ctrl = await deps.supervisor.start(
        session_id="s1", agent=agent, input="now", is_new=False, title_message=None
    )
    attachment = ctrl.attach(with_snapshot=True)  # the task hasn't begun yet
    assert [m.content for m in attachment.snapshot if m.role == "user"] == [
        "earlier",
        "now",
    ]
    ctrl._ensure_begun()
    await asyncio.wait_for(ctrl.task, timeout=5)


@pytest.mark.asyncio
async def test_unreadable_history_fails_the_run_not_the_start(monkeypatch) -> None:
    """The prefill is best effort: a history that won't load fails the run
    (recorded, so a schedule's fire moves on), never the start itself."""
    agent = Agent(name="bot", model=ScriptedProvider([text("hi")]))
    deps = _app(agent).state.deps

    async def broken(self, session_id):
        raise ValueError("Unknown entry type: 'future'")

    monkeypatch.setattr(type(deps.session), "segments", broken)
    ctrl = await deps.supervisor.start(
        session_id="s1",
        agent=agent,
        input="go",
        is_new=False,
        title_message=None,
        autostart=True,
    )
    await asyncio.wait_for(ctrl.task, timeout=5)
    assert ctrl.final_status == "failed"


# ------------------------------------------------------ durable run records -


async def _wait_record(store, run_id, *, timeout=5.0):
    """Poll until the run record reaches a terminal status (the finalizing
    write lands in the run task's wind-down, after eviction)."""
    for _ in range(int(timeout / 0.02)):
        recs = {r.id: r for r in await store.list_runs()}
        rec = recs.get(run_id)
        if rec is not None and rec.status != "running":
            return rec
        await asyncio.sleep(0.02)
    raise AssertionError(f"run {run_id} never recorded a terminal status")


@pytest.mark.asyncio
async def test_completed_run_leaves_a_completed_record() -> None:
    from lovia.context import Compaction

    provider = ScriptedProvider([text("done")])
    agent = Agent(
        name="bot", model=provider, context_policy=Compaction(context_window=64_000)
    )
    app = _app(agent)
    store = app.state.deps.store
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", gone=True)
        await task

        recs = (await ac.get("/api/runs/history")).json()
        scoped = (await ac.get("/api/runs/history", params={"session_id": "s1"})).json()
        other = (
            await ac.get("/api/runs/history", params={"session_id": "nope"})
        ).json()
    assert len(recs) == 1
    rec = recs[0]
    assert rec["session_id"] == "s1" and rec["agent"] == "bot"
    assert rec["source"] == "user"  # interactive start
    assert rec["status"] == "completed" and rec["error"] is None
    assert rec["finished_at"] >= rec["started_at"]
    # The session_id filter is what the context-ring restore queries on reload.
    assert scoped == recs and other == []
    stored = await _wait_record(store, rec["run_id"])
    assert stored.status == "completed"
    # Usage lands in the record — token totals plus the final prompt size the
    # restored ring measures fill with (scripted turns report input_tokens=1).
    assert stored.usage["input_tokens"] == 1
    assert stored.usage["last_input_tokens"] == 1
    # …and the window that prompt was budgeted against: the restored ring's
    # denominator, with no page-load lookup.
    assert stored.usage["context_window"] == 64_000


@pytest.mark.asyncio
async def test_cancelled_run_leaves_a_cancelled_record() -> None:
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    app = _app(agent)
    store = app.state.deps.store
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1")
        run_id = (await ac.get("/api/runs")).json()[0]["run_id"]
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        release.set()
        await _kill(task)

        rec = await _wait_record(store, run_id)
    assert rec.status == "cancelled" and rec.error == "cancelled"


@pytest.mark.asyncio
async def test_failed_run_leaves_a_failed_record() -> None:
    provider = _ScriptThenFail([])  # fails on the very first model call
    agent = Agent(name="bot", model=provider)
    app = _app(agent, retry=RetryPolicy(max_attempts=1))
    store = app.state.deps.store
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", gone=True)
        await task
        recs = await store.list_runs(session_id="s1")
    assert len(recs) == 1
    rec = await _wait_record(store, recs[0].id)
    assert rec.status == "failed"
    assert rec.error and "scripted non-retryable failure" in rec.error


def test_lifespan_sweeps_stale_running_records(tmp_path) -> None:
    # A record left "running" by a dead process reads as "interrupted" once a
    # new app starts (the lifespan sweep) — not as a phantom live run forever.
    import sqlite3

    from fastapi.testclient import TestClient

    path = tmp_path / "app.db"
    store = ChatStore.sqlite(path)  # constructing it ensures the schema
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO chat_runs (id, session_id, agent, source, status, started_at) "
        "VALUES ('stale', 's1', 'bot', 'user', 'running', 1.0)"
    )
    conn.commit()
    conn.close()

    agent = Agent(name="bot", model=ScriptedProvider([text("hi")]))
    app = _app(agent, store=store)
    with TestClient(app) as c:  # entering the context runs the lifespan
        recs = c.get("/api/runs/history").json()
    assert recs and recs[0]["run_id"] == "stale"
    assert recs[0]["status"] == "interrupted"


def test_embedding_app_enters_deps_lifespan_inside_its_own(tmp_path) -> None:
    import sqlite3
    from contextlib import asynccontextmanager

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from lovia.web.api import RouterDeps, build_api_router

    path = tmp_path / "app.db"
    store = ChatStore.sqlite(path)
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO chat_runs (id, session_id, agent, source, status, started_at) "
        "VALUES ('stale', 's1', 'bot', 'user', 'running', 1.0)"
    )
    conn.commit()
    conn.close()

    deps = RouterDeps(
        agents={"bot": Agent(name="bot", model=ScriptedProvider([]))},
        store=store,
    )
    phases: list[str] = []

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        phases.append("own startup")
        async with deps.lifespan():
            yield
        phases.append("own shutdown")

    app = FastAPI(lifespan=lifespan)
    app.include_router(build_api_router(deps))
    with TestClient(app) as c:
        recs = c.get("/api/runs/history").json()
    assert recs[0]["status"] == "interrupted"
    assert phases == ["own startup", "own shutdown"]


@pytest.mark.asyncio
async def test_start_accepts_an_external_mailbox() -> None:
    # The subagents plugin steers children via ChildSpec.mailbox; the web
    # run_child passes it here, so send_to_subagent and /inject share one
    # channel.
    from lovia.steering import Mailbox
    from lovia.tools import tool

    release = asyncio.Event()

    @tool
    async def hold() -> str:
        """Wait until released."""
        await release.wait()
        return "released"

    provider = ScriptedProvider([call("hold", {}, call_id="b1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[hold])
    # Drive the supervisor directly through a fresh RouterDeps.
    from lovia.web.api import RouterDeps
    from lovia.web.approvals import ApprovalRegistry

    deps = RouterDeps(
        agents={"bot": agent},
        store=ChatStore.in_memory(),
        approvals=ApprovalRegistry(),
    )
    external = Mailbox()
    ctrl = await deps.supervisor.start(
        session_id="s-ext",
        agent=agent,
        input="go",
        is_new=False,
        title_message=None,
        autostart=True,
        mailbox=external,
    )
    assert ctrl.mailbox is external
    # A push through the external handle reaches the run's next turn.
    external.push("steer note")
    release.set()
    assert ctrl.task is not None
    await asyncio.wait_for(ctrl.task, timeout=5)
    second_call = provider.calls[1]
    assert any(m.role == "user" and "steer note" in str(m.content) for m in second_call)
    await deps.supervisor.shutdown()
