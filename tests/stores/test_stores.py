from __future__ import annotations

import json
import logging
import sqlite3
import tempfile
from pathlib import Path
from typing import Callable

import pytest

from lovia.parts import ImagePart, TextPart
from lovia.transcript import (
    AssistantTextEntry,
    InputEntry,
    ReasoningEntry,
    ToolCallEntry,
    ToolResultEntry,
)
from lovia.stores import InMemorySession, SQLiteSession
from lovia.stores.checkpointer import SQLiteCheckpointer


async def test_in_memory_session() -> None:
    s = InMemorySession()
    await s.append("u1", [InputEntry(role="user", content="hi")])
    entries = await s.load("u1")
    assert len(entries) == 1
    assert isinstance(entries[0], InputEntry)
    assert entries[0].content == "hi"
    await s.clear("u1")
    assert await s.load("u1") == []


async def test_sqlite_session_round_trip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "s.db"
        s = SQLiteSession(path)
        await s.append(
            "u1",
            [
                InputEntry(role="user", content="hi"),
                AssistantTextEntry(content="hello"),
            ],
        )
        entries = await s.load("u1")
        assert [type(it).__name__ for it in entries] == [
            "InputEntry",
            "AssistantTextEntry",
        ]
        assert entries[0].content == "hi"  # type: ignore[union-attr]
        assert entries[1].content == "hello"  # type: ignore[union-attr]


# ------------------------------------------------------- InMemorySession ---


async def test_in_memory_append_accumulates_segments() -> None:
    s = InMemorySession()
    await s.append("u1", [InputEntry(role="user", content="one")])
    await s.append("u1", [AssistantTextEntry(content="two")])
    entries = await s.load("u1")
    # Append-only: each run is a segment; load concatenates them in order.
    assert [e.content for e in entries] == ["one", "two"]  # type: ignore[union-attr]


async def test_in_memory_sessions_are_isolated() -> None:
    s = InMemorySession()
    await s.append("a", [InputEntry(role="user", content="for-a")])
    await s.append("b", [InputEntry(role="user", content="for-b")])
    assert (await s.load("a"))[0].content == "for-a"  # type: ignore[union-attr]
    assert (await s.load("b"))[0].content == "for-b"  # type: ignore[union-attr]
    await s.clear("a")
    assert await s.load("a") == []
    assert len(await s.load("b")) == 1  # clearing one leaves the other


async def test_in_memory_load_returns_a_copy() -> None:
    s = InMemorySession()
    await s.append("u1", [InputEntry(role="user", content="hi")])
    got = await s.load("u1")
    got.append(InputEntry(role="user", content="injected"))
    # Mutating the returned list must not leak back into the store.
    assert len(await s.load("u1")) == 1


async def test_in_memory_append_copies_input_list() -> None:
    s = InMemorySession()
    src = [InputEntry(role="user", content="hi")]
    await s.append("u1", src)
    src.append(InputEntry(role="user", content="late"))
    # Mutating the caller's list after append must not affect the store.
    assert len(await s.load("u1")) == 1


# --------------------------------------------------------- SQLiteSession ---


async def test_sqlite_append_segments_and_clear() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        s = SQLiteSession(Path(tmp) / "s.db")
        await s.append("u1", [InputEntry(role="user", content="old")])
        await s.append("u1", [InputEntry(role="user", content="new")])
        entries = await s.load("u1")
        assert [e.content for e in entries] == ["old", "new"]  # type: ignore[union-attr]
        await s.clear("u1")
        assert await s.load("u1") == []


async def test_sqlite_append_persists_run_id_and_meta() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        s = SQLiteSession(Path(tmp) / "s.db")
        rid = await s.append(
            "u1", [InputEntry(role="user", content="x")], run_id="r1", meta={"k": "v"}
        )
        assert rid == "r1"
        # run_id is a first-class column; meta is opaque, persisted verbatim.
        conn = s._connect()
        try:
            row = conn.execute(
                "SELECT run_id, meta_json FROM session_runs WHERE session_id = ?",
                ("u1",),
            ).fetchone()
        finally:
            s._release(conn)
        assert row[0] == "r1"
        assert json.loads(row[1]) == {"k": "v"}


