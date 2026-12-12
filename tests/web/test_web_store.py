"""Tests for ChatStore: metadata + title management."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

import pytest

from lovia.stores import InMemorySession
from lovia.transcript import TranscriptEntry, AssistantTextEntry
from lovia.web import ChatStore
from lovia.web.store import _MIGRATIONS, RunRow, ScheduleRow


def _journal_mode(path: Path) -> str:
    conn = sqlite3.connect(path)
    try:
        return str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    finally:
        conn.close()


async def test_sqlite_uses_wal_by_default(tmp_path: Path) -> None:
    # Three stores share this file with three separate locks; WAL is what
    # keeps the UI's reads off the checkpointer's write lock.
    path = tmp_path / "chat.db"
    await ChatStore.sqlite(path).upsert("s1", agent="bot")
    assert _journal_mode(path) == "wal"


async def test_sqlite_can_opt_out_of_wal(tmp_path: Path) -> None:
    path = tmp_path / "chat.db"
    await ChatStore.sqlite(path, wal=False).upsert("s1", agent="bot")
    assert _journal_mode(path) != "wal"


async def test_in_memory_roundtrip() -> None:
    store = ChatStore.in_memory()
    assert await store.list() == []
    await store.upsert("s1", agent="bot")
    metas = await store.list()
    assert len(metas) == 1
    assert metas[0].id == "s1"
    assert metas[0].agent == "bot"
    assert metas[0].title is None


async def test_set_title_and_truncate() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1")
    await store.set_title("s1", "  Hello World  " + "x" * 200)
    meta = await store.get("s1")
    assert meta is not None
    assert meta.title is not None
    assert meta.title.startswith("Hello World")
    assert len(meta.title) <= 120


async def test_set_title_if_unchanged_applies_when_provisional_intact() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1", title="Provisional")
    await store.set_title_if_unchanged("s1", "Generated Title", expected="Provisional")
    meta = await store.get("s1")
    assert meta is not None
    assert meta.title == "Generated Title"


async def test_set_title_if_unchanged_skips_after_manual_rename() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1", title="Provisional")
    # User renames before the background-generated title lands.
    await store.set_title("s1", "My Name")
    await store.set_title_if_unchanged("s1", "Generated Title", expected="Provisional")
    meta = await store.get("s1")
    assert meta is not None
    assert meta.title == "My Name"  # not clobbered


async def test_an_empty_title_clears_it_and_no_generated_one_replaces_it() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1", title="Provisional")
    await store.set_title("s1", "   ")
    meta = await store.get("s1")
    assert meta is not None and meta.title is None  # untitled, not ""
    # The first run's generated title lands after the clear: dropped.
    await store.set_title_if_unchanged("s1", "Generated Title", expected="Provisional")
    meta = await store.get("s1")
    assert meta is not None and meta.title is None


async def test_upsert_bumps_updated_at() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1")
    first = await store.get("s1")
    assert first is not None
    await store.upsert("s1")
    second = await store.get("s1")
    assert second is not None
    assert second.updated_at >= first.updated_at
    assert second.created_at == first.created_at


async def test_list_orders_by_updated_at_desc() -> None:
    store = ChatStore.in_memory()
    await store.upsert("old")
    await store.upsert("new")
    await store.upsert("old")  # bump old's updated_at
    ids = [m.id for m in await store.list()]
    assert ids == ["old", "new"]


async def test_list_and_search_paginate_with_offset() -> None:
    store = ChatStore.in_memory()
    for i in range(5):
        await store.upsert(f"s{i}", title=f"Chat {i}")

    # Most recent first: s4 … s0; offset walks down that order.
    assert [m.id for m in await store.list(limit=2)] == ["s4", "s3"]
    assert [m.id for m in await store.list(limit=2, offset=2)] == ["s2", "s1"]
    assert [m.id for m in await store.list(limit=2, offset=4)] == ["s0"]
    assert await store.list(limit=2, offset=5) == []

    # Search pages the same way.
    hits = [m.id for m in await store.search("Chat", limit=2, offset=2)]
    assert hits == ["s2", "s1"]


async def test_delete_removes_transcript_and_meta(tmp_path: Path) -> None:
    store = ChatStore.sqlite(tmp_path / "x.db")
    await store.upsert("s1")
    msg: TranscriptEntry = AssistantTextEntry(content="hi")
    await store.session.append("s1", [msg])
    assert (await store.session.load("s1")) != []
    assert (await store.get("s1")) is not None

    await store.delete("s1")
    assert (await store.session.load("s1")) == []
    assert (await store.get("s1")) is None


async def test_delete_drops_the_sessions_checkpoint(tmp_path: Path) -> None:
    """Deleting a chat must not strand its interrupted run's snapshot: once the
    metadata row is gone, ``active_run_id`` is unreadable and the checkpoint would
    leak forever (unreachable, never resumable, never cleaned up)."""
    from lovia.checkpointer import RunHead
    from lovia.messages import Usage

    store = ChatStore.sqlite(tmp_path / "x.db")
    assert store.checkpointer is not None
    await store.upsert("s1")
    await store.checkpointer.append(
        "run-1",
        [AssistantTextEntry(content="partial")],
        RunHead(agent_name="bot", usage=Usage(), turns=1, status="interrupted"),
    )
    await store.set_active_run_id("s1", "run-1")
    assert (await store.checkpointer.load("run-1")) is not None

    await store.delete("s1")
    assert (await store.checkpointer.load("run-1")) is None  # no orphan left behind


async def test_delete_takes_its_task_sessions_at_any_depth(tmp_path: Path) -> None:
    """Task sessions are listed only under their chat, so one outliving it
    would be unreachable rows forever."""
    from lovia.checkpointer import RunHead
    from lovia.messages import Usage

    store = ChatStore.sqlite(tmp_path / "x.db")
    assert store.checkpointer is not None
    tree = {"chat": None, "task": "chat", "subtask": "task", "other": None}
    for sid, parent in tree.items():
        await store.upsert(sid, parent_id=parent)
        await store.session.append(sid, [AssistantTextEntry(content=sid)])
        await store.start_run(_run_row(id=f"run-{sid}", session_id=sid))
        assert await store.put_ui_data(sid, b"{}") is not None
    await store.checkpointer.append(
        "cp-subtask",
        [AssistantTextEntry(content="partial")],
        RunHead(agent_name="bot", usage=Usage(), turns=1, status="interrupted"),
    )
    await store.set_active_run_id("subtask", "cp-subtask")
    assert sorted(await store.task_tree("chat")) == ["chat", "subtask", "task"]

    await store.delete("chat")
    for sid in ("chat", "task", "subtask"):
        assert await store.get(sid) is None
        assert await store.session.load(sid) == []
    assert await store.checkpointer.load("cp-subtask") is None
    assert [r.session_id for r in await store.list_runs()] == ["other"]
    assert await store.task_tree("other") == ["other"]  # a bystander is untouched
    assert await store.session.load("other") != []


async def test_delete_removes_one_snapshot_of_the_tree(monkeypatch) -> None:
    # A task added while the delete runs is left whole — never stripped of its
    # metadata while its transcript stays behind, unreachable.
    store = ChatStore.in_memory()
    await store.upsert("chat")
    entered, release = asyncio.Event(), asyncio.Event()
    clear = store.session.clear

    async def slow_clear(session_id: str) -> None:
        await clear(session_id)
        if session_id == "chat":
            entered.set()
            await release.wait()

    monkeypatch.setattr(store.session, "clear", slow_clear)
    deleting = asyncio.create_task(store.delete("chat"))
    await asyncio.wait_for(entered.wait(), 5)
    await store.upsert("late", parent_id="chat")
    await store.session.append("late", [AssistantTextEntry(content="kept")])
    release.set()
    await deleting
    assert await store.get("chat") is None
    assert await store.get("late") is not None
    assert await store.session.load("late") != []


async def test_a_failed_delete_leaves_every_chat_row(tmp_path: Path) -> None:
    # The chat tables share one transaction: a failure part way keeps the
    # chat listed, so the delete can be retried rather than half-done.
    path = tmp_path / "x.db"
    store = ChatStore.sqlite(path)
    await store.upsert("s1")
    await store.start_run(_run_row(id="a", session_id="s1"))
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE chat_ui_data")
    conn.commit()
    conn.close()

    with pytest.raises(sqlite3.OperationalError):
        await store.delete("s1")
    assert await store.get("s1") is not None
    assert [r.id for r in await store.list_runs()] == ["a"]


async def test_delete_all_drops_checkpoints(tmp_path: Path) -> None:
    from lovia.checkpointer import RunHead
    from lovia.messages import Usage

    store = ChatStore.sqlite(tmp_path / "x.db")
    assert store.checkpointer is not None
    for sid, rid in (("s1", "run-1"), ("s2", "run-2")):
        await store.upsert(sid)
        await store.checkpointer.append(
            rid,
            [AssistantTextEntry(content="partial")],
            RunHead(agent_name="bot", usage=Usage(), turns=1, status="interrupted"),
        )
        await store.set_active_run_id(sid, rid)

    await store.delete_all()
    assert (await store.checkpointer.load("run-1")) is None
    assert (await store.checkpointer.load("run-2")) is None
    assert (await store.list()) == []


async def test_sqlite_persists_across_instances(tmp_path: Path) -> None:
    path = tmp_path / "persist.db"
    s1 = ChatStore.sqlite(path)
    await s1.upsert("s1", agent="bot")
    await s1.set_title("s1", "First chat")

    s2 = ChatStore.sqlite(path)
    meta = await s2.get("s1")
    assert meta is not None
    assert meta.title == "First chat"
    assert meta.agent == "bot"


async def test_get_missing_returns_none() -> None:
    store = ChatStore.in_memory()
    assert (await store.get("nope")) is None


@pytest.mark.parametrize("agent", [None, "alpha"])
async def test_upsert_with_optional_agent(agent: str | None) -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1", agent=agent)
    meta = await store.get("s1")
    assert meta is not None
    assert meta.agent == agent


# ---- pinning -------------------------------------------------------------


async def test_pinned_defaults_to_false() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1")
    meta = await store.get("s1")
    assert meta is not None
    assert meta.pinned is False


async def test_set_pinned_roundtrip() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1")
    await store.set_pinned("s1", True)
    meta = await store.get("s1")
    assert meta is not None and meta.pinned is True
    await store.set_pinned("s1", False)
    meta = await store.get("s1")
    assert meta is not None and meta.pinned is False


async def test_archived_chats_leave_the_list_but_not_search() -> None:
    store = ChatStore.in_memory()
    await store.upsert("keep", title="keep me")
    await store.upsert("away", title="put away", workspace_root="/w")
    await store.set_pinned("away", True)
    await store.set_archived("away", True)

    meta = await store.get("away")
    # Archiving unpins: the Pinned group is what the user keeps at hand.
    assert meta is not None and meta.archived and not meta.pinned
    assert [m.id for m in await store.list()] == ["keep"]
    assert [m.id for m in await store.list(per_workspace=5)] == ["keep"]
    assert [m.id for m in await store.list(archived=True)] == ["away"]
    assert [m.id for m in await store.list(per_workspace=5, archived=True)] == ["away"]
    assert [m.id for m in await store.search("put")] == ["away"]


async def test_archived_chat_comes_back_on_a_pin_or_a_user_message() -> None:
    store = ChatStore.in_memory()
    for sid in ("a", "b", "c"):
        await store.upsert(sid)
        await store.set_archived(sid, True)

    await store.set_pinned("a", True)
    await store.upsert("b", unarchive=True)  # a message from the user
    await store.upsert("c")  # a run nobody is watching: stays put away

    archived = {m.id: m.archived for m in [await store.get(s) for s in "abc"] if m}
    assert archived == {"a": False, "b": False, "c": True}


async def test_list_orders_pinned_first() -> None:
    store = ChatStore.in_memory()
    await store.upsert("old")
    await store.upsert("mid")
    await store.upsert("new")  # newest by updated_at
    # Pin the oldest — it must jump to the top despite being least recent.
    await store.set_pinned("old", True)
    ids = [m.id for m in await store.list()]
    assert ids == ["old", "new", "mid"]


async def test_list_per_workspace_keeps_a_busy_directory_from_crowding() -> None:
    store = ChatStore.in_memory()
    await store.upsert("quiet", workspace_root="/quiet")
    await store.upsert("old-pin", workspace_root="/busy")
    for i in range(3):
        await store.upsert(f"unlinked-{i}")
    for i in range(5):
        await store.upsert(f"busy-{i}", workspace_root="/busy")
    await store.upsert("task", workspace_root="/busy", parent_id="busy-4")
    await store.set_pinned("old-pin", True)

    ids = [m.id for m in await store.list(per_workspace=2)]
    # Every pinned chat first, whatever its directory's page holds; then two
    # per directory, most recent first — and every chat that has none.
    assert ids == [
        "old-pin", "busy-4", "busy-3", "unlinked-2", "unlinked-1", "unlinked-0",
        "quiet",
    ]  # fmt: skip
    # A plain page would have been all /busy.
    assert [m.id for m in await store.list(limit=3)] == ["old-pin", "busy-4", "busy-3"]


async def test_search_orders_pinned_first() -> None:
    store = ChatStore.in_memory()
    await store.upsert("a", title="alpha one")
    await store.upsert("b", title="alpha two")  # more recent
    await store.set_pinned("a", True)
    ids = [m.id for m in await store.search("alpha")]
    assert ids == ["a", "b"]


async def test_pinned_persists_across_instances(tmp_path: Path) -> None:
    path = tmp_path / "pin.db"
    s1 = ChatStore.sqlite(path)
    await s1.upsert("s1")
    await s1.set_pinned("s1", True)

    s2 = ChatStore.sqlite(path)
    meta = await s2.get("s1")
    assert meta is not None and meta.pinned is True


async def test_migration_backfills_pinned_on_legacy_db(tmp_path: Path) -> None:
    """A DB created before ``pinned`` existed must gain the column on open."""
    import sqlite3

    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE chat_sessions (
            id TEXT PRIMARY KEY,
            title TEXT,
            agent TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            active_run_id TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO chat_sessions (id, title, agent, created_at, updated_at) "
        "VALUES ('legacy', 'Old chat', 'bot', 1.0, 2.0)"
    )
    conn.commit()
    conn.close()

    # Opening the store runs the idempotent migration (ALTER + index).
    store = ChatStore.sqlite(path)
    meta = await store.get("legacy")
    assert meta is not None
    assert meta.pinned is False  # back-filled default
    assert meta.title == "Old chat"  # existing data intact

    # The new column is writable, and a second open is a no-op (no error).
    await store.set_pinned("legacy", True)
    again = ChatStore.sqlite(path)
    meta = await again.get("legacy")
    assert meta is not None and meta.pinned is True


def _shape(path: Path) -> tuple[dict[str, set[tuple]], set[str]]:
    """Each chat table's columns (name, type, notnull, default, pk) + indexes."""
    conn = sqlite3.connect(path)
    tables = {
        t: {tuple(r[1:]) for r in conn.execute(f"PRAGMA table_info({t})")}
        for t in ("chat_sessions", "chat_schedules", "chat_runs")
    }
    indexes = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' "
            "AND name NOT LIKE 'sqlite_autoindex%'"
        )
    }
    conn.close()
    return tables, indexes


