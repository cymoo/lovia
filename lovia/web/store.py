"""Chat store: a Session impl + a metadata table for the web UI.

The :class:`Session` Protocol only knows about ``load/append/clear`` for
transcript entries — it has no concept of "list all my chats" or "what's the
title of this one". The web layer needs both, so we add a *parallel*
metadata table (``chat_sessions``) alongside whatever ``Session`` backend
is used for transcript storage.

Defaults to a SQLite file. Pass any other ``Session`` impl
(e.g. :class:`InMemorySession`) to keep transcripts elsewhere — only the
metadata table is owned by this module.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import uuid
import weakref
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, Literal, NamedTuple, TypeVar, cast

from ..checkpointer import Checkpointer
from ..reliability import RunBudget
from ..types import JsonObject
from ..session import Segment, Session
from ..stores import (
    InMemoryCheckpointer,
    InMemorySession,
    SQLiteCheckpointer,
    SQLiteSession,
)
from ..stores._sqlite import Migration, SQLiteStore
from ..stores.session import _rewind_split
from ..transcript import InputEntry
from .process_logs import max_total_bytes, trim_total

__all__ = ["ChatMeta", "ChatStore", "RunRow", "ScheduleRow"]

_T = TypeVar("_T")

# Column order shared by every ``ChatMeta`` SELECT (and ``ChatMeta.from_row``).
_META_COLS = (
    "id, title, agent, created_at, updated_at, pinned, parent_id, "
    "origin_kind, origin_session_id, origin_ref, workspace_root, workspace_mode, "
    "workspace_mode_rev, archived, model, background_cleared"
)

# Column order shared by every ``ScheduleRow`` SELECT (and ``from_row``).
_SCHED_COLS = (
    "id, agent, input, session_id, trigger_kind, trigger_expr, "
    "next_fire, active, last_session_id, created_at, updated_at, "
    "until, max_fires, expires_at, fire_count, finished_reason, context_json, "
    "workspace_mode, workspace_root, name"
)


def _dumps_context(context: JsonObject | None) -> str | None:
    """A client context as stored; an empty one stores as NULL."""
    return json.dumps(context, ensure_ascii=False) if context else None


def _ref_offset(segments: list[Segment], ref: str) -> int | None:
    """The flat transcript index of the user message ``ref`` names, or None.

    Reads the ``"<run_id>:<n>"`` refs ``api.serialization.user_turn_refs``
    hands out: the ``n``-th user entry of run ``run_id``'s segment.
    """
    run_id, _, n = ref.rpartition(":")
    if not n.isdigit():
        return None
    offset = 0
    for seg in segments:
        if seg.run_id == run_id:
            users = [
                i
                for i, entry in enumerate(seg.entries)
                if isinstance(entry, InputEntry) and entry.role == "user"
            ]
            return offset + users[int(n)] if int(n) < len(users) else None
        offset += len(seg.entries)
    return None


def _copy_approvals(conn: sqlite3.Connection, source_id: str, target_id: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO chat_approvals (session_id, call_id, name, "
        "arguments, outcome, cause, reason, scopes, decided_at) SELECT ?, call_id, "
        "name, arguments, outcome, cause, reason, scopes, decided_at "
        "FROM chat_approvals WHERE session_id = ?",
        (target_id, source_id),
    )


# Column order shared by every ``RunRow`` SELECT (and ``from_row``).
_RUN_COLS = (
    "id, session_id, agent, source, status, error, started_at, finished_at, "
    "usage_json, waiting_for, error_code, model"
)

# A run record no chat holds is one of two kinds. A schedule's fire that
# started no run never had a chat, and spent nothing. A deleted chat's record
# (``ChatStore.delete``) kept its usage and nothing of the chat. A delete does
# not wait forever for a run to wind down, and no write that run makes later
# may put the chat's text back: ``start_run``, ``finish_run`` and
# ``unclaim_waiting`` name ``_HAS_CHAT``; the other writes go by a status
# (``waiting``, ``interrupted``, ``running``) the delete left on no such record.
_HAS_CHAT = "chat_runs.session_id IS NOT NULL"
_NEVER_RAN = "session_id IS NULL AND usage_json IS NULL"


_META_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_sessions (
    id TEXT PRIMARY KEY,
    title TEXT,
    agent TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    active_run_id TEXT,
    pinned INTEGER NOT NULL DEFAULT 0,
    parent_id TEXT,
    active_context_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_updated
    ON chat_sessions(updated_at DESC);
CREATE TABLE IF NOT EXISTS chat_schedules (
    id TEXT PRIMARY KEY,
    agent TEXT,
    input TEXT NOT NULL,
    session_id TEXT,
    trigger_kind TEXT NOT NULL,
    trigger_expr TEXT NOT NULL,
    next_fire REAL NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    last_session_id TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    until TEXT,
    max_fires INTEGER,
    expires_at REAL,
    fire_count INTEGER NOT NULL DEFAULT 0,
    finished_reason TEXT,
    context_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_chat_schedules_due
    ON chat_schedules(active, next_fire);
CREATE TABLE IF NOT EXISTS chat_runs (
    id TEXT PRIMARY KEY,
    session_id TEXT,
    agent TEXT,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT,
    started_at REAL NOT NULL,
    finished_at REAL,
    usage_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_chat_runs_session
    ON chat_runs(session_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_chat_runs_source
    ON chat_runs(source, started_at DESC);
CREATE TABLE IF NOT EXISTS chat_ui_data (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    payload BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_ui_data_session
    ON chat_ui_data(session_id);
CREATE TABLE IF NOT EXISTS chat_grants (
    session_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    context TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (session_id, scope, context)
);
"""

# ``chat_grants`` as a migration step too: the version-0 schema above runs only
# on a fresh database, an existing one reaches the table through here.
_GRANTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_grants (
    session_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    context TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (session_id, scope, context)
)
"""

# Columns added after their table first shipped, before the chat tables were
# versioned, as (table, column definition). Frozen: ``_META_SCHEMA`` declares
# them all, and a later change is a step in ``_MIGRATIONS``.
_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("chat_sessions", "pinned INTEGER NOT NULL DEFAULT 0"),
    # Subagent child sessions (0.9.17): a task session points at the chat that
    # spawned it, so the UI can group tasks out of the list.
    ("chat_sessions", "parent_id TEXT"),
    # Schedule stop conditions (0.8.34).
    ("chat_schedules", "until TEXT"),
    ("chat_schedules", "max_fires INTEGER"),
    ("chat_schedules", "expires_at REAL"),
    ("chat_schedules", "fire_count INTEGER NOT NULL DEFAULT 0"),
    ("chat_schedules", "finished_reason TEXT"),
    # The page's client context for run_deps= (0.9.95): the in-flight run's
    # (beside its pointer, cleared with it) and a schedule's (for its fires).
    ("chat_sessions", "active_context_json TEXT"),
    ("chat_schedules", "context_json TEXT"),
)

# Indexes over an added column. They can't live in ``_META_SCHEMA``: that
# script also runs against an older database, before its columns exist.
_ADDED_INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_chat_sessions_pinned "
    "ON chat_sessions(pinned DESC, updated_at DESC)",
)


def _reconcile_unversioned(conn: sqlite3.Connection) -> None:
    """Version 1: bring a database from before versioning up to ``_META_SCHEMA``.

    Such a database may stop anywhere in :data:`_ADDED_COLUMNS`, so a column is
    added only where it is missing; a fresh database already has them all.
    """
    for table, column_def in _ADDED_COLUMNS:
        present = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column_def.split(" ", 1)[0] not in present:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column_def}")
    for statement in _ADDED_INDEXES:
        conn.execute(statement)


def _fork_origin(conn: sqlite3.Connection) -> None:
    """Version 2: forks (#306).

    * ``origin_*`` — where a chat came from (a fork of another chat), kept
      apart from ``parent_id``: ownership cascades on delete, provenance never.
    * ``chat_ui_data`` keyed by ``(session_id, id)``, so a fork copies its
      source's rows verbatim and the refs in the copied transcript resolve.
    * The ``parent_id`` index that waited for a migration of its own (#299).
    """
    for column in ("origin_kind", "origin_session_id", "origin_ref"):
        conn.execute(f"ALTER TABLE chat_sessions ADD COLUMN {column} TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_sessions_origin "
        "ON chat_sessions(origin_session_id, origin_ref)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_sessions_parent "
        "ON chat_sessions(parent_id)"
    )
    # SQLite can't change a primary key in place: rebuild the table. The
    # composite key's leading column also serves per-session lookups, so the
    # old session index goes with the old table.
    conn.execute(
        "CREATE TABLE chat_ui_data_v2 ("
        "session_id TEXT NOT NULL, id TEXT NOT NULL, created_at REAL NOT NULL, "
        "payload BLOB NOT NULL, PRIMARY KEY (session_id, id))"
    )
    conn.execute(
        "INSERT INTO chat_ui_data_v2 (session_id, id, created_at, payload) "
        "SELECT session_id, id, created_at, payload FROM chat_ui_data"
    )
    conn.execute("DROP TABLE chat_ui_data")
    conn.execute("ALTER TABLE chat_ui_data_v2 RENAME TO chat_ui_data")


def _active_record(conn: sqlite3.Connection) -> None:
    """Version 3: ``active_record_id`` — the run record an interrupted run's
    checkpoint belongs to. Each auto-chained leg checkpoints under a fresh id,
    so a leg past the first can't name its run's record by itself (#308)."""
    conn.execute("ALTER TABLE chat_sessions ADD COLUMN active_record_id TEXT")


# Changes to the chat tables since ``_META_SCHEMA``, in order (see
# ``SQLiteStore``). Append a step; never edit one that has shipped.
def _grants(conn: sqlite3.Connection) -> None:
    """Remembered approvals (0.9.135): one row per (chat, scope, context)."""
    conn.execute(_GRANTS_SCHEMA)


def _workspace_binding(conn: sqlite3.Connection) -> None:
    """Per-chat workspace binding (0.9.147): the root a chat was created in
    and its permission mode, plus the mode a schedule's fires run with."""
    for table, column in (
        ("chat_sessions", "workspace_root"),
        ("chat_sessions", "workspace_mode"),
        ("chat_schedules", "workspace_mode"),
    ):
        # Add-if-missing, so a step re-run over a database that has them
        # (a hand-rewound version) is harmless.
        present = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in present:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")


def _workspace_mode_rev(conn: sqlite3.Connection) -> None:
    """A chat's mode revision (0.9.147): bumped by each switch, so a client
    orders reports of the mode by it rather than by arrival."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(chat_sessions)")}
    if "workspace_mode_rev" not in present:
        conn.execute(
            "ALTER TABLE chat_sessions "
            "ADD COLUMN workspace_mode_rev INTEGER NOT NULL DEFAULT 0"
        )


def _workspace_list(conn: sqlite3.Connection) -> None:
    """Multiple workspaces (0.9.148): the directory a schedule's fresh chats
    work in, and the list of directories the page offers new chats."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(chat_schedules)")}
    if "workspace_root" not in present:
        conn.execute("ALTER TABLE chat_schedules ADD COLUMN workspace_root TEXT")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chat_workspaces ("
        "id TEXT PRIMARY KEY, root TEXT NOT NULL UNIQUE, name TEXT NOT NULL, "
        "last_used_at REAL NOT NULL)"
    )


def _archived(conn: sqlite3.Connection) -> None:
    """Archived chats (0.9.158): kept, out of the default list."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(chat_sessions)")}
    if "archived" not in present:
        conn.execute(
            "ALTER TABLE chat_sessions ADD COLUMN archived INTEGER NOT NULL DEFAULT 0"
        )


def _schedule_name(conn: sqlite3.Connection) -> None:
    """A schedule's own name (0.9.200); NULL reads as its input's first line."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(chat_schedules)")}
    if "name" not in present:
        conn.execute("ALTER TABLE chat_schedules ADD COLUMN name TEXT")