async def test_sqlite_append_is_idempotent_per_run_id() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        s = SQLiteSession(Path(tmp) / "s.db")
        await s.append("u1", [InputEntry(role="user", content="a")], run_id="r1")
        # Re-appending the same run_id is a no-op (first write wins).
        again = await s.append(
            "u1", [InputEntry(role="user", content="DUP")], run_id="r1"
        )
        assert again == "r1"
        assert [e.content for e in await s.load("u1")] == ["a"]  # type: ignore[union-attr]


async def test_append_generates_run_id_when_absent() -> None:
    s = InMemorySession()
    r1 = await s.append("u1", [InputEntry(role="user", content="one")])
    r2 = await s.append("u1", [InputEntry(role="user", content="two")])
    # Each omitted run_id gets a distinct generated id; both segments persist.
    assert r1 and r2 and r1 != r2
    assert [e.content for e in await s.load("u1")] == ["one", "two"]  # type: ignore[union-attr]


async def test_sqlite_sessions_are_isolated_and_ordered() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        s = SQLiteSession(Path(tmp) / "s.db")
        await s.append("a", [InputEntry(role="user", content="a1")])
        await s.append("b", [InputEntry(role="user", content="b1")])
        await s.append("a", [AssistantTextEntry(content="a2")])
        # Order preserved across separate appends; sessions don't bleed.
        assert [e.content for e in await s.load("a")] == ["a1", "a2"]  # type: ignore[union-attr]
        assert [e.content for e in await s.load("b")] == ["b1"]  # type: ignore[union-attr]


async def test_sqlite_memory_path_shares_one_connection() -> None:
    # ":memory:" must hold a single connection open, otherwise each call
    # would see a brand-new empty database.
    s = SQLiteSession(":memory:")
    await s.append("u1", [InputEntry(role="user", content="persisted")])
    entries = await s.load("u1")
    assert [e.content for e in entries] == ["persisted"]  # type: ignore[union-attr]


# ----------------------------------------------------- segments() primitive ---


@pytest.mark.parametrize(
    "make", [lambda: InMemorySession(), lambda: SQLiteSession(":memory:")]
)
async def test_segments_round_trip_run_id_and_meta(make) -> None:
    s = make()
    await s.append(
        "u1", [InputEntry(role="user", content="one")], run_id="r1", meta={"m": 1}
    )
    await s.append("u1", [InputEntry(role="user", content="two")], run_id="r2")

    segs = await s.segments("u1")
    assert [seg.run_id for seg in segs] == ["r1", "r2"]
    assert [seg.meta for seg in segs] == [{"m": 1}, None]
    assert [e.content for seg in segs for e in seg.entries] == ["one", "two"]  # type: ignore[union-attr]

    # load() (inherited default) flattens segments identically.
    assert [e.content for e in await s.load("u1")] == ["one", "two"]  # type: ignore[union-attr]


async def test_in_memory_segments_returns_a_copy() -> None:
    s = InMemorySession()
    await s.append("u1", [InputEntry(role="user", content="x")])
    segs = await s.segments("u1")
    segs[0].entries.append(InputEntry(role="user", content="leak"))
    # Mutating the returned segment must not corrupt stored state.
    assert len(await s.load("u1")) == 1


async def test_in_memory_meta_isolated_on_write_and_read() -> None:
    s = InMemorySession()
    meta = {"carry": {"cleared": ["a"]}}
    await s.append("u1", [InputEntry(role="user", content="x")], run_id="r1", meta=meta)
    # (1) Mutating the caller's dict after append must not change stored state.
    meta["carry"]["cleared"].append("LEAK")
    assert (await s.segments("u1"))[0].meta == {"carry": {"cleared": ["a"]}}
    # (2) Mutating the meta returned by segments() must not corrupt the store.
    segs = await s.segments("u1")
    segs[0].meta["carry"]["cleared"].append("LEAK2")
    assert (await s.segments("u1"))[0].meta == {"carry": {"cleared": ["a"]}}


# -------------------------------------------------------- trim_tool_results ---


def _run_with_result(i: int, chars: int = 5_000) -> list:
    return [
        InputEntry(role="user", content=f"q{i}"),
        ToolCallEntry(call_id=f"c{i}", name="f", arguments="{}"),
        ToolResultEntry(call_id=f"c{i}", output="r" * chars, raw={"big": True}),
        AssistantTextEntry(content=f"a{i}"),
    ]


@pytest.fixture(params=["memory", "sqlite"])
def trim_session(request, tmp_path):
    if request.param == "memory":
        return InMemorySession()
    return SQLiteSession(tmp_path / "trim.db")