# Each chat table's columns as it first shipped. Frozen history, deliberately
# independent of ``_ADDED_COLUMNS``: a column added to the schema since must
# reach older databases through that list, and this is what proves it.
_SHIPPED_COLUMNS = {
    "chat_sessions": {
        "id",
        "title",
        "agent",
        "created_at",
        "updated_at",
        "active_run_id",
    },
    "chat_schedules": {
        "id",
        "agent",
        "input",
        "session_id",
        "trigger_kind",
        "trigger_expr",
        "next_fire",
        "active",
        "last_session_id",
        "created_at",
        "updated_at",
    },
    "chat_runs": {
        "id",
        "session_id",
        "agent",
        "source",
        "status",
        "error",
        "started_at",
        "finished_at",
        "usage_json",
    },
}


def test_migrated_database_matches_a_fresh_one(tmp_path: Path) -> None:
    """A database from when each table shipped migrates to exactly a fresh
    one's columns and indexes — failing on a column added to the schema but
    not to ``_ADDED_COLUMNS``, or declared differently in each."""
    fresh = tmp_path / "fresh.db"
    ChatStore(InMemorySession(), meta_path=fresh)
    fresh_shape = _shape(fresh)

    old = tmp_path / "old.db"
    conn = sqlite3.connect(old)
    for table, columns in fresh_shape[0].items():
        defs = [
            f"{name} {type_}"
            + (" NOT NULL" if notnull else "")
            + (f" DEFAULT {default}" if default is not None else "")
            + (" PRIMARY KEY" if pk else "")
            for name, type_, notnull, default, pk in sorted(columns)
            if name in _SHIPPED_COLUMNS[table]
        ]
        conn.execute(f"CREATE TABLE {table} ({', '.join(defs)})")
    conn.commit()
    conn.close()

    ChatStore(InMemorySession(), meta_path=old)
    assert _shape(old) == fresh_shape
    ChatStore(InMemorySession(), meta_path=old)  # a second open is a no-op
    assert _shape(old) == fresh_shape

    # Both now record the same version, so later steps start from one place.
    for path in (fresh, old):
        conn = sqlite3.connect(path)
        versions = dict(conn.execute("SELECT store, version FROM lovia_schema"))
        conn.close()
        assert versions == {"chat": len(_MIGRATIONS)}