def _chat_model(conn: sqlite3.Connection) -> None:
    """A chat's own model (0.9.213); NULL follows the server's default."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(chat_sessions)")}
    if "model" not in present:
        conn.execute("ALTER TABLE chat_sessions ADD COLUMN model TEXT")


def _run_waiting(conn: sqlite3.Connection) -> None:
    """Suspended runs (0.9.231): what a run stopped to wait for — the approval
    it asked, the messages it had not read yet — beside its ``waiting`` status."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(chat_runs)")}
    if "waiting_for" not in present:
        conn.execute("ALTER TABLE chat_runs ADD COLUMN waiting_for TEXT")
    # GET /api/runs lists them on every refresh; the table keeps every run.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_runs_waiting "
        "ON chat_runs(started_at) WHERE status = 'waiting'"
    )


def _attachments_id(conn: sqlite3.Connection) -> None:
    """Chat-owned attachments (0.9.239): the folder a chat's attachments live
    in, shared by its forks and tasks; NULL (a chat from before) reads as the
    chat's own id."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(chat_sessions)")}
    if "attachments_id" not in present:
        conn.execute("ALTER TABLE chat_sessions ADD COLUMN attachments_id TEXT")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_chat_sessions_attachments "
        "ON chat_sessions(attachments_id)"
    )


def _run_limits(conn: sqlite3.Connection) -> None:
    """A task's own run limits (0.9.289): the ``Subagents`` plugin's
    ``max_turns`` and budget, as JSON; NULL runs on the server's."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(chat_sessions)")}
    if "run_limits" not in present:
        conn.execute("ALTER TABLE chat_sessions ADD COLUMN run_limits TEXT")


def _run_error_code(conn: sqlite3.Connection) -> None:
    """A run's error code (0.9.309): the ``RunErrorCode`` its ``run_failed``
    frame carried, beside the text — a reopened chat says a failure as the live
    page did."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(chat_runs)")}
    if "error_code" not in present:
        conn.execute("ALTER TABLE chat_runs ADD COLUMN error_code TEXT")


def _run_model(conn: sqlite3.Connection) -> None:
    """A run's model (0.9.453): the name of the model its latest leg ran on;
    NULL for a run from before."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(chat_runs)")}
    if "model" not in present:
        conn.execute("ALTER TABLE chat_runs ADD COLUMN model TEXT")


def _background_cleared(conn: sqlite3.Connection) -> None:
    """Clear finished (0.9.362): the ended tasks and commands the Background
    tab hides, a JSON list of their marks; NULL hides nothing."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(chat_sessions)")}
    if "background_cleared" not in present:
        conn.execute("ALTER TABLE chat_sessions ADD COLUMN background_cleared TEXT")


def _approval_outcomes(conn: sqlite3.Connection) -> None:
    """Approval outcomes (#349): how each asked call was settled, one row per
    (chat, call id), so a reopened chat badges the call as the live page did.
    ``scopes`` is a JSON list."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chat_approvals ("
        "session_id TEXT NOT NULL, call_id TEXT NOT NULL, name TEXT NOT NULL, "
        "arguments TEXT, outcome TEXT NOT NULL, cause TEXT, reason TEXT NOT NULL, "
        "scopes TEXT NOT NULL, decided_at REAL NOT NULL, "
        "PRIMARY KEY (session_id, call_id))"
    )


_MIGRATIONS: tuple[Migration, ...] = (
    _reconcile_unversioned,
    _fork_origin,
    _active_record,
    _grants,
    _workspace_binding,
    _workspace_mode_rev,
    _workspace_list,
    _archived,
    _schedule_name,
    _chat_model,
    _run_waiting,
    _attachments_id,
    _run_limits,
    _run_error_code,
    _background_cleared,
    _approval_outcomes,
    _run_model,
)

# What may name an attachment folder: the hex of a minted chat id. A
# client-chosen ``session_id`` is any string, and this one becomes a path.
ATTACHMENTS_ID = re.compile(r"[0-9a-f]{32}")

# A folder no chat claims is a draft that was never sent (or a delete that
# could not finish): kept this long, so a draft still being written survives.
_UNCLAIMED_AGE = 24 * 3600


# A folder a store made says whose it is: one file inside, holding a digest of
# the store's database path. Databases side by side (``.lovia/<agent>.db``)
# share the roots, and each removes only folders its chats claim or it made —
# one from before 0.9.287 says nothing, and is left where no chat claims it.
OWNER_FILE = ".lovia-owner"


def _owner_tag(meta_path: str | Path) -> str:
    if str(meta_path) == ":memory:":
        return uuid.uuid4().hex
    path = str(Path(meta_path).resolve())
    return hashlib.sha256(path.encode("utf-8")).hexdigest()[:32]


def _marked(folder: Path, owner: str) -> bool:
    try:
        return (folder / OWNER_FILE).read_text(encoding="utf-8") == owner
    except (OSError, ValueError):  # none, unreadable, not text
        return False


def _remove_folders(root: Path, names: Sequence[str], owner: str) -> None:
    """Best-effort: a file held open (Windows) leaves its folder for the
    next sweep, never fails the delete that freed it — marked again as
    ``owner``'s, for the mark may have gone first."""
    for name in names:
        folder = root / name
        shutil.rmtree(folder, ignore_errors=True)
        with contextlib.suppress(OSError):
            if folder.is_dir() and not folder.is_symlink():
                (folder / OWNER_FILE).write_text(owner, encoding="utf-8")


def _folder_names(root: Path) -> list[str]:
    """Every chat's folder under ``root`` — only those: a deployer's
    ``attachments_dir`` may hold more."""
    try:
        return [p.name for p in root.iterdir() if ATTACHMENTS_ID.fullmatch(p.name)]
    except OSError:  # nothing there yet, or a root we can't read
        return []


class RunLimits(NamedTuple):
    """A chat's own run limits (:meth:`ChatStore.run_limits`); ``None``
    runs on the server's."""

    max_turns: int | None
    budget: RunBudget | None


class LatestRun(NamedTuple):
    """How a chat's most recent run stands (see :class:`RunRow`)."""

    status: str
    started_at: float
    finished_at: float | None
    error: str | None
    error_code: str | None = None
    id: str = ""
    source: str = ""

    @property
    def seconds(self) -> float | None:
        """How long it took, once over: a ``waiting`` run has a finish time,
        and resumes."""
        if self.finished_at is None or self.status in ("running", "waiting"):
            return None
        return self.finished_at - self.started_at


@dataclass(frozen=True)
class ChatMeta:
    """One row of the chat metadata table."""

    id: str
    title: str | None
    agent: str | None
    created_at: float
    updated_at: float
    pinned: bool = False
    parent_id: str | None = None
    """Set on a subagent task session: the chat that spawned it. The UI
    groups such sessions under a Tasks section instead of the chat list."""
    origin_kind: str | None = None
    """Where the chat came from — ``"fork"`` (a copy), ``"spawn"`` (started
    by the source chat's agent) or ``"schedule"`` (created by a schedule's
    fire) — or None. Provenance only: unlike ``parent_id`` it never cascades
    a delete, and the source may be gone."""
    origin_session_id: str | None = None
    origin_ref: str | None = None
    """For a fork: the source's user message the fork was cut before (None
    for a whole-chat copy). For a schedule's chat: the schedule's id. For a
    task: its ``spawn_id``, which the ``spawn_subagent`` result names."""
    workspace_root: str | None = None
    """The resolved workspace root the chat was created in; None for a chat
    from before 0.9.147 (not associated yet) or an agent without one."""
    workspace_mode: str | None = None
    """The chat's permission mode (``readonly`` / ``coding`` / ``trusted``),
    or None to run on the served agent's own workspace."""
    workspace_mode_rev: int = 0
    """Bumped by every :meth:`ChatStore.set_workspace_mode`: orders the
    reports of a chat's mode a client gets from different sources."""
    archived: bool = False
    """Put away by the user: kept whole, but left out of :meth:`ChatStore.list`
    unless asked for. A search still finds it."""
    model: str | None = None
    """The model this chat picked — the serving layer's name for one (a
    ``config.json`` model id under ``default_app``) — or None to run on the
    server's default, whatever that is at the time."""
    background_cleared: tuple[str, ...] = ()
    """Clear finished: the marks of the chat's ended tasks and commands the
    Background tab hides (the page's to make and read). Hidden only —
    nothing is deleted."""
    snippet: str | None = None
    """Not stored: set on a :meth:`ChatStore.search` result found by what
    was said in the chat rather than by its title — a piece of that text."""
    entry: tuple[str, int] | None = None
    """Not stored: set with :attr:`snippet` — the entry the text is in, as
    its run's id and its place in that run's entries."""

    @classmethod
    def from_row(cls, row: Any) -> "ChatMeta":
        """Build from a ``_META_COLS`` row."""
        return cls(
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            bool(row[5]),
            row[6],
            row[7],
            row[8],
            row[9],
            row[10],
            row[11],
            row[12] or 0,
            bool(row[13]),
            row[14],
            tuple(json.loads(row[15])) if row[15] else (),
        )

    def to_dict(self) -> JsonObject:
        return {
            "id": self.id,
            "title": self.title,
            "agent": self.agent,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "pinned": self.pinned,
            "parent_id": self.parent_id,
            "origin_kind": self.origin_kind,
            "origin_session_id": self.origin_session_id,
            "origin_ref": self.origin_ref,
            "workspace_root": self.workspace_root,
            "workspace_mode": self.workspace_mode,
            "workspace_mode_rev": self.workspace_mode_rev,
            "archived": self.archived,
            "model": self.model,
            "background_cleared": list(self.background_cleared),
        }


@dataclass(frozen=True)
class GrantRow:
    """One remembered approval: "always allow ``scope`` in this chat".

    ``scope`` is the verdict's grant key (``shell:git push``,
    ``read:~/notes``); ``context`` identifies the agent and workspace root the
    approval was given under (:func:`grant_context`), so a chat rebound to
    another workspace does not reuse it. Rows are per chat: new chats and
    subagent task sessions start with none.
    """

    session_id: str
    scope: str
    context: str
    created_at: float

    @classmethod
    def from_row(cls, row: Any) -> "GrantRow":
        return cls(row[0], row[1], row[2], row[3])

    def to_dict(self) -> JsonObject:
        return {
            "session_id": self.session_id,
            "scope": self.scope,
            "context": self.context,
            "created_at": self.created_at,
        }