async def test_trim_truncates_old_runs_and_keeps_recent(trim_session) -> None:
    s = trim_session
    for i in range(3):
        await s.append("u1", _run_with_result(i), run_id=f"r{i}")

    trimmed = await s.trim_tool_results("u1", keep_chars=400, keep_runs=1)
    assert trimmed == 2

    segs = await s.segments("u1")
    old_results = [segs[0].entries[2], segs[1].entries[2]]
    for result in old_results:
        assert result.output.startswith("r" * 400)
        assert 'recall_tool_result("c' in result.output
        assert result.raw is None
    # Structure preserved: same entry count, order, and call ids.
    assert all(len(seg.entries) == 4 for seg in segs)
    # The most recent run stays verbatim.
    assert segs[2].entries[2].output == "r" * 5_000


async def test_trim_is_idempotent(trim_session) -> None:
    s = trim_session
    for i in range(2):
        await s.append("u1", _run_with_result(i), run_id=f"r{i}")
    assert await s.trim_tool_results("u1", keep_runs=0) == 2
    after_first = [e.output for seg in await s.segments("u1") for e in seg.entries[2:3]]
    assert await s.trim_tool_results("u1", keep_runs=0) == 0  # nothing left to trim
    after_second = [
        e.output for seg in await s.segments("u1") for e in seg.entries[2:3]
    ]
    assert after_first == after_second


async def test_trim_skips_results_not_worth_trimming(trim_session) -> None:
    s = trim_session
    await s.append("u1", _run_with_result(0, chars=450), run_id="r0")
    await s.append("u1", [InputEntry(role="user", content="next")], run_id="r1")
    # 450 chars minus a ~140-char marker saves nothing; leave it verbatim.
    assert await s.trim_tool_results("u1", keep_chars=400, keep_runs=1) == 0
    assert (await s.segments("u1"))[0].entries[2].output == "r" * 450


async def test_trim_validates_arguments(trim_session) -> None:
    with pytest.raises(ValueError, match="keep_chars"):
        await trim_session.trim_tool_results("u1", keep_chars=-1)
    with pytest.raises(ValueError, match="keep_runs"):
        await trim_session.trim_tool_results("u1", keep_runs=-1)


async def test_search_text_finds_what_was_said_and_nothing_else(trim_session) -> None:
    s = trim_session
    await s.append(
        "said",
        [
            InputEntry(role="system", content="Hidden prompt about zebras"),
            InputEntry(
                role="user",
                content=[
                    TextPart("Where is the Zebra crossing?"),
                    ImagePart(data="ZEBRAzebra", mime_type="image/png"),
                ],
            ),
            ReasoningEntry(content="thinking about zebras"),
            ToolCallEntry(
                call_id="c1", name="zebra_lookup", arguments='{"q": "zebra"}'
            ),
            ToolResultEntry(call_id="c1", output="zebra results"),
            AssistantTextEntry(content="Near the station."),
        ],
        run_id="r0",
    )
    await s.append(
        "tools",
        [
            InputEntry(role="user", content="look it up"),
            ToolCallEntry(call_id="c1", name="zebra_lookup", arguments="{}"),
            ToolResultEntry(call_id="c1", output="zebra results"),
            AssistantTextEntry(content="done"),
        ],
        run_id="r0",
    )

    (hit,) = await s.search_text("zebra")
    assert hit.session_id == "said"
    assert hit.snippet == "Where is the Zebra crossing?"
    # Where it was said: the run, and the entry's place in that run's own.
    assert (hit.run_id, hit.index) == ("r0", 1)
    # What the system, reasoning, tools and image data say never matches.
    assert await s.search_text("hidden prompt") == []
    assert await s.search_text("thinking") == []
    assert await s.search_text("results") == []
    assert await s.search_text("ZEBRAzebra") == []
    assert [m.session_id for m in await s.search_text("STATION")] == ["said"]


async def test_search_text_snippet_cuts_around_the_match(trim_session) -> None:
    s = trim_session
    text = "x" * 50 + " the\n\nneedle " + "y" * 200
    await s.append("a", [AssistantTextEntry(content=text)], run_id="r0")
    (hit,) = await s.search_text("needle")
    assert hit.snippet.startswith("…")
    assert hit.snippet.endswith("…")
    # Whitespace runs fold to one space; the match is near the front.
    assert "the needle" in hit.snippet
    assert hit.snippet.index("needle") < 20