async def test_chat_store_wal_covers_all_three_stores(tmp_path: Path) -> None:
    # ChatStore.sqlite(wal=True) points session, checkpointer, and metadata at
    # one WAL-mode file; everything still round-trips.
    from lovia.checkpointer import RunHead
    from lovia.messages import Usage

    store = ChatStore.sqlite(tmp_path / "x.db", wal=True)
    await store.upsert("s1", agent="bot")
    await store.session.append("s1", [AssistantTextEntry(content="hi")])
    assert store.checkpointer is not None
    await store.checkpointer.append(
        "run-1", [], RunHead(agent_name="bot", usage=Usage(), turns=1)
    )

    assert (await store.get("s1")) is not None
    assert len(await store.session.load("s1")) == 1
    assert (await store.checkpointer.load("run-1")) is not None
    with store._meta._conn() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


async def test_delete_all_clears_beyond_one_list_page() -> None:
    # delete_all must sweep EVERY session — not just the first list() page —
    # or transcripts/checkpoints past the page limit are orphaned while their
    # metadata rows vanish.
    store = ChatStore.in_memory()
    n = 230  # > the 200-row default list page
    for i in range(n):
        sid = f"s{i:03d}"
        await store.upsert(sid)
        await store.session.append(sid, [AssistantTextEntry(content=f"m{i}")])
    await store.delete_all()
    assert await store.list(limit=1000) == []
    for sid in ("s000", "s150", f"s{n - 1:03d}"):
        assert await store.session.load(sid) == []