#: How a call's approval was settled, as its tool row's badge says it:
#: decided (``approve``, ``deny``, ``cancel`` by a stop, ``superseded`` by send
#: now: a new message came first) or answered by remembered approvals before
#: anyone saw it (``auto``).
ApprovalOutcome = Literal["approve", "deny", "cancel", "superseded", "auto"]


@dataclass(frozen=True)
class ApprovalRow:
    """How the call ``call_id`` of a chat was settled (``chat_approvals``):
    what a reopened chat needs to badge its tool row as the live page did.
    Display only — the model sees the call's result, never this.

    ``cause`` is the ``approval_resolved`` frame's (None for ``auto``);
    ``reason`` a person's reason for a denial; ``scopes`` the request's own.
    ``arguments`` (the call's JSON text) tells apart calls under a reused id;
    kept only up to :data:`APPROVAL_ARGS_KEPT` bytes, else None.
    """

    call_id: str
    name: str
    arguments: str | None
    outcome: ApprovalOutcome
    cause: Literal["user", "cancel", "policy", "reviewer"] | None
    reason: str
    scopes: tuple[str, ...]
    decided_at: float

    @classmethod
    def from_row(cls, row: Any) -> "ApprovalRow":
        return cls(
            row[0],
            row[1],
            row[2],
            row[3],
            row[4],
            row[5],
            tuple(json.loads(row[6])),
            row[7],
        )


APPROVAL_ARGS_KEPT = 4096


@dataclass(frozen=True)
class WorkspaceRow:
    """One directory of the page's workspace list (``chat_workspaces``) —
    interface state, not a permission: what may be opened is the server's
    ``WorkspaceSwitch.roots``."""

    id: str
    root: str
    name: str
    last_used_at: float


def grant_context(
    agent: str | None, root: str | Path | None, host: str | None = None
) -> str:
    """The unambiguous key for *where* an approval was given: agent name and
    resolved workspace root, JSON-encoded (an agent name may contain any
    character, so no delimiter would be safe).

    ``host`` names a remote host the root is on. Its root is then a path over
    there — taken as given, never resolved against this machine — and the
    host is part of the key: ``/srv/app`` on one box is not ``/srv/app`` on
    another, nor the local directory of that name.
    """
    if host is not None:
        return json.dumps([agent, str(root) if root else None, host])
    resolved = Path(root).expanduser().resolve().as_posix() if root else None
    return json.dumps([agent, resolved])


@dataclass(frozen=True)
class ScheduleRow:
    """One row of the ``chat_schedules`` table (a scheduled background run)."""

    id: str
    agent: str | None
    input: str
    session_id: str | None  # NULL → a fresh session per fire
    trigger_kind: str  # "cron" | "every" | "at"
    trigger_expr: str  # cron string | interval seconds | epoch timestamp
    next_fire: float
    active: bool
    last_session_id: str | None  # session of the last fire (overlap check)
    created_at: float
    updated_at: float
    # Stop condition, evaluated by each fired run itself (see scheduler.fire_input).
    until: str | None = None
    # Safety nets, enforced deterministically by the scheduler. ``fire_count``
    # counts fire *attempts* (skipped slots included) — a bounded lifetime even
    # when fires never deliver, not an exact delivery quota.
    max_fires: int | None = None
    expires_at: float | None = None
    fire_count: int = 0
    # Why the scheduler/agent deactivated it; NULL on a plain user pause, so
    # ``active=0 AND finished_reason IS NOT NULL`` reads as "done".
    finished_reason: str | None = None
    # The client context its fires run with (create_app(run_deps=...)): the
    # page's, when the schedule was made — a schedule is a deferred message.
    context: JsonObject | None = None
    # The permission mode its fires run with: the chat's that made it, so a
    # schedule set up from a read-only chat can't run its fresh chats wider.
    workspace_mode: str | None = None
    # The directory its fresh chats work in: likewise the chat's that made
    # it (None: the agent's own).
    workspace_root: str | None = None
    name: str | None = None

    @classmethod
    def from_row(cls, row: Any) -> "ScheduleRow":
        return cls(
            id=row[0],
            agent=row[1],
            input=row[2],
            session_id=row[3],
            trigger_kind=row[4],
            trigger_expr=row[5],
            next_fire=row[6],
            active=bool(row[7]),
            last_session_id=row[8],
            created_at=row[9],
            updated_at=row[10],
            until=row[11],
            max_fires=row[12],
            expires_at=row[13],
            fire_count=row[14],
            finished_reason=row[15],
            context=json.loads(row[16]) if row[16] else None,
            workspace_mode=row[17],
            workspace_root=row[18],
            name=row[19],
        )

    def to_dict(self) -> JsonObject:
        return {
            "id": self.id,
            "agent": self.agent,
            "input": self.input,
            "session_id": self.session_id,
            "trigger_kind": self.trigger_kind,
            "trigger_expr": self.trigger_expr,
            "next_fire": self.next_fire,
            "active": self.active,
            "last_session_id": self.last_session_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "until": self.until,
            "max_fires": self.max_fires,
            "expires_at": self.expires_at,
            "fire_count": self.fire_count,
            "finished_reason": self.finished_reason,
            "context": self.context,
            "workspace_mode": self.workspace_mode,
            "workspace_root": self.workspace_root,
            "name": self.name,
        }


@dataclass(frozen=True)
class RunRow:
    """One row of the ``chat_runs`` table — the durable record of a
    supervised run (its *outcome*; the transcript itself lives in the session
    store, e.g. ``session_runs``).

    ``id`` is the run's checkpoint run_id when checkpointing is on (so a
    resumed run finalizes the same row), else a minted uuid. ``source`` names
    what started the run: ``"user"`` or ``"schedule:<id>"`` — a plain string,
    so new starters need no schema change. ``status`` extends the core
    :data:`~lovia.checkpointer.RunStatus` vocabulary with ``"cancelled"``
    (a user-requested stop, distinct from a failure) and ``"waiting"`` (a
    run suspended on an approval nobody answered in time).
    """

    id: str
    # NULL → the run never reached a session (bad fire), or its chat was
    # deleted: the record then keeps what was spent and nothing of the chat.
    session_id: str | None
    agent: str | None
    source: str
    # "running" | "completed" | "failed" | "cancelled" | "interrupted" |
    # "waiting", or "skipped": a schedule's fire that started nothing.
    status: str
    error: str | None
    started_at: float
    finished_at: float | None
    # The sse.usage_dict shape: token totals, cache counts, and (when known)
    # last_input_tokens — the final call's prompt size.
    usage: JsonObject | None
    # A ``waiting`` run's ``{"request": <approval_required frame>, "queued":
    # [<user entry>, ...]}``: the card it waits on and the messages it had not
    # read yet. None for any other status.
    waiting_for: JsonObject | None = None
    # ``error``'s ``RunErrorCode`` (lovia/web/errors.py), when an exception
    # ended the run.
    error_code: str | None = None
    # The name of the model the run's latest leg ran on: a run continued
    # after a model switch reads as the new model's, whole.
    model: str | None = None

    @classmethod
    def from_row(cls, row: Any) -> "RunRow":
        return cls(
            id=row[0],
            session_id=row[1],
            agent=row[2],
            source=row[3],
            status=row[4],
            error=row[5],
            started_at=row[6],
            finished_at=row[7],
            usage=json.loads(row[8]) if row[8] else None,
            waiting_for=json.loads(row[9]) if row[9] else None,
            error_code=row[10],
            model=row[11],
        )

    def to_dict(self) -> JsonObject:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "agent": self.agent,
            "source": self.source,
            "status": self.status,
            "error": self.error,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "usage": self.usage,
        }