async def test_search_text_snippet_drops_markdown_around_the_match(
    trim_session,
) -> None:
    s = trim_session
    table = "| tool | what |\n|---|---|\n| `shell` | **port** and `a|b` |"
    await s.append("a", [AssistantTextEntry(content=table)], run_id="r0")
    (hit,) = await s.search_text("port")
    assert hit.snippet == "…port and a b"
    (hit,) = await s.search_text("`a|b`")
    assert "`a|b`" in hit.snippet


async def test_search_text_latest_first_within_limit_and_ids(trim_session) -> None:
    s = trim_session
    for sid in ("a", "b", "c"):
        await s.append(
            sid, [InputEntry(role="user", content=f"note {sid}")], run_id="r0"
        )
    # A later run of "a" mentions it again: "a" is now the latest match.
    await s.append("a", [AssistantTextEntry(content="another note")], run_id="r1")

    matches = await s.search_text("note")
    if isinstance(s, SQLiteSession):
        assert [m.session_id for m in matches] == ["a", "c", "b"]
        assert matches[0].snippet == "another note"
    # The latest entry that says it, in the latest run that does.
    (a,) = [m for m in matches if m.session_id == "a"]
    assert (a.run_id, a.index) == ("r1", 0)
    assert {m.session_id for m in matches} == {"a", "b", "c"}
    assert len(await s.search_text("note", limit=2)) == 2
    assert [m.session_id for m in await s.search_text("note", session_ids={"b"})] == [
        "b"
    ]
    assert await s.search_text("note", session_ids=()) == []
    assert await s.search_text("note", limit=0) == []
    assert await s.search_text("  ") == []
    with pytest.raises(ValueError, match="limit"):
        await s.search_text("note", limit=-1)


async def test_search_text_names_the_latest_entry_in_its_run(trim_session) -> None:
    s = trim_session
    await s.append(
        "a",
        [
            InputEntry(role="user", content="the first kiwi"),
            AssistantTextEntry(content="noted"),
            InputEntry(role="user", content="a second kiwi"),
            AssistantTextEntry(content="ok"),
        ],
        run_id="r0",
    )
    await s.append("a", [InputEntry(role="user", content="nothing")], run_id="r1")
    (hit,) = await s.search_text("kiwi")
    assert (hit.run_id, hit.index, hit.snippet) == ("r0", 2, "a second kiwi")


@pytest.mark.parametrize(
    "said", ['say "hi"', "back\\slash", "100% sure", "snake_case", "two\nlines"]
)
async def test_search_text_takes_the_query_literally(trim_session, said: str) -> None:
    s = trim_session
    await s.append("a", [InputEntry(role="user", content=f"I {said} now")], run_id="r0")
    await s.append(
        "b", [InputEntry(role="user", content="nothing like it")], run_id="r0"
    )
    assert [m.session_id for m in await s.search_text(said)] == ["a"]


async def test_search_text_ignores_case_beyond_ascii_and_spans_text_parts(
    trim_session,
) -> None:
    s = trim_session
    await s.append("a", [AssistantTextEntry(content="À l'École du soir")], run_id="r0")
    parts = [TextPart("first line"), TextPart("second line")]
    await s.append("b", [InputEntry(role="user", content=parts)], run_id="r0")
    assert [m.session_id for m in await s.search_text("école")] == ["a"]
    assert [m.session_id for m in await s.search_text("line\nsecond")] == ["b"]


async def test_sqlite_trim_rolls_back_partial_writes_on_error() -> None:
    # The ":memory:" connection is shared and outlives the call: without a
    # rollback, an update left uncommitted by a mid-trim failure would be
    # silently committed by the NEXT operation's commit().
    s = SQLiteSession(":memory:")
    for i in range(3):
        await s.append("u1", _run_with_result(i), run_id=f"r{i}")
    conn = s._connect()
    conn.execute(
        "UPDATE session_runs SET entries_json = 'not json' WHERE run_id = 'r1'"
    )
    conn.commit()

    # r0 is updated first, then r1's corrupt JSON raises mid-transaction.
    with pytest.raises(ValueError):
        await s.trim_tool_results("u1", keep_runs=0)

    # A follow-up write commits on the shared connection; r0's trim must not
    # ride along with it. (Read r0's row directly — r1 stays corrupt.)
    await s.append("u1", [InputEntry(role="user", content="later")], run_id="r3")
    row = conn.execute(
        "SELECT entries_json FROM session_runs WHERE run_id = 'r0'"
    ).fetchone()
    assert "r" * 5_000 in row[0]


