"""Tests for the model-driven ``schedule_run`` tool (``lovia.web.scheduling``).

Two layers: unit tests call the tool directly with a hand-built ``RunContext``
(fast, no runner), and integration tests drive ``/api/chat/stream`` so the
``permission="ask"`` gate and the ``GET /api/schedules`` contract are exercised
end to end. A final test feeds a tool-created row through the real ``Scheduler``.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")

from lovia import Agent  # noqa: E402
from lovia.run_context import RunContext  # noqa: E402
from lovia.web import ChatStore, create_app  # noqa: E402
from lovia.web.scheduler import Scheduler  # noqa: E402
from lovia.web.scheduling import (  # noqa: E402
    Scheduling,
    _make_cancel_tool,
    _make_list_tool,
    _make_tool,
    _to_epoch,
)

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_scheduler import _drain_runs, _wait_outcome  # noqa: E402
from .test_supervisor import _client, _spawn, _wait_run  # noqa: E402


def _ctx(
    *, session_id: str | None = "s1", agent_name: str | None = "bot"
) -> RunContext:
    """A minimal RunContext exposing only what the tool reads (agent, session)."""
    agent = SimpleNamespace(name=agent_name) if agent_name is not None else None
    return RunContext(deps=None, entries=[], agent=agent, session_id=session_id)


async def _invoke(
    store: ChatStore, args: dict, *, ctx: RunContext | None = None
) -> str:
    return await _make_tool(store).invoke(args, ctx or _ctx())


# --------------------------------------------------------------------------- #
# unit: trigger normalization
# --------------------------------------------------------------------------- #


def test_to_epoch_passes_through_epoch() -> None:
    assert _to_epoch("1700000000") == "1700000000"
    assert _to_epoch("1700000000.5") == "1700000000.5"


def test_to_epoch_converts_iso() -> None:
    # A naive ISO datetime is interpreted in local time → a positive epoch.
    assert float(_to_epoch("2033-05-18T03:33")) > 1_900_000_000


def test_to_epoch_handles_z_suffix() -> None:
    # Models often emit `Z` for UTC; datetime.fromisoformat rejects it on <3.11.
    expected = datetime(2026, 6, 29, 9, 0, tzinfo=timezone.utc).timestamp()
    assert float(_to_epoch("2026-06-29T09:00Z")) == expected


def test_to_epoch_rejects_garbage() -> None:
    with pytest.raises(ValueError):
        _to_epoch("not-a-time")


# --------------------------------------------------------------------------- #
# unit: the tool
# --------------------------------------------------------------------------- #


def test_tool_requires_approval() -> None:
    permission = _make_tool(ChatStore.in_memory()).permission
    assert not callable(permission) and permission.action == "ask"


def test_management_tools_skip_approval() -> None:
    # The self-cancel of a stop condition happens inside a clientless
    # scheduled run, where an approval request would be auto-denied — and
    # cancelling only deactivates (reversible), so no gate on these two.
    store = ChatStore.in_memory()
    assert _make_cancel_tool(store).permission == "allow"
    assert _make_list_tool(store).permission == "allow"


@pytest.mark.asyncio
async def test_creates_one_schedule_row() -> None:
    store = ChatStore.in_memory()
    out = await _invoke(
        store,
        {
            "instruction": "water the plants",
            "trigger_kind": "every",
            "trigger_expr": "300",
        },
    )
    rows = await store.list_schedules()
    assert len(rows) == 1
    (row,) = rows
    assert row.agent == "bot"  # pinned to the active agent
    assert row.input == "water the plants"
    assert row.trigger_kind == "every"
    assert row.trigger_expr == "300"
    assert row.active is True
    assert row.session_id == "s1"  # continues THIS conversation by default
    assert row.last_session_id is None
    assert row.next_fire == pytest.approx(row.created_at + 300, abs=2.0)
    assert row.name is None
    assert "Scheduled" in out


async def test_a_schedule_made_in_a_task_chat_fires_as_a_new_chat() -> None:
    # A task's chat takes no fire: nothing may continue it but its parent.
    store = ChatStore.in_memory()
    await store.upsert("p1", agent="bot", title="chat")
    await store.upsert("s1", agent="bot", title="task", parent_id="p1")
    out = await _invoke(
        store,
        {"instruction": "check", "trigger_kind": "every", "trigger_expr": "300"},
    )
    (row,) = await store.list_schedules()
    assert row.session_id is None and "as a new chat" in out


async def test_a_named_schedule_keeps_its_name() -> None:
    store = ChatStore.in_memory()
    args = {"instruction": "x", "trigger_kind": "every", "trigger_expr": "300"}
    await _invoke(store, {**args, "name": " Plant care "})
    (row,) = await store.list_schedules()
    assert row.name == "Plant care"
    listed = await _make_list_tool(store).invoke({}, _ctx())
    assert "[Plant care]" in listed


@pytest.mark.asyncio
async def test_continue_session_pins_current_session() -> None:
    store = ChatStore.in_memory()
    await _invoke(
        store,
        {
            "instruction": "follow up",
            "trigger_kind": "every",
            "trigger_expr": "300",
            "continue_session": True,
        },
        ctx=_ctx(session_id="sess-42"),
    )
    (row,) = await store.list_schedules()
    assert row.session_id == "sess-42"


@pytest.mark.asyncio
async def test_continue_session_false_starts_fresh() -> None:
    # The opt-out: continue_session=False forces a fresh session per fire even
    # when this run has a session.
    store = ChatStore.in_memory()
    await _invoke(
        store,
        {
            "instruction": "digest",
            "trigger_kind": "every",
            "trigger_expr": "300",
            "continue_session": False,
        },
        ctx=_ctx(session_id="sess-42"),
    )
    (row,) = await store.list_schedules()
    assert row.session_id is None


@pytest.mark.asyncio
async def test_continue_session_without_a_session_stays_fresh() -> None:
    # continue_session=True but the run has no session → fall back to fresh.
    store = ChatStore.in_memory()
    await _invoke(
        store,
        {
            "instruction": "x",
            "trigger_kind": "every",
            "trigger_expr": "300",
            "continue_session": True,
        },
        ctx=_ctx(session_id=None),
    )
    (row,) = await store.list_schedules()
    assert row.session_id is None


@pytest.mark.asyncio
async def test_at_accepts_both_iso_and_epoch() -> None:
    store = ChatStore.in_memory()
    await _invoke(
        store,
        {"instruction": "epoch", "trigger_kind": "at", "trigger_expr": "2000000000"},
    )
    await _invoke(
        store,
        {
            "instruction": "iso",
            "trigger_kind": "at",
            "trigger_expr": "2033-05-18T03:33",
        },
    )
    by_input = {r.input: r for r in await store.list_schedules()}
    assert float(by_input["epoch"].trigger_expr) == 2_000_000_000.0
    assert float(by_input["iso"].trigger_expr) > 1_900_000_000
    assert by_input["iso"].trigger_kind == "at"


@pytest.mark.asyncio
async def test_pins_agent_from_context() -> None:
    store = ChatStore.in_memory()
    await _invoke(
        store,
        {"instruction": "x", "trigger_kind": "every", "trigger_expr": "300"},
        ctx=_ctx(agent_name="researcher"),
    )
    (row,) = await store.list_schedules()
    assert row.agent == "researcher"


async def test_a_schedule_fires_on_its_chats_agent_not_a_namesake() -> None:
    """Two served agents cloned from one share its name: the schedule keeps
    the key its chat's agent is served under, or its fires would run on
    whichever key the name finds first."""
    store = ChatStore.in_memory()
    args = {"instruction": "x", "trigger_kind": "every", "trigger_expr": "300"}
    fast = ScriptedProvider([text("fast fired")])
    smart = ScriptedProvider(
        [call("schedule_run", args, call_id="c1"), text("set"), text("smart fired")]
    )
    base = Agent(name="assistant", plugins=[Scheduling(store)])
    app = create_app(
        {"fast": base.clone(model=fast), "smart": base.clone(model=smart)},
        store=store,
        titles=False,
    )
    async with _client(app) as ac:
        task, _ = _spawn(
            ac,
            "/api/chat/stream",
            json={"message": "please", "session_id": "s1", "agent": "smart"},
        )
        await _wait_run(ac, "s1", status="blocked_on_approval")
        await ac.post(
            "/api/chat/approve",
            json={"session_id": "s1", "call_id": "c1", "decision": "approve"},
        )
        await asyncio.wait_for(task, timeout=5)
        await _drain_runs(app.state.deps)
        (row,) = await store.list_schedules()
        assert row.agent == "smart"
        await Scheduler(app.state.deps).fire_now(row)
        rec = await _wait_outcome(store, f"schedule:{row.id}")
    assert (rec.agent, rec.status) == ("smart", "completed")
    assert (len(fast.calls), len(smart.calls)) == (0, 3)


@pytest.mark.asyncio
async def test_invalid_interval_creates_no_row() -> None:
    store = ChatStore.in_memory()
    out = await _invoke(
        store, {"instruction": "x", "trigger_kind": "every", "trigger_expr": "0"}
    )
    assert "couldn't schedule" in out.lower()
    assert len(await store.list_schedules()) == 0


@pytest.mark.asyncio
async def test_unparseable_at_time_creates_no_row() -> None:
    store = ChatStore.in_memory()
    out = await _invoke(
        store, {"instruction": "x", "trigger_kind": "at", "trigger_expr": "whenever"}
    )
    assert "at" in out.lower()  # the friendly "couldn't parse the 'at' time" hint
    assert len(await store.list_schedules()) == 0


@pytest.mark.asyncio
async def test_empty_instruction_is_refused() -> None:
    store = ChatStore.in_memory()
    out = await _invoke(
        store, {"instruction": "   ", "trigger_kind": "every", "trigger_expr": "300"}
    )
    assert "empty" in out.lower()
    assert len(await store.list_schedules()) == 0


@pytest.mark.asyncio
async def test_plugin_contributes_tools_and_instructions() -> None:
    inst = await Scheduling(ChatStore.in_memory()).setup(_ctx())
    assert {t.name for t in inst.tools} == {
        "schedule_run",
        "list_schedules",
        "cancel_schedule",
        "start_session",
    }
    assert inst.instructions  # non-empty guidance steers the model


# --------------------------------------------------------------------------- #
# unit: stop conditions (until + safety nets)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_until_with_safety_nets_persists() -> None:
    store = ChatStore.in_memory()
    out = await _invoke(
        store,
        {
            "instruction": "check the log",
            "trigger_kind": "every",
            "trigger_expr": "60",
            "until": "it says ready",
            "max_fires": 120,
            "expires_at": "2033-05-18T03:33",
        },
    )
    (row,) = await store.list_schedules()
    assert row.until == "it says ready"
    assert row.max_fires == 120
    assert row.expires_at is not None and row.expires_at > 1_900_000_000
    assert "stops when" in out


def test_until_is_where_a_stop_condition_goes() -> None:
    # Written only into the instruction, a condition never stops anything:
    # the tool's own description sends it to `until`.
    until = _make_tool(ChatStore.in_memory()).parameters["properties"]["until"]
    assert "not in `instruction`" in until["description"]


@pytest.mark.asyncio
async def test_until_requires_a_safety_net() -> None:
    store = ChatStore.in_memory()
    out = await _invoke(
        store,
        {
            "instruction": "check",
            "trigger_kind": "every",
            "trigger_expr": "60",
            "until": "log says ready",
        },
    )
    assert "safety net" in out.lower()
    assert len(await store.list_schedules()) == 0


@pytest.mark.asyncio
async def test_until_rejected_for_one_shot() -> None:
    store = ChatStore.in_memory()
    out = await _invoke(
        store,
        {
            "instruction": "x",
            "trigger_kind": "at",
            "trigger_expr": "2000000000",
            "until": "y",
            "max_fires": 3,
        },
    )
    assert "repeating" in out.lower()
    assert len(await store.list_schedules()) == 0


@pytest.mark.asyncio
async def test_bad_max_fires_refused() -> None:
    store = ChatStore.in_memory()
    out = await _invoke(
        store,
        {
            "instruction": "x",
            "trigger_kind": "every",
            "trigger_expr": "60",
            "max_fires": 0,
        },
    )
    assert "max_fires" in out
    assert len(await store.list_schedules()) == 0


@pytest.mark.asyncio
async def test_bad_expires_at_refused() -> None:
    store = ChatStore.in_memory()
    out = await _invoke(
        store,
        {
            "instruction": "x",
            "trigger_kind": "every",
            "trigger_expr": "60",
            "expires_at": "whenever",
        },
    )
    assert "expires_at" in out
    assert len(await store.list_schedules()) == 0


# --------------------------------------------------------------------------- #
# unit: list_schedules / cancel_schedule
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_cancel_schedule_deactivates_with_reason() -> None:
    store = ChatStore.in_memory()
    await _invoke(
        store,
        {"instruction": "water", "trigger_kind": "every", "trigger_expr": "300"},
    )
    (row,) = await store.list_schedules()

    out = await _make_cancel_tool(store).invoke(
        {"schedule_id": row.id, "reason": "user asked"}, _ctx()
    )
    assert "stopped" in out
    after = await store.get_schedule(row.id)
    assert after is not None and not after.active
    assert after.finished_reason == "user asked"

    # A second cancel reports already-inactive instead of overwriting.
    again = await _make_cancel_tool(store).invoke(
        {"schedule_id": row.id, "reason": "again"}, _ctx()
    )
    assert "already inactive" in again
    after = await store.get_schedule(row.id)
    assert after is not None and after.finished_reason == "user asked"


@pytest.mark.asyncio
async def test_cancel_unknown_id_points_at_list() -> None:
    store = ChatStore.in_memory()
    out = await _make_cancel_tool(store).invoke(
        {"schedule_id": "nope", "reason": "x"}, _ctx()
    )
    assert "list_schedules" in out


@pytest.mark.asyncio
async def test_list_schedules_reports_status_and_condition() -> None:
    store = ChatStore.in_memory()
    assert "No schedules" in await _make_list_tool(store).invoke({}, _ctx())

    await _invoke(
        store,
        {
            "instruction": "check the log",
            "trigger_kind": "every",
            "trigger_expr": "60",
            "until": "ready",
            "max_fires": 5,
        },
    )
    (row,) = await store.list_schedules()
    await store.set_schedule_active(row.id, active=False, finished_reason="expired")

    out = await _make_list_tool(store).invoke({}, _ctx())
    assert row.id in out
    assert "until: ready" in out
    assert "0/5" in out
    assert "done (expired)" in out


# --------------------------------------------------------------------------- #
# integration: the approval gate + the GET /api/schedules contract
# --------------------------------------------------------------------------- #


def _scheduling_app(store: ChatStore):
    provider = ScriptedProvider(
        [
            call(
                "schedule_run",
                {
                    "instruction": "water the plants",
                    "trigger_kind": "every",
                    "trigger_expr": "3600",
                },
                call_id="c1",
            ),
            text("done"),
        ]
    )
    agent = Agent(name="bot", model=provider, plugins=[Scheduling(store)])
    return create_app(agent, store=store, titles=False)


@pytest.mark.asyncio
async def test_stream_approve_creates_schedule() -> None:
    store = ChatStore.in_memory()
    app = _scheduling_app(store)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "please", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", status="blocked_on_approval")  # gated, not auto-run
        await ac.post(
            "/api/chat/approve",
            json={"session_id": "s1", "call_id": "c1", "decision": "approve"},
        )
        await asyncio.wait_for(task, timeout=5)
        rows = (await ac.get("/api/schedules")).json()
    assert len(rows) == 1
    assert rows[0]["input"] == "water the plants"
    assert rows[0]["agent"] == "bot"
    assert rows[0]["trigger_kind"] == "every"


@pytest.mark.asyncio
async def test_stream_deny_creates_nothing() -> None:
    store = ChatStore.in_memory()
    app = _scheduling_app(store)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "please", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", status="blocked_on_approval")
        await ac.post(
            "/api/chat/approve",
            json={"session_id": "s1", "call_id": "c1", "decision": "deny"},
        )
        await asyncio.wait_for(task, timeout=5)
        rows = (await ac.get("/api/schedules")).json()
    assert rows == []


# --------------------------------------------------------------------------- #
# integration: a tool-created row actually fires through the Scheduler
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_tool_created_row_fires_via_scheduler() -> None:
    store = ChatStore.in_memory()
    provider = ScriptedProvider([text("fired output")])
    agent = Agent(name="bot", model=provider, plugins=[Scheduling(store)])
    app = create_app(agent, store=store, titles=False)
    deps = app.state.deps

    # A one-shot 'at' a second in the past → immediately due.
    await _invoke(
        store,
        {
            "instruction": "do the thing",
            "trigger_kind": "at",
            "trigger_expr": str(time.time() - 1),
        },
    )
    await Scheduler(deps).run_due()
    await _drain_runs(deps)

    (row,) = await store.list_schedules()
    assert row.active is False  # one-shot deactivated after firing
    assert row.last_session_id is not None  # it fired into a fresh session
    assert provider.calls  # the scheduled agent actually ran


@pytest.mark.asyncio
async def test_fired_run_cancels_its_own_schedule_without_approval() -> None:
    """The full stop-condition loop: a fired run sees the protocol block,
    calls ``cancel_schedule`` on its own schedule, and the clientless run
    completes without parking on an approval."""
    store = ChatStore.in_memory()
    await _invoke(
        store,
        {
            "instruction": "check the log",
            "trigger_kind": "every",
            "trigger_expr": "60",
            "until": "it says ready",
            "max_fires": 10,
            "continue_session": False,
        },
    )
    (row,) = await store.list_schedules()
    await store.set_schedule_active(row.id, active=True, next_fire=time.time() - 1)

    provider = ScriptedProvider(
        [
            call(
                "cancel_schedule",
                {"schedule_id": row.id, "reason": "log says ready"},
                call_id="c1",
            ),
            text("condition met — schedule stopped"),
        ]
    )
    agent = Agent(name="bot", model=provider, plugins=[Scheduling(store)])
    app = create_app(agent, store=store, titles=False)
    deps = app.state.deps

    await Scheduler(deps).run_due()
    await _drain_runs(deps)

    after = await store.get_schedule(row.id)
    assert after is not None
    assert not after.active  # the run stopped its own schedule…
    assert after.finished_reason == "log says ready"
    # …and the advancing mark_fired didn't resurrect it (see store.mark_fired).
    rec = await _wait_outcome(store, f"schedule:{row.id}")
    assert rec.status == "completed"  # no approval parking, no failure


# --------------------------------------------------------------------------- #
# start_session: a new top-level chat, started now
# --------------------------------------------------------------------------- #


def _start_app(store: ChatStore, args: dict, **kwargs):
    # Both runs answer "done", so the order the parent's second turn and the
    # new chat's first one reach the shared script doesn't matter.
    provider = ScriptedProvider(
        [call("start_session", args, call_id="c1"), text("done"), text("done")]
    )
    agent = Agent(name="bot", model=provider, plugins=[Scheduling(store)])
    return create_app(agent, store=store, titles=False, **kwargs)


@pytest.mark.asyncio
async def test_start_session_opens_a_spawned_chat() -> None:
    store = ChatStore.in_memory()
    app = _start_app(store, {"instruction": "research tides", "title": "Tides"})
    async with _client(app) as ac:
        res = await ac.post("/api/chat", json={"message": "go", "session_id": "s1"})
        assert res.status_code == 200
        await _drain_runs(app.state.deps)
        listed = (await ac.get("/api/sessions")).json()
        (new,) = [s for s in listed if s["id"] != "s1"]
        detail = (await ac.get(f"/api/sessions/{new['id']}")).json()
        parent = (await ac.get("/api/sessions/s1")).json()
    # Top-level (no owner), marked as spawned, titled as asked.
    assert new["parent_id"] is None
    assert new["origin_kind"] == "spawn"
    assert new["title"] == "Tides"
    assert detail["origin"]["kind"] == "spawn"
    assert detail["origin"]["session_id"] == "s1"
    assert detail["origin"]["exists"] is True
    # It ran the instruction, recorded under its own source.
    assert detail["entries"][0]["content"] == "research tides"
    assert detail["entries"][0]["origin"] == "agent"  # the model's words
    rec = await _wait_outcome(store, "spawn:s1")
    assert rec.session_id == new["id"] and rec.status == "completed"
    # The tool result names the chat; nothing is reported back beyond that.
    result = next(e for e in parent["entries"] if e["role"] == "tool")
    assert new["id"] in result["content"]
    assert parent["entries"][-1]["content"] == "done"


@pytest.mark.asyncio
async def test_start_session_at_the_cap_leaves_no_chat() -> None:
    store = ChatStore.in_memory()
    # The parent's own run takes the only slot.
    app = _start_app(store, {"instruction": "x"}, max_background_runs=1)
    async with _client(app) as ac:
        await ac.post("/api/chat", json={"message": "go", "session_id": "s1"})
        listed = (await ac.get("/api/sessions")).json()
        parent = (await ac.get("/api/sessions/s1")).json()
    assert [s["id"] for s in listed] == ["s1"]
    result = next(e for e in parent["entries"] if e["role"] == "tool")
    assert result["is_error"] is True
    assert "concurrent-run limit" in result["content"]


@pytest.mark.asyncio
async def test_start_session_needs_the_web_app() -> None:
    from lovia.exceptions import ToolError
    from lovia.web.scheduling import _make_start_tool

    tool = _make_start_tool()
    with pytest.raises(ToolError, match="empty"):
        await tool.invoke({"instruction": "  "}, _ctx())
    # Outside a supervised run there is no app to open the chat in.
    with pytest.raises(ToolError, match="web app"):
        await tool.invoke({"instruction": "go"}, _ctx())


@pytest.mark.asyncio
async def test_start_session_cancelled_mid_start_leaves_no_chat() -> None:
    store = ChatStore.in_memory()
    provider = ScriptedProvider(
        [call("start_session", {"instruction": "x"}, call_id="c1"), text("done")]
    )
    # A tool timeout cancels the start after the chat row is written.
    agent = Agent(
        name="bot",
        model=provider,
        plugins=[Scheduling(store)],
        default_tool_timeout=0.2,
    )
    app = create_app(agent, store=store, titles=False)
    workspaces = app.state.deps.workspaces
    bind, closed = workspaces.bind, []

    async def slow_bind(sid, agent, attachments=None):
        if sid != "s1":  # the new chat's start hangs past the timeout
            await asyncio.sleep(10)
        return await bind(sid, agent, attachments)

    async def close(sid, *, keep_records):
        assert not keep_records
        closed.append(sid)

    workspaces.bind, workspaces.close = slow_bind, close
    async with _client(app) as ac:
        await ac.post("/api/chat", json={"message": "go", "session_id": "s1"})
        listed = (await ac.get("/api/sessions")).json()
        parent = (await ac.get("/api/sessions/s1")).json()
    assert [s["id"] for s in listed] == ["s1"]
    assert len(closed) == 1 and closed[0] != "s1"
    result = next(e for e in parent["entries"] if e["role"] == "tool")
    assert result["is_error"] is True
    assert not app.state.deps.supervisor.get(closed[0])


# --------------------------------------------------------------------------- #
# start_session(workspace=): the new chat in another directory
# --------------------------------------------------------------------------- #


def _elsewhere_app(
    store: ChatStore, root, workspace: str, *, mode: str = "trusted", switch=True
):
    from lovia.web import WorkspaceSwitch
    from lovia.workspace import Workspace

    provider = ScriptedProvider(
        [
            call(
                "start_session",
                {"instruction": "tidy up", "workspace": workspace},
                call_id="c1",
            ),
            text("done"),
            text("done"),
        ]
    )
    agent = Agent(
        name="bot",
        model=provider,
        plugins=[Workspace.local(str(root), mode=mode), Scheduling(store)],
    )
    return create_app(
        agent,
        store=store,
        titles=False,
        workspaces=WorkspaceSwitch() if switch else None,
    )


def _tool_result(detail: dict) -> dict:
    return next(e for e in detail["entries"] if e["role"] == "tool")


@pytest.mark.asyncio
async def test_start_session_in_another_directory(tmp_path) -> None:
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    store = ChatStore.in_memory()
    app = _elsewhere_app(store, here, str(there))
    seen: list[dict] = []
    emit = app.state.deps.emit
    app.state.deps.emit = lambda kind, data: (
        seen.append({kind: data}),
        emit(kind, data),
    )[1]
    async with _client(app) as ac:
        res = await ac.post("/api/chat", json={"message": "go", "session_id": "s1"})
        assert res.status_code == 200
        await _drain_runs(app.state.deps)
        listed = (await ac.get("/api/sessions")).json()
        folders = (await ac.get("/api/workspaces")).json()["workspaces"]
    (new,) = [s for s in listed if s["id"] != "s1"]
    where = there.resolve().as_posix()
    # The new chat works there; the one that started it stays where it was.
    assert new["workspace_root"] == where
    assert next(s for s in listed if s["id"] == "s1")["workspace_root"] != where
    # The folder is listed, and the event says which, so an open page shows it.
    assert where in [f["root"] for f in folders]
    created = {
        e["session_created"]["session_id"]: e["session_created"]
        for e in seen
        if "session_created" in e
    }
    assert created[new["id"]]["workspace_root"] == where
    assert "workspace_root" not in created["s1"]


@pytest.mark.asyncio
async def test_start_session_in_its_own_directory_needs_no_switch(tmp_path) -> None:
    store = ChatStore.in_memory()
    # Spelled out, the chat's own directory is no change: nothing is asked of
    # the server, and the event carries no folder to look up.
    app = _elsewhere_app(store, tmp_path, str(tmp_path), switch=False)
    async with _client(app) as ac:
        await ac.post("/api/chat", json={"message": "go", "session_id": "s1"})
        await _drain_runs(app.state.deps)
        listed = (await ac.get("/api/sessions")).json()
    assert len(listed) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("named", ["notes", "ssh://box/srv/app"])
async def test_start_session_takes_only_a_local_absolute_path(
    tmp_path, named: str
) -> None:
    store = ChatStore.in_memory()
    app = _elsewhere_app(store, tmp_path, named)
    async with _client(app) as ac:
        await ac.post("/api/chat", json={"message": "go", "session_id": "s1"})
        listed = (await ac.get("/api/sessions")).json()
        parent = (await ac.get("/api/sessions/s1")).json()
    assert [s["id"] for s in listed] == ["s1"]
    assert "not an absolute path" in _tool_result(parent)["content"]


@pytest.mark.asyncio
async def test_start_session_elsewhere_is_refused_where_chats_cant_move(
    tmp_path,
) -> None:
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    store = ChatStore.in_memory()
    # Without a switch the binding would quietly be the agent's own
    # directory: the task must not start there instead.
    app = _elsewhere_app(store, here, str(there), switch=False)
    async with _client(app) as ac:
        await ac.post("/api/chat", json={"message": "go", "session_id": "s1"})
        listed = (await ac.get("/api/sessions")).json()
        parent = (await ac.get("/api/sessions/s1")).json()
    assert [s["id"] for s in listed] == ["s1"]
    result = _tool_result(parent)
    assert result["is_error"] is True
    assert "can't work in another directory" in result["content"]


@pytest.mark.asyncio
async def test_start_session_elsewhere_must_be_a_directory_the_server_allows(
    tmp_path,
) -> None:
    store = ChatStore.in_memory()
    app = _elsewhere_app(store, tmp_path, str(tmp_path / "missing"))
    async with _client(app) as ac:
        await ac.post("/api/chat", json={"message": "go", "session_id": "s1"})
        listed = (await ac.get("/api/sessions")).json()
        parent = (await ac.get("/api/sessions/s1")).json()
    assert [s["id"] for s in listed] == ["s1"]
    assert "Couldn't start a chat" in _tool_result(parent)["content"]


@pytest.mark.asyncio
async def test_start_session_elsewhere_asks_once_in_coding_mode(tmp_path) -> None:
    here, there = tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()
    store = ChatStore.in_memory()
    app = _elsewhere_app(store, here, str(there), mode="coding")
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1", status="blocked_on_approval")
        # Nothing started while the question stands.
        assert [s["id"] for s in (await ac.get("/api/sessions")).json()] == ["s1"]
        await ac.post(
            "/api/chat/approve",
            json={"session_id": "s1", "call_id": "c1", "decision": "approve"},
        )
        await asyncio.wait_for(task, timeout=5)
        await _drain_runs(app.state.deps)
        listed = (await ac.get("/api/sessions")).json()
    (new,) = [s for s in listed if s["id"] != "s1"]
    assert new["workspace_root"] == there.resolve().as_posix()


def test_start_permission_asks_only_for_another_directory(tmp_path) -> None:
    from lovia.web.run_deps import RUN_SERVER
    from lovia.web.scheduling import _start_permission
    from lovia.web.workspaces import ChatBinding
    from lovia.workspace import WorkspacePolicy

    here = tmp_path.resolve().as_posix()

    def verdict(workspace, policy=None, *, root=here, switch=True):
        server = SimpleNamespace(
            run_snapshot=lambda sid: ChatBinding(root, None),
            workspace_switch=object() if switch else None,
        )
        ctx = _ctx()
        ctx.workspace = SimpleNamespace(policy=policy or WorkspacePolicy.coding())
        token = RUN_SERVER.set(server)
        try:
            return _start_permission({"workspace": workspace}, ctx)
        finally:
            RUN_SERVER.reset(token)

    assert verdict(None).action == "allow"
    assert verdict(here).action == "allow"  # its own, spelled out
    assert verdict("relative/dir").action == "allow"  # the tool refuses it
    asked = verdict(str(tmp_path / "other"))
    assert asked.action == "ask"
    assert str(tmp_path.resolve() / "other") in asked.reason
    # One grant for the chat; the prompt named the directory.
    assert asked.scopes == ("start_session:elsewhere",)
    # A shell that already goes anywhere unasked: a prompt would protect nothing.
    other = str(tmp_path / "other")
    assert verdict(other, WorkspacePolicy.trusted()).action == "allow"
    # ...which a shell on another host does not: however freely it runs
    # there, it reaches nothing on this machine.
    remote = verdict(other, WorkspacePolicy.trusted(), root="ssh://box/srv/app")
    assert remote.action == "ask"
    # Where chats can't move the tool refuses: nobody is asked about a start
    # that cannot happen.
    assert verdict(other, switch=False).action == "allow"