async def test_search_treats_like_wildcards_literally() -> None:
    store = ChatStore.in_memory()
    await store.upsert("a", title="Progress: 100% done")
    await store.upsert("b", title="under_score name")
    await store.upsert("c", title="plain title")

    assert [m.id for m in await store.search("100%")] == ["a"]
    assert [m.id for m in await store.search("under_score")] == ["b"]
    assert await store.search("100_") == []  # _ is literal, not any-char
    # A lone backslash in the query must not break the ESCAPE clause.
    assert await store.search("\\") == []


async def _said(store: ChatStore, sid: str, text: str, **meta) -> None:
    await store.upsert(sid, **meta)
    await store.session.append(sid, [AssistantTextEntry(content=text)], run_id="r0")


@pytest.mark.parametrize("make", [ChatStore.in_memory, None])
async def test_search_finds_titles_first_then_what_was_said(make, tmp_path) -> None:
    store = make() if make else ChatStore.sqlite(tmp_path / "chat.db")
    await _said(store, "titled", "nothing here", title="Port numbers")
    await _said(store, "both", "the port again", title="port, and said")
    await _said(store, "said", "Postgres listens on port 5432", title="Databases")
    await _said(store, "task", "a task's port", title="t", parent_id="said")
    await _said(store, "old", "an archived port", title="Old")
    await store.set_archived("old", True)
    await _said(store, "elsewhere", "a port", title="Other", workspace_root="/other")

    found = await store.search("port")
    # Title matches come first, as before, with no snippet; a chat whose title
    # matched is not listed again for what was said; tasks are left out.
    assert [(m.id, m.snippet) for m in found[:2]] == [("both", None), ("titled", None)]
    assert [m.entry for m in found[:2]] == [None, None]
    said = {m.id: m.snippet for m in found[2:]}
    assert set(said) == {"said", "old", "elsewhere"}
    assert said["said"] == "…listens on port 5432"
    # Each carries the entry it was said in: its run and its place there.
    assert {m.id: m.entry for m in found[2:]}["said"] == ("r0", 0)

    # The filters hold for both kinds of match.
    assert [m.id for m in await store.search("port", archived=True)] == ["old"]
    assert [m.id for m in await store.search("port", workspace="/other")] == [
        "elsewhere"
    ]
    # limit and offset page through the two as one list.
    ids = [m.id for m in found]
    assert [m.id for m in await store.search("port", limit=2)] == ids[:2]
    assert [m.id for m in await store.search("port", limit=2, offset=1)] == ids[1:3]
    assert [m.id for m in await store.search("port", offset=3)] == ids[3:]


