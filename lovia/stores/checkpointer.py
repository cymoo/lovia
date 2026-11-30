"""Checkpointer implementations: in-memory and SQLite-backed.

Both store a run as an **append-only entry log plus a small mutable head**:
:meth:`append` adds a batch of new entries and overwrites the head, so a long
run never rewrites the entries it already persisted. The loop appends several
times per turn — after the model message and after each tool result — each call
storing only the entries since the last. :class:`SQLiteCheckpointer` keeps one
row per non-empty append in ``snapshot_turns`` (ordered by ``seq``) and one head
row in ``snapshot_heads``; :class:`InMemoryCheckpointer` keeps them in dicts.
"""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path

from ..transcript import TranscriptEntry, entry_from_dict, entry_to_dict
from ..checkpointer import RunHead, RunSnapshot
from ._sqlite import SQLiteStore


def _frozen(head: RunHead) -> RunHead:
    """An independent copy of ``head``'s mutable bits (usage, context_state,
    output_step, in_flight).

    ``context_state`` is deep-copied: it is a ``JsonObject`` whose *nested*
    lists/dicts the context policy mutates in place across turns, so a shallow
    copy would still alias the live run state.
    """
    return replace(
        head,
        usage=head.usage.clone(),
        context_state=copy.deepcopy(head.context_state),
        output_step=dict(head.output_step),
        in_flight=None if head.in_flight is None else list(head.in_flight),
    )


class InMemoryCheckpointer:
    """Trivial in-process checkpointer. Useful for tests and short-lived runs.

    ``append`` freezes the head at call time — matching SQLite, which
    serializes immediately — because the caller's :class:`RunHead` aliases the
    run's *live* ``context_state`` dict, and a stored reference would keep
    mutating as the run proceeds. ``load`` hands out copies for the same
    reason: a caller mutating the returned snapshot must not corrupt the
    store.

    No lock: the method bodies contain no ``await``, so each call is atomic
    on the event loop as-is. (:class:`~lovia.stores.session.InMemorySession`
    carries one only as belt-and-braces should an await ever creep in.)
    """

    def __init__(self) -> None:
        self._entries: dict[str, list[TranscriptEntry]] = {}
        self._heads: dict[str, RunHead] = {}

    async def append(
        self, run_id: str, entries: list[TranscriptEntry], head: RunHead
    ) -> None:
        self._entries.setdefault(run_id, []).extend(entries)
        self._heads[run_id] = _frozen(head)

    async def load(self, run_id: str) -> RunSnapshot | None:
        head = self._heads.get(run_id)
        if head is None:
            return None
        return RunSnapshot.from_parts(
            run_id, list(self._entries.get(run_id, [])), _frozen(head)
        )

    async def delete(self, run_id: str) -> None:
        self._entries.pop(run_id, None)
        self._heads.pop(run_id, None)


_CHECKPOINT_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshot_heads (
    run_id TEXT PRIMARY KEY,
    head_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshot_turns (
    run_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    entries_json TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
"""


class SQLiteCheckpointer(SQLiteStore):
    """Persist a run to SQLite as append-only turn rows plus one head row.

    ``wal=True`` enables WAL journal mode + a busy timeout for stores whose
    file is shared with other writers (another process, or the session/meta
    stores of a web deployment); see :class:`~lovia.stores._sqlite.SQLiteStore`.
    """

    def __init__(self, path: str | Path, *, wal: bool = False) -> None:
        super().__init__(path, _CHECKPOINT_SCHEMA, name="checkpoint", wal=wal)

    async def append(
        self, run_id: str, entries: list[TranscriptEntry], head: RunHead
    ) -> None:
        # Serialize on the event loop, not in the worker thread: ``head``
        # aliases the run's live ``context_state`` and the entries are shared
        # objects, so snapshotting them here (atomically w.r.t. other tasks)
        # keeps the thread free of any view of mutable run state.
        entries_json = (
            json.dumps([entry_to_dict(e) for e in entries], ensure_ascii=False)
            if entries
            else None
        )
        head_json = head.to_json()
        updated_at = head.updated_at
        await self._run(
            lambda: self._append_sync(run_id, entries_json, head_json, updated_at)
        )

    def _append_sync(
        self, run_id: str, entries_json: str | None, head_json: str, updated_at: float
    ) -> None:
        with self._tx() as conn:
            if entries_json is not None:
                next_seq = conn.execute(
                    "SELECT COALESCE(MAX(seq), -1) + 1 FROM snapshot_turns "
                    "WHERE run_id = ?",
                    (run_id,),
                ).fetchone()[0]
                conn.execute(
                    "INSERT INTO snapshot_turns (run_id, seq, entries_json) "
                    "VALUES (?, ?, ?)",
                    (run_id, next_seq, entries_json),
                )
            conn.execute(
                "INSERT OR REPLACE INTO snapshot_heads (run_id, head_json, updated_at) "
                "VALUES (?, ?, ?)",
                (run_id, head_json, updated_at),
            )

    async def load(self, run_id: str) -> RunSnapshot | None:
        return await self._run(lambda: self._load_sync(run_id))

    def _load_sync(self, run_id: str) -> RunSnapshot | None:
        with self._conn() as conn:
            head_row = conn.execute(
                "SELECT head_json FROM snapshot_heads WHERE run_id = ?", (run_id,)
            ).fetchone()
            if head_row is None:
                return None
            head = RunHead.from_json(head_row[0])
            rows = conn.execute(
                "SELECT entries_json FROM snapshot_turns WHERE run_id = ? "
                "ORDER BY seq ASC",
                (run_id,),
            ).fetchall()
            entries: list[TranscriptEntry] = []
            for r in rows:
                entries.extend(entry_from_dict(d) for d in json.loads(r[0]))
            return RunSnapshot.from_parts(run_id, entries, head)

    async def delete(self, run_id: str) -> None:
        await self._run(lambda: self._delete_sync(run_id))

    def _delete_sync(self, run_id: str) -> None:
        with self._tx() as conn:
            conn.execute("DELETE FROM snapshot_turns WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM snapshot_heads WHERE run_id = ?", (run_id,))
