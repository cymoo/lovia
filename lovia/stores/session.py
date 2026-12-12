"""Session implementations: in-memory and SQLite-backed.

Both are **append-only run logs**: each finished run appends its entries as one
segment keyed by ``run_id``, and :meth:`load` returns the flat concatenation in
run order. Append is idempotent per ``run_id`` (re-issuing a completed run never
duplicates it). :class:`SQLiteSession` stores one row per run (never rewriting an
old row); :class:`InMemorySession` keeps the segments in a list. No extra
dependencies — SQLite goes through the stdlib :mod:`sqlite3` driver and
:func:`asyncio.to_thread`.

Both also provide two explicit **maintenance** operations (neither is part of
the :class:`~lovia.session.Session` protocol) — the sanctioned carve-outs from
append-only:

* ``trim_tool_results`` truncates old stored tool outputs in place. The runner
  never rewrites history, but an operator may reclaim space, and the operation
  preserves what everything else depends on — run boundaries, entry count and
  order, ``call_id`` pairing — so body indices, summary coverage, and the
  (result-length-blind) compaction fingerprint all survive. Configure a
  :class:`~lovia.context.FileResultStore` on the compaction policy *before*
  relying on trim: offloaded outputs archived there stay fully recoverable via
  ``recall_tool_result``; un-archived ones are truncated for good.
* ``rewind`` drops the transcript's tail — the primitive behind "edit that
  message and resend" / "regenerate" (a linear, destructive undo; no
  branching). Whole later runs are deleted; a run the cut lands inside is
  truncated, kept tool-consistent, and loses its per-run ``meta`` (carried
  context state computed after content that no longer exists must not leak
  back in).

Both can also ``search_text`` — find the sessions whose user or assistant text
contains a query (read-only, also outside the protocol).
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..session import Segment, Session
from ..types import JsonObject
from ..transcript import (
    ToolResultEntry,
    TranscriptEntry,
    drop_dangling_tool_calls,
    entry_from_dict,
    entry_to_dict,
)
from ._sqlite import SQLiteStore


def _trim_marker(call_id: str, dropped: int) -> str:
    """Honest tail appended to a truncated stored tool output."""
    return (
        f"\n[... {dropped:,} chars trimmed from stored history; "
        f'recall_tool_result("{call_id}") returns the full output '
        "only if it was archived to a result store]"
    )


# Fixed tail of the marker, used to recognize already-trimmed outputs so a
# periodic trim job is idempotent instead of shaving the marker itself.
_TRIM_SENTINEL = "archived to a result store]"


def _trim_entries(
    entries: list[TranscriptEntry], keep_chars: int
) -> tuple[list[TranscriptEntry], int]:
    """Truncate oversized tool outputs; return (new entries, trimmed count).

    Entries are replaced, never mutated — transcript entries are immutable by
    convention (identity-keyed token memos rely on it). Structure is preserved
    exactly: same entry count, order, ``call_id`` and ``is_error``; ``raw`` is
    dropped alongside the output it mirrors. A trim that would not actually
    shrink the output (the marker outweighs the saving) is skipped.
    """
    out: list[TranscriptEntry] = []
    trimmed = 0
    for entry in entries:
        if isinstance(entry, ToolResultEntry) and not entry.output.endswith(
            _TRIM_SENTINEL
        ):
            dropped = len(entry.output) - keep_chars
            marker = _trim_marker(entry.call_id, dropped)
            if dropped > len(marker):
                out.append(
                    ToolResultEntry(
                        call_id=entry.call_id,
                        output=entry.output[:keep_chars] + marker,
                        raw=None,
                        is_error=entry.is_error,
                    )
                )
                trimmed += 1
                continue
        out.append(entry)
    return out, trimmed


def _validate_trim_args(keep_chars: int, keep_runs: int) -> None:
    if keep_chars < 0:
        raise ValueError("keep_chars must be >= 0")
    if keep_runs < 0:
        raise ValueError("keep_runs must be >= 0")


def _validate_keep_entries(keep_entries: int) -> None:
    if keep_entries < 0:
        raise ValueError("keep_entries must be >= 0")


# Shared rewind walk over in-order segments (backend-agnostic).
#
# Splits ``segments`` at the ``keep_entries``-th flat entry: segments wholly
# before the cut survive untouched; the segment the cut lands inside is
# truncated (then made tool-consistent — cutting between a call and its result
# would otherwise leave a dangling pair the providers reject) and loses its
# ``meta``, which was computed at that run's END, after content that no longer
# exists; everything later is dropped. Returns ``(kept, boundary, removed)``
# where ``boundary`` is the truncated segment (``None`` when the cut falls on
# a segment edge or the truncation left nothing worth keeping) and ``removed``
# counts entries dropped from the flat view. ``removed == 0`` means no-op.
def _rewind_split(
    segments: list[Segment], keep_entries: int
) -> tuple[list[Segment], Segment | None, int]:
    total = sum(len(seg.entries) for seg in segments)
    if keep_entries >= total:
        return segments, None, 0
    kept: list[Segment] = []
    boundary: Segment | None = None
    remaining = keep_entries
    for seg in segments:
        if remaining >= len(seg.entries):
            kept.append(seg)
            remaining -= len(seg.entries)
            continue
        if remaining > 0:
            entries = drop_dangling_tool_calls(seg.entries[:remaining])
            if entries:
                boundary = Segment(run_id=seg.run_id, entries=entries, meta=None)
        break
    kept_total = sum(len(seg.entries) for seg in kept) + (
        len(boundary.entries) if boundary is not None else 0
    )
    return kept, boundary, total - kept_total


@dataclass(frozen=True)
class TextMatch:
    """A session whose user or assistant text contains a search query (see
    ``search_text``), with a short piece of that text around the match, and
    the entry it is in: its run and its place in that run's entries.

    The place holds for good: runs are only ever appended, and a rewind cuts
    a run's tail, so a later entry never takes an earlier one's place."""

    session_id: str
    snippet: str
    run_id: str
    index: int


# A snippet starts this many characters before the match and runs this long:
# a narrow sidebar row still shows the match, even in CJK text.
_SNIPPET_BEFORE = 12
_SNIPPET_WIDTH = 96
# Markdown that reads as noise on one plain line: code ticks, emphasis
# stars, table pipes. Dropped around the match, never from the match itself.
_MARKUP = re.compile(r"[`*|]+")


def _said(entry: Any) -> str:
    """What a person or the model said in a stored entry: a user input's text
    parts or an assistant's text. Everything else — system prompts,
    reasoning, tool calls and results, image data — is "" and never matches."""
    if not isinstance(entry, dict):
        return ""
    kind, content = entry.get("type"), entry.get("content")
    if kind == "assistant_text" or (kind == "input" and entry.get("role") == "user"):
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(
                p["text"]
                for p in content
                if isinstance(p, dict)
                and p.get("type") == "text"
                and isinstance(p.get("text"), str)
            )
    return ""


def _snippet_in(entries: list[Any], pattern: re.Pattern[str]) -> tuple[str, int] | None:
    """A snippet around the match in the latest entry whose text has one, and
    that entry's index."""
    for index in range(len(entries) - 1, -1, -1):
        text = _said(entries[index])
        if (m := pattern.search(text)) is None:
            continue
        lo = max(0, m.start() - _SNIPPET_BEFORE)
        if lo <= 4:
            lo = 0
        elif gap := re.search(r"\s", text[lo : m.start()]):
            lo += gap.end()  # start on a word, not inside one
        hi = max(m.end(), lo + _SNIPPET_WIDTH)
        around = (
            _MARKUP.sub(" ", text[lo : m.start()]),
            _MARKUP.sub(" ", text[m.end() : hi]),
        )
        piece = " ".join(f"{around[0]}{m.group()}{around[1]}".split())
        snippet = ("…" if lo else "") + piece + ("…" if hi < len(text) else "")
        return snippet, index
    return None