async def test_search_by_titles_only_where_the_session_cannot_search_text() -> None:
    class Plain(InMemorySession):
        search_text = None  # type: ignore[assignment]  # a store without it

    store = ChatStore(Plain(), meta_path=":memory:")
    await _said(store, "a", "the port", title="Databases")
    await _said(store, "b", "x", title="port list")
    assert [m.id for m in await store.search("port")] == ["b"]


# --------------------------------------------------------------------------- #
# run records
# --------------------------------------------------------------------------- #


def _run_row(**kw) -> RunRow:
    fields: dict = {
        "id": "r1",
        "session_id": "s1",
        "agent": "bot",
        "source": "user",
        "status": "running",
        "error": None,
        "started_at": 100.0,
        "finished_at": None,
        "usage": None,
    }
    fields.update(kw)
    return RunRow(**fields)


async def test_run_record_start_finish_roundtrip() -> None:
    store = ChatStore.in_memory()
    await store.start_run(_run_row())
    await store.finish_run(
        "r1", status="completed", usage={"input_tokens": 3, "output_tokens": 5}
    )

    rec = await store.latest_run_for("user")
    assert rec is not None
    assert rec.status == "completed" and rec.error is None
    assert rec.finished_at is not None
    assert rec.usage == {"input_tokens": 3, "output_tokens": 5}


