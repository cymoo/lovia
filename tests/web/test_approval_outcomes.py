"""Approval outcomes kept for replay (#349): how each asked call was settled,
stored per chat and call id, and handed back with the chat's history."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from lovia.stores import InMemorySession  # noqa: E402
from lovia.transcript import AssistantTextEntry, InputEntry  # noqa: E402
from lovia.web import ChatStore  # noqa: E402
from lovia.web.store import (  # noqa: E402
    _MIGRATIONS,
    ApprovalRow,
    _approval_outcomes,
)

from ..scripted_provider import call, text  # noqa: E402
from .test_grants import _agent, _app, _client, _run_until_approval  # noqa: E402
from .test_supervisor import _spawn, _wait_run  # noqa: E402


def _row(call_id: str = "c1", outcome: str = "approve", **kw) -> ApprovalRow:
    fields = {
        "name": "push",
        "arguments": "{}",
        "cause": "user",
        "reason": "",
        "scopes": ("shell:git push",),
        "decided_at": 1.0,
        **kw,
    }
    return ApprovalRow(call_id=call_id, outcome=outcome, **fields)  # type: ignore[arg-type]


# ---------------------------------------------------------------- store ---


async def test_outcomes_roundtrip_last_wins_and_go_with_the_chat() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1", agent="bot")
    await store.record_approval("s1", _row("c1", "approve"))
    await store.record_approval("s1", _row("c2", "deny", reason="not now"))
    # A later settlement of the same id replaces the first.
    await store.record_approval("s1", _row("c1", "cancel", cause="cancel"))
    rows = {r.call_id: r for r in await store.list_approvals("s1")}
    assert rows["c1"].outcome == "cancel" and rows["c1"].cause == "cancel"
    assert rows["c2"] == _row("c2", "deny", reason="not now")
    # A chat that no longer exists (deleted while its run wound down) gets none.
    await store.record_approval("gone", _row())
    assert await store.list_approvals("gone") == []

    # Arguments too long to keep are not: the call is then known by id and tool.
    await store.record_approval(
        "s1", _row("c3", arguments='{"a": "' + "x" * 5000 + '"}')
    )
    assert {r.call_id: r for r in await store.list_approvals("s1")}[
        "c3"
    ].arguments is None

    await store.delete("s1")
    assert await store.list_approvals("s1") == []

    await store.upsert("s2")
    await store.record_approval("s2", _row())
    await store.delete_all()
    assert await store.list_approvals("s2") == []


async def test_deleting_a_chat_drops_its_tasks_outcomes() -> None:
    store = ChatStore.in_memory()
    await store.upsert("p", agent="bot")
    await store.upsert("t", agent="bot", parent_id="p")
    await store.record_approval("t", _row())
    await store.delete("p")
    assert await store.list_approvals("t") == []


async def test_a_fork_and_a_forked_task_carry_the_outcomes() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1", agent="bot")
    await store.session.append(
        "s1", [InputEntry(role="user", content="go"), AssistantTextEntry(content="ok")]
    )
    await store.record_approval("s1", _row("c1", "deny", reason="no"))
    fork = await store.fork("s1")
    assert fork is not None
    assert await store.list_approvals(fork) == await store.list_approvals("s1")
    await store.copy_approvals("s1", "task")
    assert await store.list_approvals("task") == await store.list_approvals("s1")


async def test_outcomes_table_reaches_an_existing_database(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    ChatStore(InMemorySession(), meta_path=path)
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE chat_approvals")
    conn.execute(
        "UPDATE lovia_schema SET version = ? WHERE store = 'chat'",
        (_MIGRATIONS.index(_approval_outcomes),),
    )
    conn.commit()
    conn.close()
    store = ChatStore(InMemorySession(), meta_path=path)
    await store.upsert("s1")
    await store.record_approval("s1", _row())
    assert len(await store.list_approvals("s1")) == 1


# ------------------------------------------------------------ HTTP flow ---


async def _approvals(ac, sid: str) -> dict:
    return (await ac.get(f"/api/sessions/{sid}")).json()["approvals"]


async def test_a_settled_approval_comes_back_with_the_history(tmp_path: Path) -> None:
    agent = _agent(
        tmp_path,
        call("push", {}, call_id="c1"),
        text("first"),
        call("push", {}, call_id="c2"),
        text("second"),
        call("push", {}, call_id="c3"),
        text("third"),
    )
    async with _client(_app(agent)) as ac:
        task, _ = await _run_until_approval(ac, "s1")
        await ac.post(
            "/api/chat/approve",
            json={
                "session_id": "s1",
                "call_id": "c1",
                "decision": "approve",
                "remember": True,
            },
        )
        await asyncio.wait_for(task, timeout=5)
        await _wait_run(ac, "s1", gone=True)
        (c1,) = (await _approvals(ac, "s1")).values()
        assert c1["name"] == "push" and c1["decided_at"] > 0
        assert json.loads(c1["arguments"]) == {}
        assert {k: c1[k] for k in ("outcome", "cause", "reason", "scopes")} == {
            "outcome": "approve",
            "cause": "user",
            "reason": "",
            "scopes": ["shell:git push"],
        }

        # Remembered: answered before anyone saw it.
        task, _ = _spawn_turn(ac, "again")
        await asyncio.wait_for(task, timeout=5)
        c2 = (await _approvals(ac, "s1"))["c2"]
        assert (c2["outcome"], c2["cause"]) == ("auto", None)

        # Denied with a reason, once the grant is gone.
        (grant,) = (await ac.get("/api/sessions/s1/grants")).json()
        await ac.delete(
            "/api/sessions/s1/grants",
            params={"scope": grant["scope"], "context": grant["context"]},
        )
        task, _ = _spawn_turn(ac, "once more")
        await _wait_run(ac, "s1", status="blocked_on_approval")
        await ac.post(
            "/api/chat/approve",
            json={
                "session_id": "s1",
                "call_id": "c3",
                "decision": "deny",
                "reason": "open a PR instead",
            },
        )
        await asyncio.wait_for(task, timeout=5)
        c3 = (await _approvals(ac, "s1"))["c3"]
        assert (c3["outcome"], c3["reason"]) == ("deny", "open a PR instead")


async def test_a_stop_records_the_card_as_cancelled(tmp_path: Path) -> None:
    agent = _agent(tmp_path, call("push", {}, call_id="c1"), text("ok"))
    async with _client(_app(agent)) as ac:
        task, _ = await _run_until_approval(ac, "s1")
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        await asyncio.wait_for(task, timeout=5)
        await _wait_run(ac, "s1", gone=True)
        c1 = (await _approvals(ac, "s1"))["c1"]
        # The stop's reason is not a person's: nothing to show.
        assert (c1["outcome"], c1["cause"], c1["reason"]) == ("cancel", "cancel", "")


def _spawn_turn(ac, message: str):
    return _spawn(ac, "/api/chat/stream", json={"message": message, "session_id": "s1"})