async def test_in_memory_checkpointer_freezes_head_state() -> None:
    # The RunHead handed to append() aliases the run's *live* context_state
    # dict. The store must freeze it at append time (as SQLite does by
    # serializing immediately), and hand out copies on load so a caller
    # mutating the snapshot cannot corrupt the store.
    from lovia.checkpointer import RunHead
    from lovia.messages import Usage
    from lovia.stores import InMemoryCheckpointer

    cp = InMemoryCheckpointer()
    live_state = {"summary": "v1", "offloaded": [1]}
    head = RunHead(agent_name="a", usage=Usage(), turns=1, context_state=live_state)
    await cp.append("r1", [InputEntry(role="user", content="hi")], head)

    live_state["summary"] = "v2"  # the run keeps mutating its scratch...
    live_state["offloaded"].append(2)  # ...including nested structures in place
    snap = await cp.load("r1")
    assert snap is not None
    assert snap.context_state == {"summary": "v1", "offloaded": [1]}  # frozen

    snap.context_state["summary"] = "vandalized"  # a careless reader
    snap.context_state["offloaded"].append(3)
    snap2 = await cp.load("r1")
    assert snap2 is not None
    assert snap2.context_state == {"summary": "v1", "offloaded": [1]}  # unharmed


# ------------------------------------------------- SQLiteCheckpointer store ---


def _head(turns: int = 1, status: str = "running"):
    from lovia.checkpointer import RunHead
    from lovia.messages import Usage

    return RunHead(agent_name="a", usage=Usage(), turns=turns, status=status)  # type: ignore[arg-type]


async def test_sqlite_checkpointer_append_rolls_back_partial_writes() -> None:
    # The ":memory:" connection is shared and outlives the call: without a
    # rollback, the turn row left uncommitted by a mid-append failure (between
    # the turn INSERT and the head INSERT) would ride the NEXT append's
    # commit() — duplicating the delta, so a resume would replay entries (and
    # re-execute tools) twice.
    import sqlite3

    from lovia.stores import SQLiteCheckpointer

    cp = SQLiteCheckpointer(":memory:")
    await cp.append("r1", [InputEntry(role="user", content="one")], _head(turns=1))

    conn = cp._connect()
    conn.execute("ALTER TABLE snapshot_heads RENAME TO snapshot_heads_gone")
    conn.commit()
    with pytest.raises(sqlite3.OperationalError):
        await cp.append("r1", [InputEntry(role="user", content="two")], _head(turns=2))
    conn.execute("ALTER TABLE snapshot_heads_gone RENAME TO snapshot_heads")
    conn.commit()

    # The retry (as save_terminal would do with the same delta) must store the
    # delta exactly once.
    await cp.append("r1", [InputEntry(role="user", content="two")], _head(turns=2))
    snap = await cp.load("r1")
    assert snap is not None
    assert [e.content for e in snap.entries] == ["one", "two"]  # type: ignore[union-attr]


async def test_checkpointer_head_only_append_adds_no_turn_row() -> None:
    # An empty-entries append (e.g. marking completion) refreshes the head
    # without growing the entry log.
    from lovia.stores import SQLiteCheckpointer

    cp = SQLiteCheckpointer(":memory:")
    await cp.append("r1", [InputEntry(role="user", content="hi")], _head(turns=1))
    await cp.append("r1", [], _head(turns=1, status="completed"))

    snap = await cp.load("r1")
    assert snap is not None
    assert snap.status == "completed"
    assert [e.content for e in snap.entries] == ["hi"]  # type: ignore[union-attr]
    conn = cp._connect()
    rows = conn.execute("SELECT COUNT(*) FROM snapshot_turns").fetchone()[0]
    assert rows == 1