async def test_run_record_resume_keeps_identity() -> None:
    # Resuming an interrupted run re-inserts the same id: the row flips back to
    # "running" but keeps its original started_at and source.
    store = ChatStore.in_memory()
    await store.start_run(_run_row(source="schedule:s", started_at=100.0))
    await store.finish_run("r1", status="interrupted", error="cancelled")
    await store.start_run(_run_row(source="user", started_at=200.0))

    rec = await store.latest_run_for("schedule:s")
    assert rec is not None
    assert rec.status == "running" and rec.error is None and rec.finished_at is None
    assert rec.started_at == 100.0 and rec.source == "schedule:s"


async def test_list_runs_filters_and_orders() -> None:
    store = ChatStore.in_memory()
    await store.start_run(_run_row(id="a", session_id="s1", started_at=10.0))
    await store.start_run(
        _run_row(id="b", session_id="s2", source="schedule:x", started_at=20.0)
    )
    await store.start_run(_run_row(id="c", session_id="s1", started_at=30.0))
    await store.finish_run("a", status="completed")

    assert [r.id for r in await store.list_runs()] == ["c", "b", "a"]
    assert [r.id for r in await store.list_runs(session_id="s1")] == ["c", "a"]
    assert [r.id for r in await store.list_runs(source="schedule:x")] == ["b"]
    # ``since`` keeps only runs finished after the cutoff (unfinished excluded).
    assert [r.id for r in await store.list_runs(since=0.0)] == ["a"]
    assert await store.list_runs(since=time.time() + 60) == []
    assert [r.id for r in await store.list_runs(limit=1, offset=1)] == ["b"]


async def test_sweep_stale_runs_marks_running_interrupted() -> None:
    store = ChatStore.in_memory()
    await store.start_run(_run_row(id="a"))
    await store.start_run(_run_row(id="b", started_at=50.0))
    await store.finish_run("b", status="completed")

    await store.sweep_stale_runs()

    a = await store.latest_run_for("user")  # newest first → "a" (started later)
    assert a is not None and a.id == "a"
    assert a.status == "interrupted" and a.finished_at is not None
    runs = {r.id: r.status for r in await store.list_runs()}
    assert runs == {"a": "interrupted", "b": "completed"}  # terminal untouched


async def test_a_tasks_own_limits_are_kept_on_its_row() -> None:
    from dataclasses import dataclass

    from lovia import RunBudget

    @dataclass
    class Tagged(RunBudget):
        tag: str = "x"

    store = ChatStore.in_memory()
    await store.upsert("chat")
    await store.upsert("task", max_turns=3, budget=Tagged(max_tool_calls=2))
    assert await store.run_limits("chat") == (None, None)
    turns, budget = await store.run_limits("task")
    # A subclass comes back as the base budget with the base's limits.
    assert turns == 3 and type(budget) is RunBudget
    assert budget == RunBudget(max_tool_calls=2)
    # Set on insert only.
    await store.upsert("task", max_turns=9)
    assert (await store.run_limits("task")).max_turns == 3