def _validate_search_args(limit: int) -> None:
    if limit < 0:
        raise ValueError("limit must be >= 0")


class InMemorySession(Session):
    """A :class:`~lovia.session.Session` that keeps per-run segments in a dict."""

    def __init__(self) -> None:
        self._segments: dict[str, list[Segment]] = defaultdict(list)
        self._lock = asyncio.Lock()

    async def segments(self, session_id: str) -> list[Segment]:
        async with self._lock:
            # Copy entries (list) and meta (deep) so a caller mutating the
            # returned segments can't corrupt stored state through the read API
            # — matching the snapshot semantics SQLiteSession gets via JSON.
            return [
                Segment(seg.run_id, list(seg.entries), copy.deepcopy(seg.meta))
                for seg in self._segments.get(session_id, [])
            ]

    async def append(
        self,
        session_id: str,
        entries: list[TranscriptEntry],
        *,
        run_id: str | None = None,
        meta: JsonObject | None = None,
    ) -> str:
        async with self._lock:
            segs = self._segments[session_id]
            rid = run_id if run_id is not None else uuid4().hex
            if any(seg.run_id == rid for seg in segs):
                return rid  # idempotent: this run is already stored
            # Snapshot meta on write so a caller mutating/reusing the dict after
            # append can't retroactively change stored state (append-only).
            segs.append(
                Segment(run_id=rid, entries=list(entries), meta=copy.deepcopy(meta))
            )
            return rid

    async def clear(self, session_id: str) -> None:
        async with self._lock:
            self._segments.pop(session_id, None)

    async def trim_tool_results(
        self, session_id: str, *, keep_chars: int = 400, keep_runs: int = 1
    ) -> int:
        """Truncate stored tool outputs older than the last ``keep_runs`` runs.

        A maintenance operation for long-lived sessions (see the module
        docstring for the contract): each qualifying
        :class:`~lovia.transcript.ToolResultEntry` keeps its first
        ``keep_chars`` characters plus an honest trim marker; entry structure
        is preserved. The ``keep_runs`` most recent runs stay verbatim — they
        are what the next run actually converses over. Idempotent. Returns
        the number of results trimmed.
        """
        _validate_trim_args(keep_chars, keep_runs)
        async with self._lock:
            segs = self._segments.get(session_id, [])
            total = 0
            for seg in segs[: max(0, len(segs) - keep_runs)]:
                entries, trimmed = _trim_entries(seg.entries, keep_chars)
                if trimmed:
                    seg.entries = entries
                    total += trimmed
            return total

    async def rewind(self, session_id: str, *, keep_entries: int) -> int:
        """Drop everything after the first ``keep_entries`` flat entries.

        The destructive-undo primitive behind "edit & resend" / "regenerate":
        indices refer to the flat :meth:`~lovia.session.Session.load` view.
        Whole later runs are deleted; a run the cut lands inside is truncated,
        made tool-consistent (a dangling tool call at the cut is dropped too),
        and loses its per-run ``meta``. ``keep_entries=0`` empties the session;
        a count at or past the end is a no-op. Returns the number of entries
        removed from the flat view.
        """
        _validate_keep_entries(keep_entries)
        async with self._lock:
            segs = self._segments.get(session_id, [])
            kept, boundary, removed = _rewind_split(segs, keep_entries)
            if removed == 0:
                return 0
            new_segs = kept + ([boundary] if boundary is not None else [])
            if new_segs:
                self._segments[session_id] = new_segs
            else:
                self._segments.pop(session_id, None)
            return removed

    async def search_text(
        self,
        query: str,
        *,
        session_ids: Collection[str] | None = None,
        limit: int = 50,
    ) -> list[TextMatch]:
        """Sessions whose user or assistant text contains ``query``, ignoring
        case: at most ``limit``, the most recently started session first, and
        only among ``session_ids`` if given. Same contract as
        :meth:`SQLiteSession.search_text`."""
        _validate_search_args(limit)
        if not query.strip() or not limit:
            return []
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        wanted = set(session_ids) if session_ids is not None else None
        async with self._lock:
            found: list[TextMatch] = []
            for sid in reversed(self._segments):
                if wanted is not None and sid not in wanted:
                    continue
                for seg in reversed(self._segments[sid]):
                    entries = [entry_to_dict(e) for e in seg.entries]
                    if (hit := _snippet_in(entries, pattern)) is not None:
                        found.append(TextMatch(sid, hit[0], seg.run_id, hit[1]))
                        break
                if len(found) >= limit:
                    break
            return found


_SESSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS session_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    entries_json TEXT NOT NULL,
    meta_json TEXT,
    created_at REAL NOT NULL,
    UNIQUE(session_id, run_id)
);
CREATE INDEX IF NOT EXISTS idx_session_runs_sid
    ON session_runs(session_id, id);
"""


class SQLiteSession(SQLiteStore, Session):
    """A :class:`~lovia.session.Session` persisted to a SQLite file.

    One row per run in ``session_runs``, keyed by ``(session_id, run_id)``:
    append is a single ``INSERT OR IGNORE`` (idempotent per ``run_id``) and an
    old row is never rewritten. ``segments`` returns each run in insertion
    order (the autoincrement ``id``, since ``run_id`` is opaque); ``load``
    (inherited) flattens them.

    ``wal=True`` enables WAL journal mode + a busy timeout for stores whose
    file is shared with other writers (another process, or the checkpoint/meta
    stores of a web deployment); see :class:`~lovia.stores._sqlite.SQLiteStore`.
    """

    def __init__(self, path: str | Path, *, wal: bool = False) -> None:
        super().__init__(path, _SESSION_SCHEMA, name="session", wal=wal)

    async def segments(self, session_id: str) -> list[Segment]:
        def _impl() -> list[Segment]:
            with self._conn() as conn:
                rows = conn.execute(
                    "SELECT run_id, entries_json, meta_json FROM session_runs "
                    "WHERE session_id = ? ORDER BY id ASC",
                    (session_id,),
                ).fetchall()
                return [
                    Segment(
                        run_id=r[0],
                        entries=[entry_from_dict(d) for d in json.loads(r[1])],
                        meta=json.loads(r[2]) if r[2] is not None else None,
                    )
                    for r in rows
                ]

        return await self._run(_impl)

    async def append(
        self,
        session_id: str,
        entries: list[TranscriptEntry],
        *,
        run_id: str | None = None,
        meta: JsonObject | None = None,
    ) -> str:
        rid = run_id if run_id is not None else uuid4().hex
        # Serialize on the event loop (atomic w.r.t. other tasks) so the
        # worker thread never reads shared entry/meta objects.
        entries_json = json.dumps(
            [entry_to_dict(e) for e in entries], ensure_ascii=False
        )
        meta_json = json.dumps(meta, ensure_ascii=False) if meta is not None else None
        created_at = time.time()

        def _impl() -> None:
            with self._tx() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO session_runs "
                    "(session_id, run_id, entries_json, meta_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (session_id, rid, entries_json, meta_json, created_at),
                )

        await self._run(_impl)
        return rid

    async def clear(self, session_id: str) -> None:
        def _impl() -> None:
            with self._tx() as conn:
                conn.execute(
                    "DELETE FROM session_runs WHERE session_id = ?", (session_id,)
                )

        await self._run(_impl)

    async def trim_tool_results(
        self, session_id: str, *, keep_chars: int = 400, keep_runs: int = 1
    ) -> int:
        """Truncate stored tool outputs older than the last ``keep_runs`` runs.

        Same contract as :meth:`InMemorySession.trim_tool_results`; rewrites
        only the rows whose entries actually changed, in one transaction.
        """
        _validate_trim_args(keep_chars, keep_runs)

        def _impl() -> int:
            # _tx: a mid-trim failure rolls back the partial rewrite instead
            # of leaving it to ride the next operation's commit().
            with self._tx() as conn:
                rows = conn.execute(
                    "SELECT id, entries_json FROM session_runs "
                    "WHERE session_id = ? ORDER BY id ASC",
                    (session_id,),
                ).fetchall()
                total = 0
                for row_id, entries_json in rows[: max(0, len(rows) - keep_runs)]:
                    entries = [entry_from_dict(d) for d in json.loads(entries_json)]
                    trimmed_entries, trimmed = _trim_entries(entries, keep_chars)
                    if trimmed:
                        conn.execute(
                            "UPDATE session_runs SET entries_json = ? WHERE id = ?",
                            (
                                json.dumps(
                                    [entry_to_dict(e) for e in trimmed_entries],
                                    ensure_ascii=False,
                                ),
                                row_id,
                            ),
                        )
                        total += trimmed
                return total

        return await self._run(_impl)

    async def rewind(self, session_id: str, *, keep_entries: int) -> int:
        """Drop everything after the first ``keep_entries`` flat entries.

        Same contract as :meth:`InMemorySession.rewind`; row deletes and the
        boundary-row rewrite happen in one transaction.
        """
        _validate_keep_entries(keep_entries)

        def _impl() -> int:
            with self._tx() as conn:
                rows = conn.execute(
                    "SELECT id, run_id, entries_json FROM session_runs "
                    "WHERE session_id = ? ORDER BY id ASC",
                    (session_id,),
                ).fetchall()
                segments = [
                    Segment(
                        run_id=r[1],
                        entries=[entry_from_dict(d) for d in json.loads(r[2])],
                    )
                    for r in rows
                ]
                kept, boundary, removed = _rewind_split(segments, keep_entries)
                if removed == 0:
                    return 0
                # Rows past the kept prefix: rewrite the boundary run in place
                # (dropping its meta — see _rewind_split), delete the rest.
                next_row = len(kept)
                if boundary is not None:
                    conn.execute(
                        "UPDATE session_runs "
                        "SET entries_json = ?, meta_json = NULL WHERE id = ?",
                        (
                            json.dumps(
                                [entry_to_dict(e) for e in boundary.entries],
                                ensure_ascii=False,
                            ),
                            rows[next_row][0],
                        ),
                    )
                    next_row += 1
                for row in rows[next_row:]:
                    conn.execute("DELETE FROM session_runs WHERE id = ?", (row[0],))
                return removed

        return await self._run(_impl)

    async def search_text(
        self,
        query: str,
        *,
        session_ids: Collection[str] | None = None,
        limit: int = 50,
    ) -> list[TextMatch]:
        """Sessions whose user or assistant text contains ``query``, ignoring
        case: at most ``limit``, the one with the latest matching run first,
        and only among ``session_ids`` if given.

        Each match carries a snippet around the match in its latest such
        entry, and where that entry is (``run_id``, ``index``). Tool calls
        and results, reasoning, system prompts and image data are not
        searched. No index: runs are scanned newest first and the scan stops
        at ``limit`` sessions.
        """
        _validate_search_args(limit)
        wanted = set(session_ids) if session_ids is not None else None
        if not query.strip() or not limit or wanted == set():
            return []
        pattern = re.compile(re.escape(query), re.IGNORECASE)
        # A cheap first cut in SQL: the text sits in the column as json.dumps
        # wrote it, so look for the query in that same form. LIKE folds case
        # for ASCII only, and a line break may join two text parts that the
        # column holds apart: such a query skips the cut rather than miss.
        where, params = "", tuple[str, ...]()
        if "\n" not in query and not any(
            not c.isascii() and c.lower() != c.upper() for c in query
        ):
            encoded = json.dumps(query, ensure_ascii=False)[1:-1]
            like = "%" + re.sub(r"([\\%_])", r"\\\1", encoded) + "%"
            where, params = "WHERE entries_json LIKE ? ESCAPE '\\' ", (like,)

        def _impl() -> list[TextMatch]:
            found: list[TextMatch] = []
            seen: set[str] = set()
            with self._conn() as conn:
                rows = conn.execute(
                    "SELECT session_id, run_id, entries_json FROM session_runs "
                    f"{where}ORDER BY id DESC",
                    params,
                )
                for sid, run_id, entries_json in rows:
                    if sid in seen or (wanted is not None and sid not in wanted):
                        continue
                    hit = _snippet_in(json.loads(entries_json), pattern)
                    if hit is None:
                        continue
                    seen.add(sid)
                    found.append(TextMatch(sid, hit[0], run_id, hit[1]))
                    if len(found) >= limit:
                        break
            return found

        return await self._run(_impl)