async def test_sqlite_stores_keep_non_ascii_verbatim() -> None:
    # ensure_ascii=False: CJK content round-trips AND is stored unescaped
    # (readable, and roughly half the bytes of \\uXXXX escapes).
    from lovia.stores import SQLiteCheckpointer

    s = SQLiteSession(":memory:")
    await s.append(
        "u1",
        [InputEntry(role="user", content="你好，世界")],
        run_id="r1",
        meta={"备注": "中文元数据"},
    )
    segs = await s.segments("u1")
    assert segs[0].entries[0].content == "你好，世界"  # type: ignore[union-attr]
    assert segs[0].meta == {"备注": "中文元数据"}
    row = (
        s._connect()
        .execute("SELECT entries_json, meta_json FROM session_runs WHERE run_id = 'r1'")
        .fetchone()
    )
    assert "你好，世界" in row[0] and "中文元数据" in row[1]

    cp = SQLiteCheckpointer(":memory:")
    await cp.append("r1", [AssistantTextEntry(content="答案是四十二")], _head())
    snap = await cp.load("r1")
    assert snap is not None
    assert snap.entries[0].content == "答案是四十二"  # type: ignore[union-attr]
    turn_row = (
        cp._connect().execute("SELECT entries_json FROM snapshot_turns").fetchone()
    )
    assert "答案是四十二" in turn_row[0]


async def test_same_run_id_under_two_sessions_both_stored() -> None:
    # Idempotency is scoped to (session_id, run_id), not run_id alone.
    s = SQLiteSession(":memory:")
    await s.append("u1", [InputEntry(role="user", content="one")], run_id="r")
    await s.append("u2", [InputEntry(role="user", content="two")], run_id="r")
    assert [e.content for e in await s.load("u1")] == ["one"]  # type: ignore[union-attr]
    assert [e.content for e in await s.load("u2")] == ["two"]  # type: ignore[union-attr]


async def test_wal_option_enables_wal_journal_mode(tmp_path: Path) -> None:
    from lovia.stores import SQLiteCheckpointer

    s = SQLiteSession(tmp_path / "wal.db", wal=True)
    await s.append("u1", [InputEntry(role="user", content="hi")], run_id="r1")
    assert [e.content for e in await s.load("u1")] == ["hi"]  # type: ignore[union-attr]
    with s._conn() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"

    # Default stays off (SQLite's default journal mode, not WAL).
    plain = SQLiteSession(tmp_path / "plain.db")
    await plain.append("u1", [InputEntry(role="user", content="hi")])
    with plain._conn() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal"

    cp = SQLiteCheckpointer(tmp_path / "wal.db", wal=True)
    await cp.append("r1", [InputEntry(role="user", content="hi")], _head())
    snap = await cp.load("r1")
    assert snap is not None and len(snap.entries) == 1


# ------------------------------------------------------------------ rewind ---


@pytest.fixture(params=["memory", "sqlite"])
def rw_session(request, tmp_path):
    if request.param == "memory":
        return InMemorySession()
    return SQLiteSession(tmp_path / "rewind.db")


def _turn(i: int) -> list:
    """One user→assistant run: [user u{i}, assistant a{i}]."""
    return [
        InputEntry(role="user", content=f"u{i}"),
        AssistantTextEntry(content=f"a{i}"),
    ]


async def test_rewind_drops_whole_later_runs(rw_session) -> None:
    s = rw_session
    for i in range(3):
        await s.append("s", _turn(i), run_id=f"r{i}", meta={"note": i})

    removed = await s.rewind("s", keep_entries=4)  # cut on the r1/r2 edge
    assert removed == 2
    entries = await s.load("s")
    assert [e.content for e in entries] == ["u0", "a0", "u1", "a1"]
    # Kept runs survive whole — segments, run ids, and metas untouched.
    segs = await s.segments("s")
    assert [seg.run_id for seg in segs] == ["r0", "r1"]
    assert [seg.meta for seg in segs] == [{"note": 0}, {"note": 1}]


async def test_rewind_truncates_inside_a_run_and_drops_its_meta(rw_session) -> None:
    s = rw_session
    await s.append("s", _turn(0), run_id="r0", meta={"note": 0})
    # r1 holds two user turns (a mid-run injection).
    await s.append("s", _turn(1) + _turn(2), run_id="r1", meta={"note": 1})

    removed = await s.rewind("s", keep_entries=4)  # keep r0 + r1's first turn
    assert removed == 2
    entries = await s.load("s")
    assert [e.content for e in entries] == ["u0", "a0", "u1", "a1"]
    segs = await s.segments("s")
    assert [seg.run_id for seg in segs] == ["r0", "r1"]
    assert segs[0].meta == {"note": 0}
    # The truncated run's meta was computed after content that no longer
    # exists (carried context state) — it must not survive the cut.
    assert segs[1].meta is None