async def test_run_record_keeps_the_latest_legs_model() -> None:
    store = ChatStore.in_memory()
    await store.start_run(_run_row(model="alpha"))
    await store.finish_run("r1", status="interrupted", error="boom")
    assert (await store.list_runs())[0].model == "alpha"  # a finish keeps it

    await store.start_run(_run_row(model="beta"))  # resumed on another model
    assert (await store.list_runs())[0].model == "beta"


async def test_a_database_from_before_run_models_reads_null(tmp_path: Path) -> None:
    from lovia.stores._sqlite import SQLiteStore
    from lovia.web.store import _META_SCHEMA, _run_model

    path = tmp_path / "old.db"
    # A database as the chat store left it one step before the column.
    step = _MIGRATIONS.index(_run_model)
    old = SQLiteStore(
        str(path), _META_SCHEMA, name="chat", migrations=_MIGRATIONS[:step]
    )
    with old._tx() as conn:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(chat_runs)")}
        conn.execute(
            "INSERT INTO chat_runs (id, session_id, source, status, started_at) "
            "VALUES ('old', 's1', 'user', 'completed', 1.0)"
        )
    assert "model" not in columns

    store = ChatStore.sqlite(path)
    assert [(r.id, r.model) for r in await store.list_runs()] == [("old", None)]
    await store.start_run(_run_row(id="new", model="alpha"))
    assert (await store.list_runs(run_id="new"))[0].model == "alpha"


_USAGE = {"input_tokens": 3, "output_tokens": 5, "total_tokens": 8}


async def test_delete_session_keeps_only_the_usage_of_its_runs() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1")
    await store.upsert("t1", parent_id="s1")
    # Spent nothing: nothing to keep.
    await store.start_run(_run_row(id="unspent"))
    await store.start_run(_run_row(id="done", model="alpha", source="schedule:x"))
    await store.finish_run("done", status="completed", usage=_USAGE)
    await store.start_run(_run_row(id="failed", started_at=101.0))
    await store.finish_run(
        "failed", status="failed", error="secret", error_code="internal", usage=_USAGE
    )
    await store.start_run(_run_row(id="waits", session_id="t1", started_at=102.0))
    await store.finish_run(
        "waits", status="waiting", usage=_USAGE, waiting_for={"request": {"a": "b"}}
    )
    # Resumed: still running, with the earlier legs' usage on its record.
    await store.start_run(_run_row(id="live", started_at=103.0))
    await store.finish_run("live", status="interrupted", error="x", usage=_USAGE)
    await store.start_run(_run_row(id="live"))
    await store.start_run(_run_row(id="other", session_id="s2"))

    before = time.time()
    await store.delete("s1")

    rows = {r.id: r for r in await store.list_runs()}
    assert set(rows) == {"done", "failed", "waits", "live", "other"}
    assert rows["other"].session_id == "s2"
    kept = [rows[i] for i in ("done", "failed", "waits", "live")]
    assert all(r.session_id is None and r.error is None for r in kept)
    assert all(r.waiting_for is None and r.usage == _USAGE for r in kept)
    assert [r.status for r in kept] == ["completed", "failed", "cancelled", "cancelled"]
    assert all(r.finished_at is not None for r in kept)
    assert rows["live"].finished_at >= before  # never finished: ended by the delete
    done = rows["done"]
    assert (done.model, done.agent, done.source) == ("alpha", "bot", "schedule:x")
    assert rows["failed"].error_code == "internal"

    # Nothing reads them as a chat's, or as waiting.
    assert await store.list_runs(session_id="s1") == []
    assert await store.waiting_run("t1") is None
    assert await store.waiting_runs() == []
    assert await store.latest_runs(["s1", "t1"]) == {}
    # A schedule's last outcome still reads: the status, without the error.
    last = await store.latest_run_for("schedule:x")
    assert last is not None and (last.status, last.error) == ("completed", None)

    await store.delete_all()
    assert await store.list_runs() == []