class ChatStore:
    """Session transcripts + chat metadata.

    Construction:

    * ``ChatStore.sqlite("./lovia.db")`` — persistent, single file (both
      transcripts and metadata in one DB).
    * ``ChatStore(InMemorySession(), meta_path=":memory:")`` — tests.
    * ``ChatStore(my_session, meta_path="…")`` — keep your custom session
      backend; we still get metadata.

    Composer attachments live beside the metadata, in ``attachments/`` next
    to ``meta_path`` (a temporary folder for ``:memory:``) — pass
    ``attachments_dir`` to put them elsewhere. One folder per
    ``attachments_id``, which a chat's forks and tasks share with it; the
    store deletes the folder with the last chat that uses it. The records of
    finished background commands sit there the same way, in
    ``process-logs/`` (``process_logs_dir``): one folder per chat, gone with
    it. They are a cache: that directory may be deleted at any time. Stores
    may share both roots: each removes only the folders its chats claim or
    it made (:data:`OWNER_FILE`).
    """

    def __init__(
        self,
        session: Session,
        *,
        meta_path: str | Path,
        checkpointer: Checkpointer | None = None,
        wal: bool = False,
        attachments_dir: str | Path | None = None,
        process_logs_dir: str | Path | None = None,
    ) -> None:
        self.session = session

        def _beside(given: str | Path | None, name: str) -> Path | None:
            if given is not None:
                return Path(given)
            if str(meta_path) == ":memory:":
                return None  # a temporary folder, made on first use
            return Path(meta_path).parent / name

        self._attachments = _beside(attachments_dir, "attachments")
        self._process_logs = _beside(process_logs_dir, "process-logs")
        #: The metadata database's file; None for ``:memory:``.
        self.path: Path | None = (
            None if str(meta_path) == ":memory:" else Path(meta_path)
        )
        self._owner = _owner_tag(meta_path)
        # ``wal`` covers only the metadata store owned here; a caller-supplied
        # Session/Checkpointer configures its own (see ChatStore.sqlite, which
        # sets all three consistently).
        self._meta = SQLiteStore(
            str(meta_path), _META_SCHEMA, name="chat", migrations=_MIGRATIONS, wal=wal
        )
        self.checkpointer: Checkpointer | None = checkpointer
        # Migrate now rather than on the first request, so a database this
        # lovia can't open fails the server at startup.
        with self._meta._conn():
            pass

    # ---- attachments ----------------------------------------------------

    @property
    def attachments_dir(self) -> Path:
        """The root every chat's attachment folder sits under (created by the
        first upload, not here)."""
        if self._attachments is None:
            self._attachments = self._volatile("lovia-attachments-")
        return self._attachments

    def _volatile(self, prefix: str) -> Path:
        path = Path(tempfile.mkdtemp(prefix=prefix))
        # Volatile like the rest of the store: gone with it.
        weakref.finalize(self, shutil.rmtree, path, True)
        return path

    async def make_folder(self, folder: Path) -> None:
        """Create ``folder``, one of this store's attachment or record
        folders, as this store's; one already there stays as it is."""

        def _make() -> None:
            try:
                folder.mkdir(mode=0o700, parents=True)
            except FileExistsError:
                return
            try:
                (folder / OWNER_FILE).write_text(self._owner, encoding="utf-8")
            except OSError:
                folder.rmdir()  # unmarked, no sweep would take it: try again
                raise

        await asyncio.to_thread(_make)

    def _own_folders(self, root: Path, claimed: set[str]) -> list[str]:
        """The folders under ``root`` that are this store's: claimed by its
        chats, or made by it. Blocking."""
        return [
            name
            for name in _folder_names(root)
            if name in claimed or _marked(root / name, self._owner)
        ]

    async def attachment_folder(self, session_id: str) -> Path | None:
        """Where ``session_id``'s attachments live: its ``attachments_id``'s
        folder — a fork's and a task's are their source's — or, for a chat
        not created yet (a draft), its own id's. None for an id that can't
        name a folder (:data:`ATTACHMENTS_ID`)."""
        owner = await self._read_one(
            "SELECT COALESCE(attachments_id, id) FROM chat_sessions WHERE id = ?",
            (session_id,),
            lambda row: cast(str, row[0]),
        )
        owner = owner or session_id
        if not ATTACHMENTS_ID.fullmatch(owner):
            return None
        return self.attachments_dir / owner

    async def sweep_attachments(self, *, max_age: float = _UNCLAIMED_AGE) -> None:
        """Remove the attachment folders this store made that no chat claims,
        once older than ``max_age`` seconds: drafts never sent, and folders a
        delete could not remove (a file held open on Windows).

        The claims are read once to pick candidates, so each candidate is
        asked again right before it goes: a draft sent meanwhile has a chat
        by then, or — sent but not yet created — a fresh mtime, since a send
        touches the folder first (:func:`~lovia.web.attachments.user_content`).
        """
        if self._attachments is not None:
            await self._sweep_unclaimed(
                self._attachments,
                max_age,
                claims="SELECT DISTINCT COALESCE(attachments_id, id) FROM chat_sessions",
                claim="SELECT 1 FROM chat_sessions "
                "WHERE ? IN (attachments_id, id) LIMIT 1",
            )

    # ---- records of finished background commands -------------------------

    def process_log_folder(self, session_id: str) -> Path | None:
        """Where ``session_id``'s process records live; None for an id that
        can't name a folder (:data:`ATTACHMENTS_ID`)."""
        if not ATTACHMENTS_ID.fullmatch(session_id):
            return None
        if self._process_logs is None:
            self._process_logs = self._volatile("lovia-process-logs-")
        return self._process_logs / session_id

    async def sweep_process_logs(
        self, *, max_age: float = _UNCLAIMED_AGE, max_bytes: int | None = None
    ) -> None:
        """Remove the record folders of this store's chats that are gone, once
        older than ``max_age`` seconds, then the oldest records of its chats
        until the rest fit in ``max_bytes`` (default
        :func:`~lovia.web.process_logs.max_total_bytes`)."""
        root = self._process_logs
        if root is None:
            return
        claimed = await self._sweep_unclaimed(
            root,
            max_age,
            claims="SELECT id FROM chat_sessions",
            claim="SELECT 1 FROM chat_sessions WHERE id = ?",
        )

        def _trim() -> None:
            trim_total(
                [root / name for name in self._own_folders(root, claimed)],
                max_total_bytes() if max_bytes is None else max_bytes,
            )

        await asyncio.to_thread(_trim)

    async def _sweep_unclaimed(
        self, root: Path, max_age: float, *, claims: str, claim: str
    ) -> set[str]:
        """Remove the folders under ``root`` this store made that no chat
        claims, once older than ``max_age`` seconds; return the claimed names.
        ``claims`` selects every name a chat claims, ``claim`` asks for one."""
        claimed = set(await self._read_all(claims, (), lambda row: cast(str, row[0])))
        cutoff = time.time() - max_age

        def _stale(entry: Path) -> bool:
            try:
                return (
                    not entry.is_symlink()
                    and entry.is_dir()
                    and entry.stat().st_mtime < cutoff
                )
            except OSError:
                return False

        def _candidates() -> list[str]:
            return [
                name
                for name in _folder_names(root)
                if name not in claimed
                and _stale(root / name)
                and _marked(root / name, self._owner)
            ]

        for name in await asyncio.to_thread(_candidates):
            still = await self._read_one(claim, (name,), lambda row: True)
            if still is None and await asyncio.to_thread(_stale, root / name):
                await asyncio.to_thread(_remove_folders, root, [name], self._owner)
        return claimed

    # ---- low-level helpers ----------------------------------------------
    # One transaction/read dance, shared by every metadata method.

    async def _write(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        def _impl() -> None:
            with self._meta._tx() as conn:
                conn.execute(sql, params)

        await self._meta._run(_impl)

    async def _read_one(
        self, sql: str, params: tuple[Any, ...], map_row: Callable[[Any], _T]
    ) -> _T | None:
        def _impl() -> _T | None:
            with self._meta._conn() as conn:
                row = conn.execute(sql, params).fetchone()
                return map_row(row) if row is not None else None

        return await self._meta._run(_impl)

    async def _read_all(
        self, sql: str, params: tuple[Any, ...], map_row: Callable[[Any], _T]
    ) -> list[_T]:
        def _impl() -> list[_T]:
            with self._meta._conn() as conn:
                rows = conn.execute(sql, params).fetchall()
                return [map_row(r) for r in rows]

        return await self._meta._run(_impl)

    # ---- factories ------------------------------------------------------

    @classmethod
    def sqlite(cls, path: str | Path, *, wal: bool = True) -> "ChatStore":
        """Persistent store: transcripts, metadata, and checkpoints in one file.

        Three stores share that file, each with its own asyncio lock, so only
        the database sees them collide — and they collide constantly: the
        checkpointer writes after every model message and every tool result,
        once per running agent, while the UI, the scheduler and the run
        supervisor read. WAL is therefore on by default here: a rollback
        journal makes those readers wait for the writer, which on the serving
        shape (five agents writing, one reader) measured ~6x the median read
        latency and a third of the read throughput.

        The mode is a property of the file, so an existing database migrates
        on first open. Its ``-wal`` and ``-shm`` companions exist only while a
        connection is open — every call here opens and closes its own, and the
        last close folds the WAL back in — so a stopped server still leaves one
        file. Pass ``wal=False`` for a filesystem that cannot host those two;
        SQLite also declines WAL on its own there, with a warning, so this is
        belt-and-braces rather than a requirement.
        """
        # The default path nests under ./.lovia, and sqlite3.connect cannot
        # create parent directories.
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        return cls(
            SQLiteSession(path, wal=wal),
            meta_path=path,
            checkpointer=SQLiteCheckpointer(path, wal=wal),
            wal=wal,
        )

    @classmethod
    def in_memory(cls) -> "ChatStore":
        """Volatile store for tests and one-off demos."""
        return cls(
            InMemorySession(),
            meta_path=":memory:",
            checkpointer=InMemoryCheckpointer(),
        )

    # ---- metadata -------------------------------------------------------

    async def upsert(
        self,
        session_id: str,
        *,
        agent: str | None = None,
        title: str | None = None,
        parent_id: str | None = None,
        spawned_from: str | None = None,
        scheduled_by: str | None = None,
        spawn_id: str | None = None,
        workspace_root: str | None = None,
        workspace_mode: str | None = None,
        model: str | None = None,
        max_turns: int | None = None,
        budget: RunBudget | None = None,
        unarchive: bool = False,
    ) -> bool:
        """Insert a row if missing, otherwise bump ``updated_at``.

        ``unarchive`` brings an archived chat back to the list — for a
        message the user sends it, not for a run nobody is watching. Returns
        whether it did: the chat was archived until this write (and so was
        not pinned, nor is it now).

        ``title`` is applied only on insert (a provisional title for a brand-new
        session); on conflict the existing title is left untouched so a
        background-generated title is never clobbered. ``parent_id`` likewise
        sticks from the insert — a session's task-ness never changes later —
        and so does ``spawned_from``, the chat whose agent started this one
        (``origin_kind = "spawn"``), and ``scheduled_by``, the schedule whose
        fire created it (``origin_kind = "schedule"``), and a task's
        ``spawn_id`` (:class:`~lovia.plugins.subagents.ChildSpec`). The workspace binding
        too is set on insert only — :meth:`set_workspace_mode` is the one way
        to change it — and so is ``model`` (:meth:`set_model`), and the
        attachment folder: the chat's own, a task's parent's. ``max_turns``
        and ``budget`` are a task's own limits (:meth:`run_limits`), fixed
        at insert as well.
        """
        now = time.time()
        kind = "spawn" if spawned_from else "schedule" if scheduled_by else None
        limits: JsonObject = {}
        if max_turns is not None:
            limits["max_turns"] = max_turns
        if budget is not None:
            limits["budget"] = {
                f.name: getattr(budget, f.name)
                # The base class's own limits: what run_limits() rebuilds.
                for f in fields(RunBudget)
                if f.init and getattr(budget, f.name) is not None
            }
        sql = """
            INSERT INTO chat_sessions (id, title, agent, created_at, updated_at,
                                       parent_id, origin_kind, origin_session_id,
                                       origin_ref, workspace_root, workspace_mode,
                                       model, run_limits, attachments_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(
                (SELECT COALESCE(attachments_id, id) FROM chat_sessions
                 WHERE id = ?), ?))
            ON CONFLICT(id) DO UPDATE SET
                updated_at = excluded.updated_at,
                agent = COALESCE(chat_sessions.agent, excluded.agent),
                archived = CASE WHEN ? THEN 0 ELSE chat_sessions.archived END
            """
        params = (
            session_id,
            (title.strip()[:120] if title else None),
            agent,
            now,
            now,
            parent_id,
            kind,
            spawned_from,
            scheduled_by or spawn_id,
            workspace_root,
            workspace_mode,
            model,
            json.dumps(limits) if limits else None,
            # A task reads its chat's attachments: the parent's folder.
            parent_id,
            parent_id or session_id,
            unarchive,
        )

        def _impl() -> bool:
            with self._meta._tx() as conn:
                # Read in the write's transaction: no archive or pin from
                # elsewhere lands between the two.
                row = conn.execute(
                    "SELECT archived FROM chat_sessions WHERE id = ?", (session_id,)
                ).fetchone()
                conn.execute(sql, params)
                return bool(unarchive and row and row[0])

        return bool(await self._meta._run(_impl))

    async def set_title(self, session_id: str, title: str) -> None:
        """Rename a chat; an empty ``title`` leaves it untitled (``NULL``)."""
        await self._write(
            "UPDATE chat_sessions SET title = ? WHERE id = ?",
            (title.strip()[:120] or None, session_id),
        )

    async def set_workspace_mode(self, session_id: str, mode: str | None) -> None:
        """Change a chat's permission mode (``RunSupervisor.retune`` brings a
        live run onto it). Each change bumps ``workspace_mode_rev`` in the
        same statement."""
        await self._write(
            "UPDATE chat_sessions SET workspace_mode = ?, "
            "workspace_mode_rev = workspace_mode_rev + 1 WHERE id = ?",
            (mode, session_id),
        )

    async def set_model(self, session_id: str, model: str | None) -> None:
        """Change the model a chat runs on (None: the server's default); its
        next run uses it."""
        await self._write(
            "UPDATE chat_sessions SET model = ? WHERE id = ?", (model, session_id)
        )

    async def set_background_cleared(
        self, session_id: str, marks: Sequence[str]
    ) -> None:
        """Hide the chat's ended background work with these marks (empty:
        hide nothing). Not a change to the chat: ``updated_at`` stays."""
        await self._write(
            "UPDATE chat_sessions SET background_cleared = ? WHERE id = ?",
            (json.dumps(list(marks)) if marks else None, session_id),
        )

    async def associate(self, session_ids: Sequence[str], root: str) -> Sequence[str]:
        """Bind each chat of ``session_ids`` that has no directory yet (from
        before chats had one) to ``root``; return the ids it bound. A chat's
        directory, once set, never changes."""
        ids = list(dict.fromkeys(session_ids))

        def _impl() -> list[str]:
            bound: list[str] = []
            with self._meta._tx() as conn:
                for sid in ids:
                    cur = conn.execute(
                        "UPDATE chat_sessions SET workspace_root = ? "
                        "WHERE id = ? AND workspace_root IS NULL",
                        (root, sid),
                    )
                    if cur.rowcount:
                        bound.append(sid)
            return bound

        return await self._meta._run(_impl)

    # ---- the workspace list ---------------------------------------------

    async def touch_workspace(self, root: str) -> WorkspaceRow:
        """Add ``root`` to the workspace list, or mark it used now."""
        now = time.time()
        name = Path(root).name or root

        def _impl() -> WorkspaceRow:
            with self._meta._tx() as conn:
                conn.execute(
                    "INSERT INTO chat_workspaces (id, root, name, last_used_at) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(root) DO UPDATE SET "
                    "last_used_at = excluded.last_used_at",
                    (uuid.uuid4().hex, root, name, now),
                )
                row = conn.execute(
                    "SELECT id, root, name, last_used_at FROM chat_workspaces "
                    "WHERE root = ?",
                    (root,),
                ).fetchone()
            return WorkspaceRow(*row)

        return await self._meta._run(_impl)

    async def rename_workspace(self, root: str, name: str) -> WorkspaceRow:
        """Set the display name ``root`` goes by in the workspace list (the
        list gains it if it wasn't there); empty restores the folder's own."""
        name = name.strip() or Path(root).name or root

        def _impl() -> WorkspaceRow:
            with self._meta._tx() as conn:
                conn.execute(
                    "INSERT INTO chat_workspaces (id, root, name, last_used_at) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(root) DO UPDATE SET "
                    "name = excluded.name",
                    (uuid.uuid4().hex, root, name, time.time()),
                )
                row = conn.execute(
                    "SELECT id, root, name, last_used_at FROM chat_workspaces "
                    "WHERE root = ?",
                    (root,),
                ).fetchone()
            return WorkspaceRow(*row)

        return await self._meta._run(_impl)

    async def list_workspaces(self) -> Sequence[WorkspaceRow]:
        """The workspace list, most recently used first."""
        return await self._read_all(
            "SELECT id, root, name, last_used_at FROM chat_workspaces "
            "ORDER BY last_used_at DESC",
            (),
            lambda r: WorkspaceRow(*r),
        )

    async def remove_workspace(self, workspace_id: str) -> bool:
        """Drop an entry from the list (its chats and files stay)."""

        def _impl() -> bool:
            with self._meta._tx() as conn:
                cur = conn.execute(
                    "DELETE FROM chat_workspaces WHERE id = ?", (workspace_id,)
                )
                return bool(cur.rowcount)

        return await self._meta._run(_impl)

    async def set_pinned(self, session_id: str, pinned: bool) -> None:
        """Pin or unpin a session (pinned sessions sort to the top). Pinning
        an archived one brings it back: a chat is never both."""
        await self._write(
            "UPDATE chat_sessions SET pinned = ?, "
            "archived = CASE WHEN ? THEN 0 ELSE archived END WHERE id = ?",
            (1 if pinned else 0, pinned, session_id),
        )

    async def set_archived(self, session_id: str, archived: bool) -> None:
        """Archive a chat (out of the default list, and unpinned — the Pinned
        group is what the user keeps at hand) or bring it back."""
        await self._write(
            "UPDATE chat_sessions SET archived = ?, "
            "pinned = CASE WHEN ? THEN 0 ELSE pinned END WHERE id = ?",
            (1 if archived else 0, archived, session_id),
        )

    async def set_title_if_unchanged(
        self, session_id: str, title: str, *, expected: str | None
    ) -> None:
        """Set the title only if it still equals ``expected``.

        Used by the background title task: if the user renamed the chat in the
        meantime, ``expected`` (the provisional title) no longer matches and the
        generated title is dropped rather than clobbering the user's choice.
        """
        title = title.strip()[:120]
        await self._write(
            "UPDATE chat_sessions SET title = ? WHERE id = ? AND title IS ?",
            (title, session_id, expected),
        )

    async def get(self, session_id: str) -> ChatMeta | None:
        return await self._read_one(
            f"SELECT {_META_COLS} FROM chat_sessions WHERE id = ?",
            (session_id,),
            ChatMeta.from_row,
        )

    async def get_many(self, session_ids: Sequence[str]) -> Sequence[ChatMeta]:
        """The chats of ``session_ids`` that exist, task chats and archived
        ones included, in the order asked (a repeated id once)."""
        ids = list(dict.fromkeys(session_ids))
        found: dict[str, ChatMeta] = {}
        # Chunked under SQLite's default 999-bind limit, as in latest_runs.
        for i in range(0, len(ids), 900):
            chunk = ids[i : i + 900]
            marks = ",".join("?" for _ in chunk)
            metas = await self._read_all(
                f"SELECT {_META_COLS} FROM chat_sessions WHERE id IN ({marks})",
                tuple(chunk),
                ChatMeta.from_row,
            )
            found.update((m.id, m) for m in metas)
        return [found[i] for i in ids if i in found]

    async def run_limits(self, session_id: str) -> RunLimits:
        """A chat's own ``(max_turns, budget)``, each ``None`` where it has
        none (every chat but a task given limits of its own). The budget is
        a fresh :class:`RunBudget` with the stored limits: a subclass's own
        behaviour is not kept."""
        text = await self._read_one(
            "SELECT run_limits FROM chat_sessions WHERE id = ?",
            (session_id,),
            lambda row: row[0],
        )
        data = json.loads(text) if text else {}
        budget = data.get("budget")
        return RunLimits(
            data.get("max_turns"), RunBudget(**budget) if budget is not None else None
        )

    async def fork(self, source_id: str, *, ref: str | None = None) -> str | None:
        """Copy ``source_id``'s finished history into a new chat; return its id.

        With ``ref`` (a user message's ``"<run_id>:<n>"``) the copy stops just
        before that message; without, it is the whole chat. Returns None when
        that leaves nothing to copy. Raises ``ValueError`` when ``ref`` names
        no message of the finished history, and ``LookupError`` when the
        source chat is gone.

        The source is only read, and once: that ``segments`` call is the
        fork's snapshot, so a run, rewind or delete racing it needs no lock.
        The copy is published when complete rather than atomic — the
        transcript lands under a fresh id nobody holds yet, then one metadata
        transaction re-checks the source, copies its UI data and approval
        outcomes, and inserts the row that makes the chat exist. A failure
        clears the copied transcript; a crash in between leaves it
        unreferenced, where nothing shows it (the ``Session`` protocol can't
        enumerate ids, so there is no sweep).
        """
        segments = await self.session.segments(source_id)
        if ref is None:
            kept, boundary = segments, None
        else:
            keep = _ref_offset(segments, ref)
            if keep is None:
                raise ValueError(f"no message {ref!r} in the chat's finished history")
            # The same cut a rewind makes: whole runs keep their meta, the cut
            # one drops it (its carried context state describes the tail).
            kept, boundary, _ = _rewind_split(segments, keep)
        copied = [*kept, *([boundary] if boundary is not None else [])]
        if not copied:
            return None

        fork_id = uuid.uuid4().hex
        now = time.time()

        def _publish() -> bool:
            with self._meta._tx() as conn:
                source = conn.execute(
                    "SELECT title, agent, workspace_root, workspace_mode, model, "
                    "COALESCE(attachments_id, id) FROM chat_sessions WHERE id = ?",
                    (source_id,),
                ).fetchone()
                if source is None:
                    return False
                conn.execute(
                    "INSERT INTO chat_ui_data (session_id, id, created_at, payload) "
                    "SELECT ?, id, created_at, payload FROM chat_ui_data "
                    "WHERE session_id = ?",
                    (fork_id, source_id),
                )
                _copy_approvals(conn, source_id, fork_id)
                # A fork keeps its source's workspace binding: its history
                # refers to that directory, under those permissions. And its
                # model: it carries the conversation on. And its attachment
                # folder: the history names those files by absolute path.
                conn.execute(
                    "INSERT INTO chat_sessions (id, title, agent, created_at, "
                    "updated_at, origin_kind, origin_session_id, origin_ref, "
                    "workspace_root, workspace_mode, model, attachments_id) "
                    "VALUES (?, ?, ?, ?, ?, 'fork', ?, ?, ?, ?, ?, ?)",
                    (
                        fork_id,
                        source[0],
                        source[1],
                        now,
                        now,
                        source_id,
                        ref,
                        source[2],
                        source[3],
                        source[4],
                        source[5],
                    ),
                )
                return True

        try:
            for seg in copied:
                await self.session.append(
                    fork_id, seg.entries, run_id=seg.run_id, meta=seg.meta
                )
            published = await self._meta._run(_publish)
        except Exception:
            # Not on cancellation: the publish may still commit in its worker
            # thread, and clearing then would empty a chat that exists.
            await self.session.clear(fork_id)
            raise
        if not published:
            await self.session.clear(fork_id)
            raise LookupError(source_id)
        return fork_id

    # ``Sequence`` (not ``list[...]``) on the read methods: this method shadows
    # the ``list`` builtin inside the class body, so a later ``list[ChatMeta]``
    # annotation would resolve to the method and fail strict mypy. Matches the
    # schedule reads (``list_schedules``/``due_schedules``) anyway.
    async def list(
        self,
        *,
        limit: int = 200,
        offset: int = 0,
        per_workspace: int | None = None,
        archived: bool = False,
    ) -> Sequence[ChatMeta]:
        """Return chat metadata, pinned first, then most recent activity —
        the chats in use, or with ``archived`` the archived ones instead.

        Subagent task sessions (``parent_id`` set) are excluded — they belong
        to their parent chat (``list_children``), and letting them into the
        page would crowd real chats out of the sidebar's window.

        ``per_workspace`` pages by directory instead: every pinned chat, and
        of the rest the ``per_workspace`` most recent of each directory, so a
        busy directory can't crowd the others out of the page. Chats with no
        directory (from before chats had one) all come: they are linked to
        one in bulk, which needs the whole set.
        """
        if per_workspace is not None:
            return await self._read_all(
                f"SELECT {_META_COLS} FROM ("
                f"SELECT {_META_COLS}, ROW_NUMBER() OVER ("
                "PARTITION BY workspace_root ORDER BY updated_at DESC) AS rn "
                "FROM chat_sessions "
                "WHERE parent_id IS NULL AND pinned = 0 AND archived = ?) "
                "WHERE rn <= ? OR workspace_root IS NULL "
                f"UNION ALL SELECT {_META_COLS} FROM chat_sessions "
                "WHERE parent_id IS NULL AND pinned = 1 AND archived = ? "
                "ORDER BY pinned DESC, updated_at DESC LIMIT ? OFFSET ?",
                (archived, per_workspace, archived, limit, offset),
                ChatMeta.from_row,
            )
        return await self._read_all(
            f"SELECT {_META_COLS} FROM chat_sessions "
            "WHERE parent_id IS NULL AND archived = ? "
            "ORDER BY pinned DESC, updated_at DESC LIMIT ? OFFSET ?",
            (archived, limit, offset),
            ChatMeta.from_row,
        )

    async def delete(self, session_id: str, *, schedules: bool = True) -> None:
        """Remove transcript, checkpoint, AND metadata for ``session_id`` and
        its subagent task sessions — listed only under their chat, a task left
        behind would be unreachable. Schedules bound to them go too: one would
        otherwise bring the chat back on its next fire. ``schedules=False``
        keeps them — for undoing a chat a schedule's own fire just created.

        Of the chats' runs, the records that carry usage stay, holding nothing
        of the chat: what was spent is a fact of the account, not content.
        One left unfinished reads ``cancelled`` — nothing resumes it.

        Checkpoints are dropped first: once a metadata row is gone its
        ``active_run_id`` is unreadable, so an interrupted run's snapshot would
        otherwise be stranded (unreachable, never resumable, never cleaned up).
        The metadata goes last, in one transaction, so a delete that fails part
        way leaves every chat in place for a retry. Every step deletes the same
        snapshot of the tree: a task added meanwhile is left whole, not stripped
        of its metadata alone.

        The attachment folders go after the commit, each once no chat is left
        using it — in the same transaction as the rows, so a fork committing
        alongside either keeps the folder or finds its source gone.
        """
        ids = await self.task_tree(session_id)
        for sid in ids:
            await self._drop_checkpoint(sid)
            await self.session.clear(sid)

        def _impl() -> tuple[list[str], list[str]]:
            with self._meta._tx() as conn:
                # A chat that is not this store's has no records here to drop.
                existed = [
                    sid
                    for sid in ids
                    if conn.execute(
                        "SELECT 1 FROM chat_sessions WHERE id = ?", (sid,)
                    ).fetchone()
                ]
                owners = {
                    row[0]
                    for sid in ids
                    for row in conn.execute(
                        "SELECT COALESCE(attachments_id, id) FROM chat_sessions "
                        "WHERE id = ?",
                        (sid,),
                    )
                }
                bound = [
                    (row[0],)
                    for sid in (ids if schedules else ())
                    for row in conn.execute(
                        "SELECT id FROM chat_schedules WHERE session_id = ?", (sid,)
                    )
                ]
                conn.executemany(
                    "DELETE FROM chat_runs WHERE source = 'schedule:' || ? "
                    f"AND {_NEVER_RAN}",
                    bound,
                )
                conn.executemany("DELETE FROM chat_schedules WHERE id = ?", bound)
                conn.executemany(
                    "DELETE FROM chat_runs WHERE session_id = ? AND usage_json IS NULL",
                    [(sid,) for sid in ids],
                )
                now = time.time()
                conn.executemany(
                    "UPDATE chat_runs SET session_id = NULL, error = NULL, "
                    "waiting_for = NULL, finished_at = COALESCE(finished_at, ?), "
                    "status = CASE WHEN status IN "
                    "('running', 'waiting', 'interrupted') THEN 'cancelled' "
                    "ELSE status END WHERE session_id = ?",
                    [(now, sid) for sid in ids],
                )
                for table, column in (
                    ("chat_ui_data", "session_id"),
                    ("chat_grants", "session_id"),
                    ("chat_approvals", "session_id"),
                    ("chat_sessions", "id"),
                ):
                    conn.executemany(
                        f"DELETE FROM {table} WHERE {column} = ?",
                        [(sid,) for sid in ids],
                    )
                # ``id = ?`` too: a chat from before the column owns its own.
                return existed, [
                    owner
                    for owner in owners
                    if ATTACHMENTS_ID.fullmatch(owner)
                    and conn.execute(
                        "SELECT 1 FROM chat_sessions "
                        "WHERE attachments_id = ? OR id = ? LIMIT 1",
                        (owner, owner),
                    ).fetchone()
                    is None
                ]

        existed, freed = await self._meta._run(_impl)
        if freed and self._attachments is not None:
            await asyncio.to_thread(
                _remove_folders, self._attachments, freed, self._owner
            )
        logs = [sid for sid in existed if ATTACHMENTS_ID.fullmatch(sid)]
        if logs and self._process_logs is not None:
            await asyncio.to_thread(
                _remove_folders, self._process_logs, logs, self._owner
            )

    async def delete_all(self) -> None:
        """Remove ALL transcripts, checkpoints, metadata and attachments —
        and the schedules bound to a chat (as ``delete``). Folders another
        store shares the roots with stay."""
        # Read every id directly — ``list`` caps at its limit, which would
        # leave the transcripts/checkpoints of sessions beyond one page orphaned
        # while the unconditional row delete below wiped their metadata.
        ids = await self._read_all(
            "SELECT id FROM chat_sessions", (), lambda row: row[0]
        )
        # Read before the rows go: what is this store's is what they claim.
        owners = await self._read_all(
            "SELECT DISTINCT COALESCE(attachments_id, id) FROM chat_sessions",
            (),
            lambda row: cast(str, row[0]),
        )
        for session_id in ids:
            await self._drop_checkpoint(session_id)
            await self.session.clear(session_id)
        await self._write("DELETE FROM chat_schedules WHERE session_id IS NOT NULL")
        await self._write("DELETE FROM chat_sessions")
        await self._write("DELETE FROM chat_runs")
        await self._write("DELETE FROM chat_ui_data")
        await self._write("DELETE FROM chat_grants")
        await self._write("DELETE FROM chat_approvals")
        for root, claimed in (
            (self._attachments, set(owners)),
            (self._process_logs, set(ids)),
        ):
            if root is not None:
                names = await asyncio.to_thread(self._own_folders, root, claimed)
                await asyncio.to_thread(_remove_folders, root, names, self._owner)

    # ---- remembered approvals ("always allow" grants) -------------------

    async def add_grants(
        self, session_id: str, scopes: Sequence[str], context: str
    ) -> None:
        """Remember an approval for each of ``scopes`` in this chat under
        ``context``, in one transaction. Idempotent: approving the same thing
        twice is one row per scope."""
        now = time.time()

        def _impl() -> None:
            with self._meta._tx() as conn:
                conn.executemany(
                    "INSERT OR IGNORE INTO chat_grants "
                    "(session_id, scope, context, created_at) VALUES (?, ?, ?, ?)",
                    [(session_id, s, context, now) for s in scopes],
                )

        await self._meta._run(_impl)

    async def has_grants(
        self, session_id: str, scopes: Sequence[str], context: str
    ) -> bool:
        """Whether *every* one of ``scopes`` is remembered (none: False)."""
        wanted = set(scopes)
        if not wanted:
            return False
        marks = ", ".join("?" * len(wanted))
        found = await self._read_one(
            "SELECT COUNT(DISTINCT scope) FROM chat_grants "
            f"WHERE session_id = ? AND context = ? AND scope IN ({marks})",
            (session_id, context, *wanted),
            lambda r: int(r[0]),
        )
        return found == len(wanted)

    async def list_grants(self, session_id: str) -> Sequence[GrantRow]:
        return await self._read_all(
            "SELECT session_id, scope, context, created_at FROM chat_grants "
            "WHERE session_id = ? ORDER BY created_at",
            (session_id,),
            GrantRow.from_row,
        )

    async def delete_grant(self, session_id: str, scope: str, context: str) -> bool:
        """Revoke one grant. Forward-looking only: a call it already approved
        is running or done. Returns whether a row was removed."""

        def _impl() -> bool:
            with self._meta._tx() as conn:
                cur = conn.execute(
                    "DELETE FROM chat_grants "
                    "WHERE session_id = ? AND scope = ? AND context = ?",
                    (session_id, scope, context),
                )
                return cur.rowcount > 0

        return await self._meta._run(_impl)

    # ---- approval outcomes ------------------------------------------------

    async def record_approval(self, session_id: str, row: ApprovalRow) -> None:
        """Keep how a call of ``session_id`` was settled. A later settlement
        under the same call id replaces it, as the live badge does.

        Nothing when the chat no longer exists: a run cancelled by deleting
        its chat settles its card as it winds down, after the delete.
        """
        args = row.arguments
        if args is not None and len(args.encode()) > APPROVAL_ARGS_KEPT:
            args = None
        await self._write(
            "INSERT OR REPLACE INTO chat_approvals (session_id, call_id, name, "
            "arguments, outcome, cause, reason, scopes, decided_at) "
            "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ? WHERE EXISTS "
            "(SELECT 1 FROM chat_sessions WHERE id = ?)",
            (
                session_id,
                row.call_id,
                row.name,
                args,
                row.outcome,
                row.cause,
                row.reason,
                json.dumps(row.scopes),
                row.decided_at,
                session_id,
            ),
        )

    async def list_approvals(self, session_id: str) -> Sequence[ApprovalRow]:
        return await self._read_all(
            "SELECT call_id, name, arguments, outcome, cause, reason, scopes, "
            "decided_at FROM chat_approvals WHERE session_id = ?",
            (session_id,),
            ApprovalRow.from_row,
        )

    async def copy_approvals(self, source_id: str, target_id: str) -> None:
        """Give ``target_id`` ``source_id``'s outcomes: a history copied from
        that chat badges its calls as the source does."""

        def _impl() -> None:
            with self._meta._tx() as conn:
                _copy_approvals(conn, source_id, target_id)

        await self._meta._run(_impl)

    async def _drop_checkpoint(self, session_id: str) -> None:
        """Delete the session's active-run snapshot, if any (best-effort)."""
        if self.checkpointer is None:
            return
        run_id = await self.get_active_run_id(session_id)
        if run_id:
            await self.checkpointer.delete(run_id)

    async def search(
        self,
        query: str,
        *,
        limit: int = 200,
        offset: int = 0,
        workspace: str | None = None,
        archived: bool | None = None,
    ) -> Sequence[ChatMeta]:
        """Search chats (no tasks) for ``query``, in ``workspace`` only if
        given; archived ones too unless ``archived`` says which.

        Chats whose title or id contains ``query`` (literally — LIKE
        wildcards in it are escaped, so "100%" matches "100%") come first,
        pinned then most recent. The chats whose user or assistant text
        contains it follow, each with its :attr:`ChatMeta.snippet` and
        :attr:`ChatMeta.entry` — where
        the session store can search text (both built-in ones can; a
        ``Session`` of the caller's own may not, and then only titles match).
        ``limit`` and ``offset`` page through the two as one list.
        """
        where = "parent_id IS NULL"
        params: list[Any] = []
        if workspace is not None:
            where += " AND workspace_root = ?"
            params.append(workspace)
        if archived is not None:
            where += " AND archived = ?"
            params.append(archived)
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        titled = await self._read_all(
            f"SELECT {_META_COLS} FROM chat_sessions WHERE {where} "
            "AND (title LIKE ? ESCAPE '\\' OR id LIKE ? ESCAPE '\\') "
            "ORDER BY pinned DESC, updated_at DESC LIMIT ?",
            (*params, pattern, pattern, offset + limit),
            ChatMeta.from_row,
        )
        wanted = offset + limit - len(titled)
        search_text = getattr(self.session, "search_text", None)
        if wanted <= 0 or search_text is None:
            return titled[offset:]
        others = {
            m.id: m
            for m in await self._read_all(
                f"SELECT {_META_COLS} FROM chat_sessions WHERE {where}",
                tuple(params),
                ChatMeta.from_row,
            )
        }
        for m in titled:
            others.pop(m.id, None)
        matches = await search_text(query, session_ids=others, limit=wanted)
        said = [
            replace(others[m.session_id], snippet=m.snippet, entry=(m.run_id, m.index))
            for m in matches
        ]
        return (titled + said)[offset : offset + limit]

    async def chat_counts(self) -> dict[str, int]:
        """How many chats each directory holds, as the sidebar counts them:
        no tasks, nothing archived."""
        rows = await self._read_all(
            "SELECT workspace_root, COUNT(*) FROM chat_sessions "
            "WHERE parent_id IS NULL AND archived = 0 "
            "AND workspace_root IS NOT NULL GROUP BY workspace_root",
            (),
            tuple,
        )
        return {root: count for root, count in rows}

    # ---- UI component data ----------------------------------------------
    # Full props kept out of the model's context (lovia.web.put_ui_data);
    # they live as long as their chat.

    async def put_ui_data(self, session_id: str, payload: bytes) -> str | None:
        """Store a component's props (JSON bytes) for ``session_id``; return its ref.

        None when the chat no longer exists: a run cancelled by deleting its
        chat winds down in the background, and a tool still running must not
        leave data behind the delete.
        """
        ref = secrets.token_urlsafe(16)

        def _impl() -> bool:
            blob = zlib.compress(payload)
            with self._meta._tx() as conn:
                cur = conn.execute(
                    "INSERT INTO chat_ui_data (id, session_id, created_at, payload) "
                    "SELECT ?, ?, ?, ? WHERE EXISTS "
                    "(SELECT 1 FROM chat_sessions WHERE id = ?)",
                    (ref, session_id, time.time(), blob, session_id),
                )
                return cur.rowcount == 1

        return ref if await self._meta._run(_impl) else None

    async def copy_ui_data(self, source_id: str, target_id: str) -> None:
        """Copy ``source_id``'s UI data to ``target_id`` under the same refs:
        a history copied from that chat draws its cards from them."""
        await self._write(
            "INSERT INTO chat_ui_data (session_id, id, created_at, payload) "
            "SELECT ?, id, created_at, payload FROM chat_ui_data "
            "WHERE session_id = ?",
            (target_id, source_id),
        )

    async def get_ui_data(self, session_id: str, ref: str) -> bytes | None:
        """The JSON bytes stored under ``ref`` — None unless it belongs to ``session_id``."""
        return await self._read_one(
            "SELECT payload FROM chat_ui_data WHERE id = ? AND session_id = ?",
            (ref, session_id),
            lambda row: zlib.decompress(row[0]),
        )

    # ---- active run tracking --------------------------------------------

    async def get_active_run_id(self, session_id: str) -> str | None:
        """Return the run_id of the most recent unfinished run, or None."""
        return await self._read_one(
            "SELECT active_run_id FROM chat_sessions WHERE id = ?",
            (session_id,),
            lambda row: row[0],
        )

    async def set_active_run_id(
        self,
        session_id: str,
        run_id: str,
        *,
        context: JsonObject | None = None,
        record_id: str | None = None,
    ) -> None:
        """Record that ``run_id`` is the active (potentially interrupted) run.

        ``context`` is the run's client context: a resume after a restart
        hands it to ``run_deps=`` again, since a checkpoint keeps none.
        ``record_id`` is the run record the checkpoint's leg belongs to, for
        the same resume (None: the record is ``run_id`` itself).
        """
        await self._write(
            "UPDATE chat_sessions SET active_run_id = ?, active_context_json = ?, "
            "active_record_id = ? WHERE id = ?",
            (run_id, _dumps_context(context), record_id, session_id),
        )

    async def get_active_record_id(self, session_id: str, run_id: str) -> str:
        """The run record of the active checkpoint ``run_id``: the one stored
        beside it, else ``run_id`` itself (a pointer from before version 3)."""
        record = await self._read_one(
            "SELECT active_record_id FROM chat_sessions "
            "WHERE id = ? AND active_run_id = ?",
            (session_id, run_id),
            lambda row: row[0],
        )
        return record or run_id

    async def get_active_context(self, session_id: str) -> JsonObject | None:
        """The client context recorded with the active run, if any."""
        raw = await self._read_one(
            "SELECT active_context_json FROM chat_sessions WHERE id = ?",
            (session_id,),
            lambda row: row[0],
        )
        return json.loads(raw) if raw else None

    async def run_pointers(self) -> Sequence[tuple[str, str, bool]]:
        """``(session_id, run_id, is_task)`` for every chat that has an
        active-run pointer; ``is_task``: a subagent task chat."""
        return await self._read_all(
            "SELECT id, active_run_id, parent_id IS NOT NULL FROM chat_sessions "
            "WHERE active_run_id IS NOT NULL",
            (),
            lambda row: (row[0], row[1], bool(row[2])),
        )

    async def clear_active_run_id(
        self, session_id: str, *, expected: str | None = None
    ) -> None:
        """Clear the active run pointer (run completed or was abandoned).

        With ``expected`` set, only clears when the stored pointer still names
        that run — so a finished run doesn't wipe a pointer a newer run claimed.
        The run's client context goes with it.
        """
        if expected is None:
            await self._write(
                "UPDATE chat_sessions SET active_run_id = NULL, "
                "active_context_json = NULL, active_record_id = NULL WHERE id = ?",
                (session_id,),
            )
        else:
            await self._write(
                "UPDATE chat_sessions SET active_run_id = NULL, "
                "active_context_json = NULL, active_record_id = NULL "
                "WHERE id = ? AND active_run_id = ?",
                (session_id, expected),
            )

    # ---- schedules ------------------------------------------------------

    async def add_schedule(self, row: ScheduleRow) -> None:
        await self._write(
            f"INSERT INTO chat_schedules ({_SCHED_COLS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row.id,
                row.agent,
                row.input,
                row.session_id,
                row.trigger_kind,
                row.trigger_expr,
                row.next_fire,
                int(row.active),
                row.last_session_id,
                row.created_at,
                row.updated_at,
                row.until,
                row.max_fires,
                row.expires_at,
                row.fire_count,
                row.finished_reason,
                _dumps_context(row.context),
                row.workspace_mode,
                row.workspace_root,
                row.name,
            ),
        )

    async def list_schedules(self) -> Sequence[ScheduleRow]:
        return await self._read_all(
            f"SELECT {_SCHED_COLS} FROM chat_schedules ORDER BY created_at DESC",
            (),
            ScheduleRow.from_row,
        )

    async def get_schedule(self, schedule_id: str) -> ScheduleRow | None:
        return await self._read_one(
            f"SELECT {_SCHED_COLS} FROM chat_schedules WHERE id = ?",
            (schedule_id,),
            ScheduleRow.from_row,
        )

    async def update_schedule(self, row: ScheduleRow) -> None:
        """Overwrite every mutable column of the schedule (keyed by ``row.id``).

        ``fire_count`` is deliberately not written — it is scheduler-owned
        bookkeeping (see :meth:`mark_fired`), so an edit racing a fire can't
        rewind it.
        """
        await self._write(
            "UPDATE chat_schedules SET agent = ?, input = ?, session_id = ?, "
            "trigger_kind = ?, trigger_expr = ?, next_fire = ?, active = ?, "
            "last_session_id = ?, updated_at = ?, until = ?, max_fires = ?, "
            "expires_at = ?, finished_reason = ?, name = ?, workspace_root = ?, "
            "workspace_mode = ? WHERE id = ?",
            (
                row.agent,
                row.input,
                row.session_id,
                row.trigger_kind,
                row.trigger_expr,
                row.next_fire,
                int(row.active),
                row.last_session_id,
                row.updated_at,
                row.until,
                row.max_fires,
                row.expires_at,
                row.finished_reason,
                row.name,
                row.workspace_root,
                row.workspace_mode,
                row.id,
            ),
        )

    async def delete_schedule(self, schedule_id: str) -> bool:
        """Delete a schedule and the records of its fires that started no
        run; returns whether it existed. The runs it did start are their
        chats' history, and stay."""
        existed = (await self.get_schedule(schedule_id)) is not None
        await self._write("DELETE FROM chat_schedules WHERE id = ?", (schedule_id,))
        await self._write(
            f"DELETE FROM chat_runs WHERE source = ? AND {_NEVER_RAN}",
            (f"schedule:{schedule_id}",),
        )
        return existed

    async def due_schedules(self, now: float) -> Sequence[ScheduleRow]:
        """Active schedules whose ``next_fire`` is at or before ``now``."""
        return await self._read_all(
            f"SELECT {_SCHED_COLS} FROM chat_schedules "
            "WHERE active = 1 AND next_fire <= ? ORDER BY next_fire",
            (now,),
            ScheduleRow.from_row,
        )

    async def mark_fired(
        self,
        schedule_id: str,
        *,
        next_fire: float,
        active: bool,
        last_session_id: str | None,
        finished_reason: str | None = None,
    ) -> None:
        """Advance a schedule after a fire (or deactivate a one-shot).

        Every call counts one fire attempt (``fire_count``); pass
        ``finished_reason`` when this fire deactivates the schedule for good
        (e.g. its ``max_fires`` safety net tripped).

        This write races the run the fire just launched, which may have
        already ``cancel_schedule``d itself — so it is monotone: ``active``
        only ever decreases (``active * ?``) and a ``finished_reason`` that is
        already set is never erased (``COALESCE``). Advancing must not
        resurrect a schedule its own run just stopped.
        """
        await self._write(
            "UPDATE chat_schedules SET next_fire = ?, active = active * ?, "
            "last_session_id = ?, fire_count = fire_count + 1, "
            "finished_reason = COALESCE(finished_reason, ?), updated_at = ? "
            "WHERE id = ?",
            (
                next_fire,
                int(active),
                last_session_id,
                finished_reason,
                time.time(),
                schedule_id,
            ),
        )

    async def set_schedule_active(
        self,
        schedule_id: str,
        *,
        active: bool,
        next_fire: float | None = None,
        finished_reason: str | None = None,
    ) -> None:
        """Pause/resume a schedule (resume passes a freshly-computed next_fire).

        ``finished_reason`` is written verbatim: deactivation with a reason
        marks the schedule "done" (condition met / expired), while the default
        ``None`` keeps a plain pause — and clears the reason on resume.
        """
        if next_fire is None:
            await self._write(
                "UPDATE chat_schedules SET active = ?, finished_reason = ?, "
                "updated_at = ? WHERE id = ?",
                (int(active), finished_reason, time.time(), schedule_id),
            )
        else:
            await self._write(
                "UPDATE chat_schedules SET active = ?, next_fire = ?, "
                "finished_reason = ?, updated_at = ? WHERE id = ?",
                (int(active), next_fire, finished_reason, time.time(), schedule_id),
            )

    # ---- run records -----------------------------------------------------
    # The durable side of run supervision: the supervisor inserts a row when a
    # run starts and finalizes it on wind-down, so "did that run succeed?"
    # survives eviction and restarts (schedule history, missed-completion
    # notices, a future runs view).

    async def start_run(self, row: RunRow) -> Sequence[JsonObject]:
        """Insert a run record.

        Re-inserting an existing id — resuming an interrupted run — flips the
        row back to the new status and takes the new leg's ``model``, while
        keeping the original ``started_at`` and ``source``, so the whole run
        stays one record. Returns the messages that waited with it
        (:meth:`queue_for_run`), oldest first: they leave the record in this
        same write, and are the caller's to deliver.
        """
        params = (
            row.id,
            row.session_id,
            row.agent,
            row.source,
            row.status,
            row.error,
            row.started_at,
            row.finished_at,
            json.dumps(row.usage) if row.usage is not None else None,
            json.dumps(row.waiting_for) if row.waiting_for is not None else None,
            row.error_code,
            row.model,
        )

        def _impl() -> Sequence[JsonObject]:
            with self._meta._tx() as conn:
                old = conn.execute(
                    "SELECT waiting_for FROM chat_runs WHERE id = ?", (row.id,)
                ).fetchone()
                conn.execute(
                    f"INSERT INTO chat_runs ({_RUN_COLS}) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(id) DO UPDATE SET status = excluded.status, "
                    "error = excluded.error, finished_at = excluded.finished_at, "
                    "waiting_for = excluded.waiting_for, "
                    "error_code = excluded.error_code, model = excluded.model "
                    f"WHERE {_HAS_CHAT}",
                    params,
                )
                waited = json.loads(old[0]) if old and old[0] else {}
                return cast("Sequence[JsonObject]", waited.get("queued") or [])

        return await self._meta._run(_impl)

    async def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        error: str | None = None,
        usage: dict[str, Any] | None = None,
        waiting_for: JsonObject | None = None,
        error_code: str | None = None,
    ) -> None:
        """Finalize a run record with its terminal status/error/usage — or,
        ``waiting``, with what it waits for. A record whose chat was deleted
        meanwhile stays as the delete left it."""
        await self._write(
            "UPDATE chat_runs SET status = ?, error = ?, error_code = ?, "
            "finished_at = ?, usage_json = ?, waiting_for = ? "
            f"WHERE id = ? AND {_HAS_CHAT}",
            (
                status,
                error,
                error_code,
                time.time(),
                json.dumps(usage) if usage is not None else None,
                json.dumps(waiting_for) if waiting_for is not None else None,
                run_id,
            ),
        )

    async def waiting_run(self, session_id: str) -> RunRow | None:
        """The chat's run suspended on an approval, if it has one."""
        return await self._read_one(
            f"SELECT {_RUN_COLS} FROM chat_runs "
            "WHERE session_id = ? AND status = 'waiting' "
            "ORDER BY started_at DESC LIMIT 1",
            (session_id,),
            RunRow.from_row,
        )

    async def waiting_runs(self) -> Sequence[RunRow]:
        """Every chat's run suspended on an approval, newest first."""
        return await self._read_all(
            f"SELECT {_RUN_COLS} FROM chat_runs WHERE status = 'waiting' "
            "ORDER BY started_at DESC",
            (),
            RunRow.from_row,
        )

    async def claim_waiting(self, run_id: str) -> JsonObject | None:
        """Take a ``waiting`` run for resuming or stopping: one caller wins and
        gets its ``waiting_for`` as of the claim (the run reads ``running``
        from then on); every other gets None."""

        def _impl() -> JsonObject | None:
            with self._meta._tx() as conn:
                row = conn.execute(
                    "SELECT waiting_for FROM chat_runs "
                    "WHERE id = ? AND status = 'waiting'",
                    (run_id,),
                ).fetchone()
                if row is None:
                    return None
                conn.execute(
                    "UPDATE chat_runs SET status = 'running', finished_at = NULL "
                    "WHERE id = ?",
                    (run_id,),
                )
                return cast(JsonObject, json.loads(row[0])) if row[0] else {}

        return await self._meta._run(_impl)

    async def unclaim_waiting(self, run_id: str, waiting_for: JsonObject) -> None:
        """Put a claimed run back to ``waiting`` when its resume never started."""
        await self._write(
            "UPDATE chat_runs SET status = 'waiting', finished_at = ?, "
            "waiting_for = ? WHERE id = ? AND status = 'running' "
            f"AND {_HAS_CHAT}",
            (time.time(), json.dumps(waiting_for), run_id),
        )

    async def queue_for_run(self, run_id: str, entry: JsonObject) -> bool:
        """Add a message to what a run stopped unfinished (``waiting`` or
        ``interrupted``) reads once it starts again (:meth:`start_run` hands
        it over); False when it is no longer stopped (a resume took it
        meanwhile). The caller checks the chat still points at the run: one
        discarded since never starts again, and its queue goes with it."""

        def _impl() -> bool:
            with self._meta._tx() as conn:
                row = conn.execute(
                    "SELECT waiting_for FROM chat_runs "
                    "WHERE id = ? AND status IN ('waiting', 'interrupted')",
                    (run_id,),
                ).fetchone()
                if row is None:
                    return False
                waiting_for = json.loads(row[0]) if row[0] else {}
                waiting_for.setdefault("queued", []).append(entry)
                conn.execute(
                    "UPDATE chat_runs SET waiting_for = ? WHERE id = ?",
                    (json.dumps(waiting_for), run_id),
                )
                return True

        return await self._meta._run(_impl)

    async def list_runs(
        self,
        *,
        session_id: str | None = None,
        source: str | None = None,
        since: float | None = None,
        run_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[RunRow]:
        """Run records, newest first, optionally filtered.

        ``since`` keeps only runs that finished after that timestamp — the
        "what completed while I was away?" query behind reload-surviving
        notifications. ``run_id`` picks one run's record.
        """
        where: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            where.append("id = ?")
            params.append(run_id)
        if session_id is not None:
            where.append("session_id = ?")
            params.append(session_id)
        if source is not None:
            where.append("source = ?")
            params.append(source)
        if since is not None:
            where.append("finished_at > ?")
            params.append(since)
        clause = f"WHERE {' AND '.join(where)} " if where else ""
        return await self._read_all(
            f"SELECT {_RUN_COLS} FROM chat_runs {clause}"
            "ORDER BY started_at DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
            RunRow.from_row,
        )

    async def list_children(self, parent_id: str) -> Sequence[ChatMeta]:
        """A chat's subagent task sessions, oldest first (t1, t2, …)."""
        return await self._read_all(
            f"SELECT {_META_COLS} FROM chat_sessions WHERE parent_id = ? "
            "ORDER BY created_at",
            (parent_id,),
            ChatMeta.from_row,
        )

    async def task_tree(self, session_id: str) -> Sequence[str]:
        """``session_id`` and its task sessions at any depth — what ``delete`` removes."""
        # UNION (not UNION ALL) ends a parent cycle.
        return await self._read_all(
            "WITH RECURSIVE tree(id) AS (SELECT ? UNION "
            "SELECT s.id FROM chat_sessions s JOIN tree ON s.parent_id = tree.id) "
            "SELECT id FROM tree",
            (session_id,),
            lambda row: row[0],
        )

    async def latest_runs(self, session_ids: Sequence[str]) -> dict[str, LatestRun]:
        """How each session's most recent run stands, in one query.

        Backs the Background tab's tasks: the sessions list joins this in for
        task sessions so the client needs no per-task follow-up requests.
        """
        out: dict[str, LatestRun] = {}
        ids = list(session_ids)
        # Chunk under SQLite's default 999-bind limit; pick each session's
        # newest row in SQL rather than scanning every run.
        for i in range(0, len(ids), 900):
            chunk = ids[i : i + 900]
            marks = ",".join("?" for _ in chunk)
            rows = await self._read_all(
                "SELECT r.session_id, r.status, r.started_at, r.finished_at, "
                "r.error, r.error_code, r.id, r.source FROM chat_runs r JOIN ("
                "SELECT session_id, MAX(started_at) AS ts FROM chat_runs "
                f"WHERE session_id IN ({marks}) GROUP BY session_id"
                ") m ON r.session_id = m.session_id AND r.started_at = m.ts",
                tuple(chunk),
                lambda r: (r[0], LatestRun(*r[1:])),
            )
            out.update(rows)
        return out

    async def latest_run_for(self, source: str) -> RunRow | None:
        """The most recent run started by ``source`` (a schedule's last
        outcome). A ``skipped`` record is no outcome, so it never counts."""
        return await self._read_one(
            f"SELECT {_RUN_COLS} FROM chat_runs WHERE source = ? "
            "AND status != 'skipped' ORDER BY started_at DESC LIMIT 1",
            (source,),
            RunRow.from_row,
        )

    async def sweep_stale_runs(self) -> None:
        """Settle rows a dead process left ``running`` as ``interrupted``.

        Call once at startup, before any run starts: live runs are per-process
        (the supervisor's), so at that point every ``running`` row is a run the
        previous process took down with it. So is a subagent task's
        ``waiting`` one: its agent and the run awaiting it lived in that
        process too (a top-level chat's waiting run outlives it).
        """

        def _impl() -> None:
            now = time.time()
            with self._meta._tx() as conn:
                conn.execute(
                    "UPDATE chat_runs SET status = 'interrupted', finished_at = ? "
                    "WHERE status = 'running'",
                    (now,),
                )
                conn.execute(
                    "UPDATE chat_runs SET status = 'interrupted', finished_at = ?, "
                    "waiting_for = NULL WHERE status = 'waiting' AND session_id IN "
                    "(SELECT id FROM chat_sessions WHERE parent_id IS NOT NULL)",
                    (now,),
                )

        await self._meta._run(_impl)