async def test_rewind_drops_dangling_tool_call_at_the_cut(rw_session) -> None:
    s = rw_session
    await s.append(
        "s",
        [
            InputEntry(role="user", content="u"),
            ToolCallEntry(call_id="c1", name="f", arguments="{}"),
            ToolResultEntry(call_id="c1", output="r"),
            AssistantTextEntry(content="a"),
        ],
        run_id="r0",
    )
    # Cutting between the call and its result must not leave the dangling
    # call behind (providers reject a tool_use without its result).
    removed = await s.rewind("s", keep_entries=2)
    assert removed == 3
    entries = await s.load("s")
    assert [type(e).__name__ for e in entries] == ["InputEntry"]


async def test_rewind_boundary_truncated_to_nothing_drops_the_run(rw_session) -> None:
    s = rw_session
    await s.append("s", _turn(0), run_id="r0")
    await s.append(
        "s",
        [
            ToolCallEntry(call_id="c1", name="f", arguments="{}"),
            ToolResultEntry(call_id="c1", output="r"),
        ],
        run_id="r1",
    )
    # Keeping only r1's dangling call leaves nothing valid — the run goes too.
    removed = await s.rewind("s", keep_entries=3)
    assert removed == 2
    assert [seg.run_id for seg in await s.segments("s")] == ["r0"]


async def test_rewind_to_zero_empties_the_session(rw_session) -> None:
    s = rw_session
    await s.append("s", _turn(0))
    assert await s.rewind("s", keep_entries=0) == 2
    assert await s.load("s") == []
    assert await s.segments("s") == []


async def test_rewind_past_the_end_is_a_noop(rw_session) -> None:
    s = rw_session
    await s.append("s", _turn(0), run_id="r0", meta={"note": 0})
    assert await s.rewind("s", keep_entries=2) == 0
    assert await s.rewind("s", keep_entries=99) == 0
    assert await s.rewind("missing", keep_entries=0) == 0
    segs = await s.segments("s")
    assert len(segs) == 1 and segs[0].meta == {"note": 0}


async def test_rewind_validates_arguments(rw_session) -> None:
    with pytest.raises(ValueError, match="keep_entries"):
        await rw_session.rewind("s", keep_entries=-1)


async def test_rewind_survives_sqlite_reopen(tmp_path) -> None:
    path = tmp_path / "rewound.db"
    s = SQLiteSession(path)
    for i in range(2):
        await s.append("s", _turn(i), run_id=f"r{i}")
    await s.rewind("s", keep_entries=2)

    reopened = SQLiteSession(path)
    entries = await reopened.load("s")
    assert [e.content for e in entries] == ["u0", "a0"]


# ------------------------------------------------- transient store failures ---


def _flaky_connect(
    failures: list[Exception], calls: list[int]
) -> Callable[..., sqlite3.Connection]:
    """A ``sqlite3.connect`` that raises ``failures`` in order, then connects."""
    real = sqlite3.connect

    def connect(*args: object, **kwargs: object) -> sqlite3.Connection:
        calls.append(1)
        if failures:
            raise failures.pop(0)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    return connect