async def test_a_deleted_chats_record_takes_no_later_write() -> None:
    """A delete does not wait forever for a run to wind down: what that run
    writes afterwards must not put the chat's text back on its record."""
    store = ChatStore.in_memory()
    await store.upsert("s1")
    for run in ("late", "claimed"):
        await store.start_run(_run_row(id=run))
        await store.finish_run(run, status="interrupted", usage=_USAGE)
        await store.start_run(_run_row(id=run))
    await store.delete("s1")
    scrubbed = await store.list_runs()

    await store.finish_run("late", status="failed", error="secret", usage={"x": 1})
    await store.unclaim_waiting("claimed", {"request": {"secret": 1}})
    assert await store.queue_for_run("late", {"secret": 1}) is False
    assert await store.claim_waiting("late") is None
    await store.start_run(_run_row(id="late", error="secret"))
    await store.sweep_stale_runs()
    assert await store.list_runs() == scrubbed

    # A run that spent nothing left no record, and its late write makes none.
    await store.upsert("s2")
    await store.start_run(_run_row(id="gone", session_id="s2"))
    await store.delete("s2")
    await store.finish_run("gone", status="failed", error="secret", usage=_USAGE)
    assert await store.list_runs(run_id="gone") == []


def _schedule(id: str, session_id: str | None = None) -> ScheduleRow:
    now = time.time()
    return ScheduleRow(
        id=id,
        agent=None,
        input="go",
        session_id=session_id,
        trigger_kind="every",
        trigger_expr="60",
        next_fire=now,
        active=True,
        last_session_id=None,
        created_at=now,
        updated_at=now,
    )


async def test_delete_schedule_keeps_the_runs_it_started() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1")
    await store.add_schedule(_schedule("x"))
    # A fire that started no run (the scheduler's ``_record``): the schedule's.
    await store.start_run(
        _run_row(id="skip", session_id=None, source="schedule:x", status="skipped")
    )
    # A run in a chat that is still there: the chat's history.
    await store.start_run(_run_row(id="ran", source="schedule:x"))
    # A run whose chat was deleted since: usage only, and it stays that.
    await store.upsert("s2")
    await store.start_run(_run_row(id="spent", session_id="s2", source="schedule:x"))
    await store.finish_run("spent", status="completed", usage=_USAGE)
    await store.delete("s2")
    await store.start_run(_run_row(id="b", source="user"))

    assert await store.delete_schedule("x") is True
    assert {r.id for r in await store.list_runs()} == {"ran", "spent", "b"}
    assert [r.id for r in await store.list_runs(session_id="s1")] == ["ran", "b"]


async def test_delete_session_takes_its_schedules_skipped_fires() -> None:
    store = ChatStore.in_memory()
    await store.upsert("s1")
    await store.add_schedule(_schedule("x", session_id="s1"))
    await store.start_run(
        _run_row(id="skip", session_id=None, source="schedule:x", status="skipped")
    )
    await store.start_run(_run_row(id="ran", source="schedule:x"))
    await store.finish_run("ran", status="completed", usage=_USAGE)
    # The schedule ran in another chat before it was bound here.
    await store.start_run(_run_row(id="else", session_id="s2", source="schedule:x"))

    await store.delete("s1")
    assert await store.get_schedule("x") is None
    rows = {r.id: r.session_id for r in await store.list_runs()}
    assert rows == {"ran": None, "else": "s2"}


async def test_pre_chat_prefix_schedules_table_is_left_alone(
    tmp_path: Path,
) -> None:
    # DBs from before the chat_ prefix (lovia <= 0.8.26) name the table
    # ``schedules``. The fold into ``chat_schedules`` was retired in 0.8.34:
    # opening such a DB must still work — the legacy table is simply ignored
    # (its rows are not migrated) and the current schema appears alongside it.
    import sqlite3

    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE schedules (id TEXT PRIMARY KEY, agent TEXT, "
        "input TEXT NOT NULL, session_id TEXT, trigger_kind TEXT NOT NULL, "
        "trigger_expr TEXT NOT NULL, next_fire REAL NOT NULL, "
        "active INTEGER NOT NULL DEFAULT 1, last_session_id TEXT, "
        "last_status TEXT, last_error TEXT, "
        "created_at REAL NOT NULL, updated_at REAL NOT NULL)"
    )
    conn.execute(
        "INSERT INTO schedules VALUES ('x', 'bot', 'go', NULL, 'every', "
        "'3600', 1.0, 1, NULL, 'ok', NULL, 1.0, 1.0)"
    )
    conn.commit()
    conn.close()

    for _ in range(2):  # idempotent: reopening must not fail
        store = ChatStore.sqlite(path)
        assert await store.get_schedule("x") is None  # not folded
        assert await store.list_schedules() == []

    conn = sqlite3.connect(path)
    names = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    conn.close()
    assert "chat_schedules" in names and "schedules" in names
