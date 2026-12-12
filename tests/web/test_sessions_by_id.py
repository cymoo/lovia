"""``GET /api/sessions?ids=``: chats' list rows by id — task and archived
chats too; a deleted chat is simply absent."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from lovia import Agent  # noqa: E402
from lovia.web.store import ChatStore, RunRow  # noqa: E402

from ..scripted_provider import ScriptedProvider  # noqa: E402
from .test_supervisor import _client  # noqa: E402
from .test_web import _app  # noqa: E402


async def _seeded() -> ChatStore:
    store = ChatStore.in_memory()
    await store.upsert("chat", agent="bot", title="chat")
    await store.upsert("task", agent="bot", title="[t1] dig", parent_id="chat")
    await store.upsert("old", agent="bot", title="put away")
    await store.start_run(
        RunRow(
            id="r1",
            session_id="task",
            agent="bot",
            source="subagent:task",
            status="running",
            error=None,
            started_at=1.0,
            finished_at=None,
            usage=None,
        )
    )
    await store.finish_run("r1", status="completed", error=None, usage=None)
    return store


def _bot() -> Agent:
    return Agent(name="bot", model=ScriptedProvider([]))


async def test_chats_by_id_come_as_list_rows_in_the_order_asked() -> None:
    store = await _seeded()
    app = _app(_bot(), store=store)
    async with _client(app) as ac:
        patch = await ac.patch("/api/sessions/old", json={"archived": True})
        assert patch.status_code == 200
        res = await ac.get("/api/sessions", params={"ids": "task,gone,old,chat,task"})
        assert res.status_code == 200
        rows = res.json()
        # A task chat and an archived one too; an id with no chat is left out.
        assert [r["id"] for r in rows] == ["task", "old", "chat"]
        task, old, chat = rows
        assert task["parent_id"] == "chat" and task["last_run_status"] == "completed"
        assert task["last_run_ended_at"] is not None
        assert old["archived"] is True
        assert chat["title"] == "chat" and chat["parent_id"] is None
        # The same row the list gives.
        (listed,) = [
            r for r in (await ac.get("/api/sessions")).json() if r["id"] == "chat"
        ]
        assert chat == listed
        assert (await ac.get("/api/sessions", params={"ids": ""})).json() == []


async def test_a_deleted_chat_is_absent_with_its_tasks() -> None:
    store = await _seeded()
    app = _app(_bot(), store=store)
    async with _client(app) as ac:
        assert (await ac.delete("/api/sessions/chat")).status_code == 200
        rows = (await ac.get("/api/sessions", params={"ids": "chat,task,old"})).json()
    assert [r["id"] for r in rows] == ["old"]


async def test_ids_are_capped_and_stand_alone() -> None:
    app = _app(_bot(), store=await _seeded())
    async with _client(app) as ac:
        at_most = ",".join(f"s{i}" for i in range(100))
        assert (await ac.get("/api/sessions", params={"ids": at_most})).json() == []
        too_many = ",".join(f"s{i}" for i in range(101))
        for params in (
            {"ids": too_many},
            {"ids": "chat", "q": "chat"},
            {"ids": "chat", "parent": "chat"},
        ):
            res = await ac.get("/api/sessions", params=params)
            assert res.status_code == 400, params
            assert res.json()["detail"]["code"] == "invalid_request"


async def test_get_many_reads_past_one_chunk() -> None:
    store = ChatStore.in_memory()
    for sid in ("a", "b"):
        await store.upsert(sid, agent="bot")
    ids = [f"x{i}" for i in range(950)]
    # "b" in the first chunk of 900, "a" in the second.
    found = await store.get_many([*ids[:10], "b", *ids[10:], "a"])
    assert [m.id for m in found] == ["b", "a"]