async def test_sqlite_retries_a_transient_failure(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = SQLiteSession(tmp_path / "flaky.db")
    calls: list[int] = []
    monkeypatch.setattr(
        sqlite3,
        "connect",
        _flaky_connect(
            [sqlite3.OperationalError("unable to open database file")], calls
        ),
    )
    await s.append("u1", [InputEntry(role="user", content="hi")])
    assert len(calls) == 2

    monkeypatch.undo()
    entries = await s.load("u1")
    assert [e.content for e in entries] == ["hi"]  # type: ignore[union-attr]


async def test_sqlite_gives_up_after_the_retry_budget(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = SQLiteSession(tmp_path / "dead.db")
    calls: list[int] = []
    monkeypatch.setattr(
        sqlite3,
        "connect",
        _flaky_connect(
            [sqlite3.OperationalError("unable to open database file")] * 9, calls
        ),
    )
    with pytest.raises(sqlite3.OperationalError, match="unable to open database file"):
        await s.append("u1", [InputEntry(role="user", content="hi")])
    # Three retries, then one last attempt whose failure propagates.
    assert len(calls) == 4


async def test_sqlite_does_not_retry_a_bug(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = SQLiteSession(tmp_path / "broken.db")
    calls: list[int] = []
    monkeypatch.setattr(
        sqlite3,
        "connect",
        _flaky_connect(
            [sqlite3.OperationalError("no such table: segments")] * 9, calls
        ),
    )
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        await s.append("u1", [InputEntry(role="user", content="hi")])
    assert len(calls) == 1


async def test_sqlite_does_not_retry_what_may_have_committed(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # SQLITE_IOERR can surface from commit() after the writes landed, and a
    # retried checkpoint append would store the same entries under a second
    # seq. It stays out of the retry set for that reason alone.
    s = SQLiteSession(tmp_path / "ioerr.db")
    calls: list[int] = []
    monkeypatch.setattr(
        sqlite3,
        "connect",
        _flaky_connect([sqlite3.OperationalError("disk I/O error")] * 9, calls),
    )
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        await s.append("u1", [InputEntry(role="user", content="hi")])
    assert len(calls) == 1


# --------------------------------------------------------------- WAL mode ---


class _WalRefusingConnection:
    """A real connection that reports WAL as refused, as a network mount would.

    ``PRAGMA journal_mode=WAL`` without the assignment reports the *current*
    mode, so the store reads back something other than "wal" — exactly what
    SQLite does on a filesystem with no shared memory — while every other
    statement runs for real.
    """

    def __init__(self, real: sqlite3.Connection) -> None:
        object.__setattr__(self, "_real", real)

    def execute(self, sql: str, *args: object) -> sqlite3.Cursor:
        real: sqlite3.Connection = object.__getattribute__(self, "_real")
        if "journal_mode=wal" in sql.lower().replace(" ", ""):
            return real.execute("PRAGMA journal_mode")
        return real.execute(sql, *args)

    def __getattr__(self, name: str) -> object:
        return getattr(object.__getattribute__(self, "_real"), name)

    def __setattr__(self, name: str, value: object) -> None:
        setattr(object.__getattribute__(self, "_real"), name, value)


def _refuse_wal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every new connection report WAL as refused, from a clean slate."""
    from lovia.stores import _sqlite

    real = sqlite3.connect
    monkeypatch.setattr(
        sqlite3, "connect", lambda *a, **k: _WalRefusingConnection(real(*a, **k))
    )
    monkeypatch.setattr(_sqlite, "_WAL_REFUSED", set())


async def test_sqlite_warns_once_when_wal_is_refused(
    tmp_path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _refuse_wal(monkeypatch)
    s = SQLiteSession(tmp_path / "nowal.db", wal=True)
    with caplog.at_level(logging.WARNING, logger="lovia.stores._sqlite"):
        await s.append("u1", [InputEntry(role="user", content="one")])
        await s.append("u1", [InputEntry(role="user", content="two")])
    # Connections are per-operation; the refusal is a property of the file.
    assert caplog.text.count("WAL was refused") == 1
    # And the store still works, just without concurrent readers.
    assert [e.content for e in await s.load("u1")] == ["one", "two"]  # type: ignore[union-attr]


async def test_wal_refusal_is_announced_once_per_file_not_per_store(
    tmp_path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # The shape ChatStore.sqlite builds: several stores, one file. The journal
    # mode belongs to the file, so only one of them gets to report it.
    _refuse_wal(monkeypatch)
    path = tmp_path / "shared.db"
    session = SQLiteSession(path, wal=True)
    checkpointer = SQLiteCheckpointer(path, wal=True)
    with caplog.at_level(logging.WARNING, logger="lovia.stores._sqlite"):
        await session.append("u1", [InputEntry(role="user", content="one")])
        await checkpointer.load("r1")
    assert caplog.text.count("WAL was refused") == 1


def test_open_failure_names_descriptor_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lovia.stores import _sqlite

    monkeypatch.setattr(_sqlite, "out_of_file_descriptors", lambda: 256)
    enriched = _sqlite._explain_open_failure(
        sqlite3.OperationalError("unable to open database file")
    )
    assert "out of file descriptors" in str(enriched)
    assert "soft limit 256" in str(enriched)
    # The enriched message must stay recognizable, or _run would stop retrying it.
    assert _sqlite._is_transient(enriched)


def test_open_failure_left_alone_when_descriptors_are_fine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lovia.stores import _sqlite

    monkeypatch.setattr(_sqlite, "out_of_file_descriptors", lambda: None)
    original = sqlite3.OperationalError("unable to open database file")
    assert _sqlite._explain_open_failure(original) is original
