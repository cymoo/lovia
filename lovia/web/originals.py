"""File originals: what a file held before the assistant first wrote it in a turn.

The :class:`FileOriginals` plugin stores a **version** of a file the first
time a turn's ``write_file`` / ``edit_file`` reaches it, or a ``shell``
command names it (a trial; dropped again when the command left it as it
was), and gives the assistant ``restore_file`` to put one back;
:class:`Originals` keeps them on disk, one directory per top-level chat (a
chat and its tasks share one); :func:`build_originals_router` lists, serves,
diffs and restores them, and :class:`Baselines` counts the change list from
them. ``default_app`` mounts the plugin, and ``build_api_router`` the routes
and the counts when its runtime carries one; nothing else knows of either.
Design: ``docs/design/web-file-originals.md``.
"""

from __future__ import annotations

import asyncio
import difflib
import glob
import gzip
import hashlib
import inspect
import json
import logging
import os
import shutil
import time
import uuid
import weakref
import zlib
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence, Set
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

try:
    from fastapi import APIRouter, Query, Request
    from fastapi.responses import Response
except ImportError as exc:  # pragma: no cover - depends on optional env
    from ._deps import raise_missing_web_extra

    raise_missing_web_extra(exc)

from ..approvals import Decision, Verdict
from ..events import ToolCallCompleted, ToolCallStarted
from ..exceptions import ToolError
from ..hooks import AgentHooks
from ..parts import text_of
from ..plugins.base import PluginInstance
from ..reliability import finish
from ..run_context import RunContext
from ..tools import tool
from ..transcript import InputEntry, TranscriptEntry
from ..workspace import LocalWorkspace
from ..workspace.command_guard import extract_path_claims
from ..workspace.errors import FileTooLargeError, WorkspaceError
from ..workspace.policy import PathRule, WorkspacePolicy
from ..workspace.protocol import WorkspaceSession
from ..workspace.tools import path_permission, require_workspace
from ..workspace.types import DirEntry, WorkspaceLimits
from .errors import WebError
from .goal import REPORT_ORIGINS
from .schemas import ChangedFile, WorkspaceDiff
from .store import ATTACHMENTS_ID
from .titles import provisional_title
from .workspaces import ChatBinding, WorkspaceRef, files_config, resolve_root

if TYPE_CHECKING:
    from fastapi import FastAPI

    from .api.deps import RouterDeps
    from .app import Lifespan
    from .changes import CountFn
    from .store import ChatStore

log = logging.getLogger("lovia.web.originals")

WRITE_TOOLS = frozenset({"write_file", "edit_file"})
SHELL_TOOL = "shell"
# A command that edits documents names a few; past this it is a glob, a build
# or a cleanup, and a copy of each named file is not worth its room.
MAX_SHELL_FILES = 8
# What one command may add to its chat's MAX_CHAT_BYTES, so it can't push
# the chat's other versions out.
MAX_SHELL_BYTES = 20 * 1024 * 1024
# Names one command may cost a look at (each a round trip or more on a remote
# workspace), kept or not, before it runs.
MAX_SHELL_CLAIMS = 16
MAX_VERSIONS = 20
MAX_CHAT_BYTES = 100 * 1024 * 1024
EXPIRE_AFTER = 30 * 24 * 3600.0
SWEEP_EVERY = 3600.0
MAX_FILE_BYTES = WorkspaceLimits().max_file_read_bytes
# How the workspace engine's ``stat`` says a path isn't there (local.py).
_MISSING = "No such file or directory: "

# Why a version holds no content.
Reason = Literal["too_large", "not_allowed", "read_error", "store_error", "cleaned"]


class Version(BaseModel):
    """One version of a file. Never changed once written, with two exceptions:
    the quota marks it ``kept=False`` / ``reason="cleaned"`` (its record
    stays), and a ``shell`` version is removed once its command has ended
    without changing the file (:meth:`Originals.drop`)."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    # ``<run_id>:<n>``, the ref of the user message the turn began with
    # (``api/serialization.py``'s ``user_turn_refs``); None outside a turn.
    turn: str | None = None
    at: float = Field(default_factory=time.time)
    label: str = ""
    task: bool = False
    source: Literal["tool", "shell"] = "tool"
    kind: Literal["before_turn", "before_restore"] = "before_turn"
    existed: bool = True
    kept: bool = False
    reason: Reason | None = None
    sha: str | None = None
    size: int | None = None


class Entry(BaseModel):
    """One file's versions, oldest first, in the workspace that held it."""

    workspace: str
    path: str
    versions: list[Version] = []


def file_key(workspace: str, path: str) -> str:
    """The file key: ``path`` (as the workspace engine resolved it) in the
    workspace ``workspace`` (a ``WorkspaceRef.key``)."""
    return hashlib.sha256(f"{workspace}\0{path}".encode()).hexdigest()[:32]


class Originals:
    """The versions on disk, under ``root`` (``<db file>.originals``).

    Per top chat: ``<file key>.json`` (an :class:`Entry`) and ``<sha>.gz``
    (gzipped content, named by the SHA-256 of the content). Every mutation
    of a chat's directory runs under that chat's lock: the quota rewrites
    other files' entries.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )

    def _dir(self, chat: str) -> Path | None:
        # A chat id an API client chose (not 32 hex) names no folder, as for
        # attachments.
        return self.root / chat if ATTACHMENTS_ID.fullmatch(chat) else None

    def _lock(self, chat: str) -> asyncio.Lock:
        lock = self._locks.get(chat)
        if lock is None:
            lock = self._locks[chat] = asyncio.Lock()
        return lock

    async def entries(self, chat: str) -> dict[str, Entry]:
        """Chat ``chat``'s entries by file key (none for an id that names no
        folder)."""
        d = self._dir(chat)
        if d is None:
            return {}
        return await asyncio.to_thread(_entries, d)

    async def entry(self, chat: str, key: str) -> Entry | None:
        d = self._dir(chat)
        if d is None or not ATTACHMENTS_ID.fullmatch(key):
            return None
        return await asyncio.to_thread(_read_entry, d, key)

    async def captured(self, chat: str, key: str, turn: str) -> bool:
        """Whether turn ``turn`` stored a ``before_turn`` version of the file
        — kept or not: a record the quota emptied still counts."""
        entry = await self.entry(chat, key)
        return entry is not None and _has_turn(entry, turn)

    async def content(self, chat: str, version: Version) -> bytes:
        """``version``'s content, checked against its SHA-256. Raises
        ``FileNotFoundError`` when it has none (not kept, or gone) and
        ``ValueError`` when the content is not what the record says."""
        d = self._dir(chat)
        if d is None or not version.kept or version.sha is None:
            raise FileNotFoundError("this version has no content")
        sha = version.sha
        blob = await asyncio.to_thread((d / f"{sha}.gz").read_bytes)
        try:
            data = await asyncio.to_thread(gzip.decompress, blob)
        except (OSError, EOFError, zlib.error) as exc:  # cut short, or not gzip
            raise ValueError("the stored content is damaged") from exc
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError("the stored content does not match its record")
        return data

    async def add(
        self,
        chat: str,
        workspace: str,
        path: str,
        version: Version,
        data: bytes | None = None,
        limits: bool = True,
        spare: frozenset[str] = frozenset(),
    ) -> Version | None:
        """Append ``version`` of ``path`` in ``workspace``, holding ``data``
        (``None``: a record without content). ``None`` back when the chat
        names no folder, or when ``version`` is a ``before_turn`` of a turn
        that already has one for this file.

        Then, unless ``limits`` is off (:meth:`limit` later, or the next
        add), the limits: :data:`MAX_VERSIONS` per file (the first stays),
        :data:`MAX_CHAT_BYTES` of content per chat (oldest first, each
        file's first version last; ``version``'s own content never, nor the
        contents ``spare`` names by SHA-256 — even past the quota, until a
        later add)."""
        d = self._dir(chat)
        if d is None:
            return None
        blob: bytes | None = None
        if data is not None:
            version.sha = hashlib.sha256(data).hexdigest()
            version.size = len(data)
            version.kept = True
            version.reason = None
            blob = await asyncio.to_thread(gzip.compress, data)
        key = file_key(workspace, path)
        # Under the lock, every thread is seen through (finish): a cancelled
        # caller that let go while it still wrote would race the next one.
        async with self._lock(chat):
            added = await finish(
                asyncio.to_thread(
                    self._add,
                    d,
                    key,
                    Entry(workspace=workspace, path=path),
                    version,
                    blob,
                    limits,
                    spare,
                )
            )
        return version if added else None

    def _add(
        self,
        d: Path,
        key: str,
        new: Entry,
        version: Version,
        blob: bytes | None,
        limits: bool,
        spare: frozenset[str],
    ) -> bool:
        entry = _read_entry(d, key) or new
        if version.kind == "before_turn" and version.turn is not None:
            if _has_turn(entry, version.turn):
                return False
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # A database in a repository must not get copies of files committed.
        gitignore = self.root / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(
                "# lovia data — copies of files; never commit.\n*\n", encoding="utf-8"
            )
        d.mkdir(mode=0o700, exist_ok=True)
        # Content first, then the record that names it.
        if blob is not None and not (d / f"{version.sha}.gz").exists():
            _write(d / f"{version.sha}.gz", blob)
        entry.versions.append(version)
        if limits:
            _cut(entry)
        _write(d / f"{key}.json", entry.model_dump_json().encode())
        if limits:
            _trim(d, keep=spare | {version.sha} if version.sha else spare)
        return True

    async def limit(self, chat: str, key: str, keep: str | None) -> None:
        """The limits :meth:`add` left out, for file ``key`` and its chat,
        ``keep`` (a SHA-256) spared."""
        d = self._dir(chat)
        if d is None:
            return
        async with self._lock(chat):
            await finish(asyncio.to_thread(self._limit, d, key, keep))

    def _limit(self, d: Path, key: str, keep: str | None) -> None:
        entry = _read_entry(d, key)
        if entry is not None and _cut(entry):
            _write(d / f"{key}.json", entry.model_dump_json().encode())
        _trim(d, keep={keep} if keep else frozenset())

    async def drop(self, chat: str, key: str, vid: str) -> None:
        """Remove version ``vid`` of file ``key`` (the entry, if it was the
        last), and the content no version names any more."""
        d = self._dir(chat)
        if d is None:
            return
        async with self._lock(chat):
            await finish(asyncio.to_thread(self._drop, d, key, vid))

    def _drop(self, d: Path, key: str, vid: str) -> None:
        entry = _read_entry(d, key)
        if entry is None:
            return
        entry.versions = [v for v in entry.versions if v.id != vid]
        if entry.versions:
            _write(d / f"{key}.json", entry.model_dump_json().encode())
        else:
            (d / f"{key}.json").unlink(missing_ok=True)
        _trim(d, keep=frozenset(), quota=False)

    async def sweep(
        self,
        last_active: Callable[[str], Awaitable[float | None]],
        now: float | None = None,
    ) -> None:
        """Delete the directories of top chats that are gone
        (``last_active`` gives ``None``) or idle for :data:`EXPIRE_AFTER`:
        neither the chat nor its directory (written by every add, a task's
        too) touched since."""
        now = time.time() if now is None else now
        names = await asyncio.to_thread(
            lambda: [p.name for p in self.root.iterdir()] if self.root.is_dir() else []
        )
        for chat in names:
            d = self._dir(chat)
            if d is None:
                continue
            at = await last_active(chat)
            if at is not None:
                with suppress(OSError):
                    at = max(at, d.stat().st_mtime)
            if at is None or now - at > EXPIRE_AFTER:
                async with self._lock(chat):
                    await finish(asyncio.to_thread(shutil.rmtree, d, True))


def _cut(entry: Entry) -> bool:
    """Down to :data:`MAX_VERSIONS`, the first kept; whether any went."""
    excess = len(entry.versions) - MAX_VERSIONS
    if excess > 0:
        del entry.versions[1 : 1 + excess]
    return excess > 0


def _has_turn(entry: Entry, turn: str) -> bool:
    return any(v.turn == turn and v.kind == "before_turn" for v in entry.versions)


def _write(path: Path, data: bytes) -> None:
    """``data`` at ``path``, all or nothing."""
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        with suppress(FileNotFoundError):
            tmp.unlink()


def _read_entry(d: Path, key: str) -> Entry | None:
    try:
        return Entry.model_validate_json((d / f"{key}.json").read_bytes())
    except FileNotFoundError:
        return None


def _entries(d: Path) -> dict[str, Entry]:
    out: dict[str, Entry] = {}
    if not d.is_dir():
        return out
    for p in d.glob("*.json"):
        try:
            out[p.stem] = Entry.model_validate_json(p.read_bytes())
        except (OSError, ValueError, ValidationError) as exc:
            log.warning("skipping unreadable originals entry %s: %s", p, exc)
    return out


def _trim(d: Path, keep: Set[str], quota: bool = True) -> None:
    """Delete content no kept version names, then (``quota``) empty the
    oldest versions until the chat's content fits :data:`MAX_CHAT_BYTES` —
    a blob at a time, every version holding it marked ``cleaned``; never
    one in ``keep``."""
    entries = _entries(d)
    holders: dict[str, list[tuple[str, int]]] = {}
    for key, entry in entries.items():
        for i, v in enumerate(entry.versions):
            if v.kept and v.sha is not None:
                holders.setdefault(v.sha, []).append((key, i))
    sizes: dict[str, int] = {}
    for p in d.glob("*.gz"):
        if p.stem not in holders:
            p.unlink(missing_ok=True)
        else:
            sizes[p.stem] = p.stat().st_size
    total = sum(sizes.values())
    if not quota or total <= MAX_CHAT_BYTES:
        return

    def rank(sha: str) -> tuple[bool, float]:
        held = holders[sha]
        first = any(i == 0 for _, i in held)
        return first, max(entries[k].versions[i].at for k, i in held)

    for sha in sorted((s for s in sizes if s not in keep), key=rank):
        if total <= MAX_CHAT_BYTES:
            break
        dirty = set()
        for key, i in holders[sha]:
            v = entries[key].versions[i]
            v.kept, v.reason = False, "cleaned"
            dirty.add(key)
        # The records first: none may name content that is gone.
        for key in dirty:
            _write(d / f"{key}.json", entries[key].model_dump_json().encode())
        (d / f"{sha}.gz").unlink(missing_ok=True)
        total -= sizes[sha]


# --------------------------------------------------------------------------- #
# the plugin
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RunFacts:
    """What the web layer knows of a run that the plugin needs."""

    chat: str
    """The top chat: whose directory the versions go in."""
    workspace: str
    """The key of the workspace the run works in."""
    history: int
    """How many ``user`` inputs precede the run in ``ctx.entries``, which
    holds the whole chat: the rest are this run's."""
    task: str | None = None
    """A task run's title (its versions' name); None for a chat's own run."""


FactsFn = Callable[[RunContext[Any]], Awaitable["RunFacts | None"]]


@dataclass
class FileOriginals:
    """Plugin: before a turn's first ``write_file`` / ``edit_file`` of a
    file, or ``shell`` command naming it, store what the file holds — when
    the run's policy plainly allows reading it. ``facts`` says where
    (``None``: the run stores nothing)."""

    store: Originals
    facts: FactsFn
    name: str = "file_originals"

    async def setup(self, ctx: RunContext[Any]) -> PluginInstance:
        hooks = AgentHooks()
        facts: list[RunFacts | None] = []
        # A shell call's versions, by call id, until the command has ended.
        commands: dict[str, tuple[WorkspaceSession, RunFacts, list[_Kept]]] = {}
        # Commands cut by an interrupt, which may still write (a remote one
        # is not waited for): judged when the run ends, like a stopped one.
        cut: list[tuple[WorkspaceSession, RunFacts, list[_Kept]]] = []

        @hooks.on(ToolCallCompleted)
        async def after_command(ev: ToolCallCompleted, ctx: RunContext[Any]) -> None:
            pending = commands.pop(ev.call.id, None)
            if pending is not None:
                if ev.interrupted:
                    cut.append(pending)
                else:
                    await self._prune(*pending)

        async def aclose() -> None:
            # A call stopped mid-command never completes: its copies are
            # judged when the run ends (before the workspace closes, as the
            # workspace plugin is set up first).
            while commands:
                await self._prune(*commands.popitem()[1])
            while cut:
                await self._prune(*cut.pop())

        async def run_facts(ctx: RunContext[Any]) -> RunFacts | None:
            if not facts:
                facts.append(await self.facts(ctx))
            return facts[0]

        @hooks.on(ToolCallStarted)
        async def before_write(ev: ToolCallStarted, ctx: RunContext[Any]) -> None:
            # Not restore_file: its ``before_restore`` version is its record.
            session = ctx.workspace
            name = ev.call.name
            if session is None or not ctx.run_id:
                return
            if name in WRITE_TOOLS:
                path = _arguments(ev.call.arguments).get("path")
                paths = [path] if isinstance(path, str) and path else []
            elif name == SHELL_TOOL:
                paths = _shell_paths(_arguments(ev.call.arguments))
            else:
                return
            if not paths:
                return
            run = await run_facts(ctx)
            turn = _turn(ctx.entries, run.history) if run is not None else None
            if run is None or turn is None:
                return
            n, opening = turn
            ref = f"{ctx.run_id}:{n}"
            label = run.task
            if label is None:
                label = provisional_title(text_of(opening.content))
            version = Version(turn=ref, label=label, task=run.task is not None)
            if name == SHELL_TOOL:
                version.source = "shell"
                kept = await self._capture_shell(session, run, paths, version)
                if kept:
                    commands[ev.call.id] = (session, run, kept)
            else:
                await self._capture(session, run, paths[0], version)

        @tool(
            name="restore_file",
            description=_RESTORE_DESCRIPTION,
            permission=_restore_permission,
            parallel=False,
            retries=0,
        )
        async def restore_file(
            ctx: RunContext[Any],
            path: Annotated[str, "Workspace-relative or absolute file path."],
            version: Annotated[
                str | None, "A version's id from list_versions; omit for the default."
            ] = None,
            list_versions: Annotated[
                bool, "List the file's versions instead; changes nothing."
            ] = False,
        ) -> str:
            session = require_workspace(ctx)
            run = await run_facts(ctx)
            if run is None:
                raise ToolError("this chat keeps no versions of files")
            return await self._restore_tool(session, run, path, version, list_versions)

        if ctx.workspace is None:  # nothing to restore into
            return PluginInstance(hooks=hooks)
        return PluginInstance(
            hooks=hooks,
            tools=[restore_file],
            instructions=_RESTORE_INSTRUCTIONS,
            aclose=aclose,
        )

    async def _restore_tool(
        self,
        session: WorkspaceSession,
        run: RunFacts,
        arg: str,
        vid: str | None,
        listing: bool,
    ) -> str:
        """``restore_file``: through the run's own session, so its policy and
        approvals hold, and never refused for a run being active — it is the
        run."""
        try:
            path = (await session.stat(arg)).path
        except FileNotFoundError as exc:
            text = str(exc)
            if not text.startswith(_MISSING):
                raise
            path = text.removeprefix(_MISSING)
        entries = await self.store.entries(run.chat)
        key = file_key(run.workspace, path)
        entry = entries.get(key)
        if entry is None:
            others = sorted(
                e.path for e in entries.values() if e.workspace == run.workspace
            )
            raise ToolError(
                f"no versions of {path} are kept",
                hint=(
                    "files with versions: " + ", ".join(others[:20])
                    if others
                    else "no file in this chat has any"
                ),
            )
        latest = next(
            (v for v in reversed(entry.versions) if v.kind == "before_turn"), None
        )
        if listing:
            return _listing(path, entry, latest)
        if vid is None:
            chosen = latest
        else:
            found = [v for v in entry.versions if v.id.startswith(vid)] if vid else []
            chosen = found[0] if len(found) == 1 else None
        if chosen is None or not chosen.kept:
            why = (
                f"there is no version {vid!r}"
                if chosen is None
                else _holds_nothing(chosen)
            )
            raise ToolError(
                f"{path} was not restored: {why}",
                hint="list_versions=true lists its versions",
            )
        try:
            data = await self.store.content(run.chat, chosen)
        except (FileNotFoundError, ValueError) as exc:
            raise ToolError(f"{path} was not restored: {exc}") from None
        try:
            kept = await put_back(self.store, session, run.chat, entry, data)
        except FileTooLargeError as exc:
            raise ToolError(
                f"{path} was not restored: what it holds now is too large to keep",
                hint=str(exc),
            ) from None
        except WebError as exc:
            detail = cast("dict[str, str]", exc.detail)
            raise ToolError(
                f"{path} was not restored: {detail['message']}", hint=detail.get("hint")
            ) from None
        name = f"the version from {_when(chosen)} ({_name(chosen)})"
        if kept == "created":
            return f"{path} was missing; made again as {name}."
        if kept == "unchanged":
            return f"{path} already held {name}; nothing changed."
        return (
            f"Restored {path} to {name}. What it held just before is kept "
            f"as version {kept.id[:8]}."
        )

    async def _capture(
        self, session: WorkspaceSession, run: RunFacts, arg: str, version: Version
    ) -> None:
        # Until the engine resolves it, the file is known by the argument:
        # a record without content is never restored, so that is enough.
        path, data = arg, None
        try:
            if not await _readable(session, arg):
                version.reason = "not_allowed"
            else:
                try:
                    st = await session.stat(arg)
                except FileNotFoundError as exc:
                    # Keyed as the file will be once written: the engine
                    # names the path it resolved, in the error's text (a
                    # remote one's too) — not in any field.
                    version.existed = False
                    text = str(exc)
                    if text.startswith(_MISSING):
                        path = text.removeprefix(_MISSING)
                else:
                    if st.is_dir:
                        return
                    path = st.path
                    key = file_key(run.workspace, path)
                    assert version.turn is not None
                    if await self.store.captured(run.chat, key, version.turn):
                        return
                    version.size = st.size
                    if st.size is not None and st.size > MAX_FILE_BYTES:
                        version.reason = "too_large"
                    else:
                        read = await session.read_bytes(arg, max_bytes=MAX_FILE_BYTES)
                        if read.path != path:  # a link moved since the stat
                            raise WorkspaceError(f"{arg} now leads to {read.path}")
                        data = read.data
        except FileTooLargeError:
            version.reason = "too_large"
        except Exception as exc:  # noqa: BLE001 — recorded; the write goes on
            log.warning("could not read %s before writing it: %s", arg, exc)
            version.reason = "read_error"
        try:
            await self.store.add(run.chat, run.workspace, path, version, data)
        except Exception as exc:  # noqa: BLE001 — recorded as unkept if possible
            if data is None:
                raise
            log.warning("could not store the original of %s: %s", path, exc)
            version.kept, version.reason = False, "store_error"
            await self.store.add(run.chat, run.workspace, path, version)

    async def _capture_shell(
        self,
        session: WorkspaceSession,
        run: RunFacts,
        paths: list[str],
        template: Version,
    ) -> list[_Kept]:
        """A copy of each file in ``paths`` (a command's, see
        :func:`_shell_paths`) this turn has none of, up to
        :data:`MAX_SHELL_FILES` / :data:`MAX_SHELL_BYTES`, looking at
        :data:`MAX_SHELL_CLAIMS` at most. Naming a file is no sign the
        command writes it: what can't be copied leaves no record, and what
        is kept goes again once the command leaves it as it was
        (:meth:`_prune`)."""
        assert template.turn is not None
        kept: list[_Kept] = []
        files, room = MAX_SHELL_FILES, MAX_SHELL_BYTES
        for arg in paths[:MAX_SHELL_CLAIMS]:
            if files == 0:
                break
            cap = min(MAX_FILE_BYTES, room)
            try:
                if not await _readable(session, arg):
                    continue
                st = await session.stat(arg)
                if st.is_dir or st.size is None or st.size > cap:
                    continue
                key = file_key(run.workspace, st.path)
                if await self.store.captured(run.chat, key, template.turn):
                    continue
                read = await session.read_bytes(arg, max_bytes=cap)
                if read.path != st.path:
                    continue
                version = template.model_copy(update={"id": uuid.uuid4().hex})
                # Not yet known to be a change: it must not push out real
                # history before the prune decides (:meth:`_prune`).
                added = await self.store.add(
                    run.chat, run.workspace, read.path, version, read.data, limits=False
                )
            except FileNotFoundError:
                continue
            except Exception as exc:  # noqa: BLE001 — a candidate; the command goes on
                log.warning("could not keep %s before a command: %s", arg, exc)
                continue
            if added is not None:
                files, room = files - 1, room - len(read.data)
                kept.append(_Kept(key, st, added))
        return kept

    async def _prune(
        self, session: WorkspaceSession, run: RunFacts, kept: list[_Kept]
    ) -> None:
        """Once a command has ended, however: drop each of its versions whose
        file holds the same bytes — a command naming a file mostly reads it —
        and put the rest under the limits their adds left out. A file gone
        or changed keeps its version; so does any doubt. All drops come
        before any limit, so no copy about to go counts against the quota."""
        changed: list[_Kept] = []
        for k in kept:
            same = False
            try:
                now = await session.stat(k.before.path)
                # Not the time: a `touch` or a rewrite of the same bytes
                # moves it, and an edit within one coarse tick doesn't.
                if (now.path, now.size) == (k.before.path, k.before.size):
                    read = await session.read_bytes(
                        k.before.path, max_bytes=MAX_FILE_BYTES
                    )
                    same = read.path == k.before.path and (
                        hashlib.sha256(read.data).hexdigest() == k.version.sha
                    )
            except Exception as exc:  # noqa: BLE001 — a kept version is today's state
                if not isinstance(exc, FileNotFoundError):
                    log.warning("could not check %s after a command: %s", k.key, exc)
            if not same:
                changed.append(k)
                continue
            try:
                await self.store.drop(run.chat, k.key, k.version.id)
            except Exception as exc:  # noqa: BLE001 — the copy stays: today's state
                log.warning("could not drop a copy of %s: %s", k.key, exc)
        for k in changed:
            try:
                await self.store.limit(run.chat, k.key, k.version.sha)
            except Exception as exc:  # noqa: BLE001 — the next add applies them
                log.warning("could not apply the limits to %s: %s", k.key, exc)


@dataclass(frozen=True)
class _Kept:
    """A version a command's capture stored, and its file's stat then."""

    key: str
    before: DirEntry
    version: Version


_RESTORE_INSTRUCTIONS = (
    "## Changing and restoring files\n"
    "Change files with `edit_file` or `write_file`, not by running a script "
    "that rewrites them: what those tools change is what the user can review "
    "and undo.\n"
    "When the user asks to undo or go back on a change to a file, use "
    "`restore_file` rather than rewriting the file from memory. Versions are "
    "kept of files changed with the file tools or by a shell command that "
    "names them; a file with no version can't be restored."
)

_RESTORE_DESCRIPTION = (
    "Put a file back to a stored version: by default what it held before the "
    "latest message that changed it.\n"
    "- What the file holds now is kept as a version first, so a restore can "
    "be undone by restoring that one.\n"
    "- list_versions=true lists the file's versions, newest first, with their "
    "ids; pass one as version to restore it.\n"
    "- A file that did not exist before is not deleted."
)

# What a version without content says about itself.
_REASONS: dict[str, str] = {
    "too_large": "it was too large to keep",
    "not_allowed": "reading it was not allowed",
    "read_error": "it could not be read",
    "store_error": "it could not be stored",
    "cleaned": "it was removed to make room",
}


def _restore_permission(
    args: dict[str, Any], ctx: RunContext[Any]
) -> "Decision | Verdict | Awaitable[Decision | Verdict]":
    """``edit_file``'s verdict for the path; a listing needs only a read."""
    try:
        # Read as the tool's own ``bool`` argument reads it ("true" too).
        listing = TypeAdapter(bool).validate_python(args.get("list_versions", False))
    except ValidationError:
        listing = False  # judged as a restore; the call then fails validation
    ops: tuple[Literal["read", "write"], ...] = (
        ("read",) if listing else ("read", "write")
    )
    return path_permission(*ops)(args, ctx)


def _when(v: Version) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(v.at))


def _name(v: Version) -> str:
    if v.kind == "before_restore":
        return "before a restore"
    if v.task:
        return f"before task “{v.label}”"
    return f"before “{v.label}”" if v.label else "before a message"


def _holds_nothing(v: Version) -> str:
    if not v.existed:
        return f"it did not exist {_name(v)}, and restoring never deletes a file"
    return f"that version holds no content: {_REASONS.get(v.reason or '', 'not kept')}"


def _listing(path: str, entry: Entry, latest: Version | None) -> str:
    lines = [f"Versions of {path}, newest first:"]
    for v in reversed(entry.versions):
        parts = [v.id[:8], _when(v), _name(v)]
        if not v.existed:
            parts.append("did not exist")
        elif not v.kept:
            parts.append(f"no content: {_REASONS.get(v.reason or '', 'not kept')}")
        if v is latest:
            parts.append("the default")
        lines.append("- " + " · ".join(parts))
    return "\n".join(lines)


async def _readable(session: WorkspaceSession, path: str) -> bool:
    """Whether the run's policy plainly allows reading ``path``:
    ``read_bytes`` lets an "ask" path through, and no copy is made of what
    the person never agreed to show."""
    verdict = session.decide_path(path)
    if inspect.isawaitable(verdict):
        verdict = await verdict
    return verdict.action == "allow"


def _arguments(arguments: str) -> dict[str, Any]:
    try:
        args = json.loads(arguments)
    except ValueError:
        return {}
    return args if isinstance(args, dict) else {}


def _shell_paths(args: dict[str, Any]) -> list[str]:
    """The files a foreground ``shell`` command names (``extract_path_claims``),
    each relative one put under the command's ``cwd`` for the engine to
    resolve — links and ``..`` as the shell will."""
    command, cwd = args.get("command"), args.get("cwd", ".")
    if not isinstance(command, str) or not isinstance(cwd, str):
        return []
    try:
        # Read as the tool's own ``bool`` argument reads it ("false" too).
        if TypeAdapter(bool).validate_python(args.get("background", False)):
            return []
    except ValidationError:
        return []  # the tool refuses it too
    base = "" if cwd in ("", ".") else cwd.rstrip("/\\") + "/"
    out: list[str] = []
    for _, token in extract_path_claims(command):
        rooted = token.startswith(("/", "~")) or PureWindowsPath(token).is_absolute()
        path = token if rooted else base + token
        if path not in out:
            out.append(path)
    return out


def _turn(
    entries: list[TranscriptEntry], history: int
) -> tuple[int, InputEntry] | None:
    """The turn a write belongs to: the run's newest ``user`` input that a
    person (or a requesting agent) wrote — a report the system made (a
    task's, a process's, the runtime's) starts none — as its index among the
    run's ``user`` inputs (what ``user_turn_refs`` numbers) and itself. A run
    holding only reports belongs to its first input."""
    own = [e for e in entries if isinstance(e, InputEntry) and e.role == "user"]
    own = own[history:]
    for n in range(len(own) - 1, -1, -1):
        if own[n].origin not in REPORT_ORIGINS:
            return n, own[n]
    return (0, own[0]) if own else None


# --------------------------------------------------------------------------- #
# wiring (default_app)
# --------------------------------------------------------------------------- #


def originals_root(store: "ChatStore") -> Path | None:
    """Where ``store``'s versions live: beside its database file, under the
    file's full name plus ``.originals``; None for an in-memory store."""
    if store.path is None:
        return None
    path = store.path.absolute()
    return path.with_name(f"{path.name}.originals")


def run_facts(deps: Callable[[], "RouterDeps | None"]) -> FactsFn:
    """:data:`FactsFn` from the run's supervisor entry: its top chat
    (``RouterDeps.grant_owner``, which the controller resolved at start), its
    workspace binding, and the history it was started on."""

    async def facts(ctx: RunContext[Any]) -> RunFacts | None:
        d, sid = deps(), ctx.session_id
        ctrl = d.supervisor.get(sid) if d is not None and sid else None
        if d is None or sid is None or ctrl is None or ctrl.binding.root is None:
            return None
        chat = ctrl.grant_owner[0]
        # The controller's own copy of the history this leg was started on:
        # read inside the run, which is the task that owns it.
        history = sum(
            1
            for r in ctrl.history_runs
            for e in r.entries
            if isinstance(e, InputEntry) and e.role == "user"
        )
        task = None
        if chat != sid:
            meta = await d.store.get(sid)
            task = meta.title if meta is not None else ""
        # A remote root is stored as its ref's key already; parsed, so the
        # entry names host and container however the root was spelled.
        workspace = WorkspaceRef.parse(ctrl.binding.root).key
        return RunFacts(chat, workspace, history, task)

    return facts


def sweeping(originals: Originals, store: "ChatStore") -> "Lifespan":
    """A lifespan sweeping ``originals`` now and every :data:`SWEEP_EVERY`."""

    async def last_active(chat: str) -> float | None:
        meta = await store.get(chat)
        return meta.updated_at if meta is not None else None

    async def loop() -> None:
        while True:
            try:
                await originals.sweep(last_active)
            except Exception as exc:  # noqa: BLE001 — try again next hour
                log.warning("originals sweep failed: %s", exc)
            await asyncio.sleep(SWEEP_EVERY)

    @asynccontextmanager
    async def lifespan(app: "FastAPI") -> AsyncIterator[None]:
        task = asyncio.create_task(loop())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return lifespan


# --------------------------------------------------------------------------- #
# the API: list, content, diff, restore
# --------------------------------------------------------------------------- #

# Past either, no diff: difflib's worst case is slow, and a thread can't be
# cancelled.
MAX_DIFF_BYTES = 1024 * 1024
MAX_DIFF_LINES = 20_000
# A file saved again between restore's two stats starts it over, this often.
RESTORE_TRIES = 3
_DOWNLOAD = "download this version instead"


class EntryOut(Entry):
    key: str
    """The file key the other routes take."""


class OriginalsListing(BaseModel):
    """``GET /api/originals``: a chat's files with versions, its tasks' too."""

    entries: list[EntryOut]


class RestoreRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)
    key: str = Field(min_length=1, max_length=64)
    version: str = Field(min_length=1, max_length=64)
    # Versions of the chat whose content this restore's own keeping must not
    # evict: the undos of a batch's earlier restores, so its Redo holds.
    spare: list[Annotated[str, Field(max_length=64)]] = Field(
        default_factory=list, max_length=500
    )


class Span(BaseModel):
    """One reply's change to one file: from the version kept before it
    (``start``) to the next one kept after it, or the file now (``end``
    None)."""

    key: str = Field(min_length=1, max_length=64)
    start: str = Field(min_length=1, max_length=64)
    end: str | None = Field(default=None, min_length=1, max_length=64)


class CountsRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)
    spans: list[Span] = Field(max_length=500)


class SpanCount(BaseModel):
    added: int
    removed: int


class SpanCounts(BaseModel):
    """``POST /api/originals/counts``: each span's lines, in order; None
    where there is no count (a side not kept, too large, not UTF-8, the file
    unreadable). ``uncounted``: the read budget left some uncounted too."""

    counts: list[SpanCount | None]
    uncounted: bool = False


class Restored(BaseModel):
    """``POST /api/originals/restore``: the file written back. ``undo`` is the
    ``before_restore`` version holding what it held — restoring that undoes
    this — or None when the file was not there and was created."""

    path: str
    undo: str | None


def restore_policy(base: WorkspacePolicy, target: str) -> WorkspacePolicy:
    """Reading and writing ``target`` (absolute, as the engine resolved it)
    and nothing else, no shell — under ``base``'s ``denied_paths`` and
    baseline, which no rule here undoes."""
    return WorkspacePolicy(
        write="deny",
        read_outside="deny",
        write_outside="deny",
        # Patterns are globs, and an absolute one covers its subtree: the
        # file's own name must match only itself.
        path_rules=(PathRule(glob.escape(target), "allow"), PathRule("*", "deny")),
        denied_paths=base.denied_paths,
        allow_shell=False,
        baseline=base.baseline,
    )


def _unified(path: str, old: bytes, new: bytes) -> WorkspaceDiff:
    if max(len(old), len(new)) > MAX_DIFF_BYTES:
        return WorkspaceDiff(path=path, diff="", truncated=True)
    try:
        a, b = _lines(old.decode()), _lines(new.decode())
    except UnicodeDecodeError:
        return WorkspaceDiff(path=path, diff="", binary=True)
    if max(len(a), len(b)) > MAX_DIFF_LINES:
        return WorkspaceDiff(path=path, diff="", truncated=True)
    out = []
    # Endings kept, so a change of only "\r\n" or the last newline shows; a
    # last line without one gets git's marker.
    for line in difflib.unified_diff(a, b, f"a/{path}", f"b/{path}"):
        out.append(line.removesuffix("\n"))
        if not line.endswith("\n"):
            out.append("\\ No newline at end of file")
    return WorkspaceDiff(path=path, diff="\n".join(out))


def _lines(text: str) -> list[str]:
    """``text``'s lines, split at ``\\n`` alone, each keeping its ending."""
    *full, last = text.split("\n")
    return [f"{line}\n" for line in full] + ([last] if last else [])


def line_counts(old: bytes, new: bytes) -> tuple[int, int] | None:
    """Lines added and removed from ``old`` to ``new``, as :func:`_unified`'s
    diff has them; None where it has no diff (too large, not UTF-8) — unless
    the bytes are the same, which is no change whatever they hold."""
    if old == new:
        return 0, 0
    if max(len(old), len(new)) > MAX_DIFF_BYTES:
        return None
    try:
        a, b = _lines(old.decode()), _lines(new.decode())
    except UnicodeDecodeError:
        return None
    if max(len(a), len(b)) > MAX_DIFF_LINES:
        return None
    added = removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if tag != "equal":
            removed += i2 - i1
            added += j2 - j1
    return added, removed


def _too_large(f: ChangedFile, base: Version) -> bool:
    """Either side past what :func:`line_counts` compares."""
    return max(f.size or 0, base.size or 0) > MAX_DIFF_BYTES


def baseline(entry: Entry) -> Version | None:
    """What the file held before this chat first changed it — the change it
    shows, counts and undoes runs from here."""
    return next((v for v in entry.versions if v.kind == "before_turn"), None)


# What one change list may read to count its files; past it, rows go uncounted.
COUNT_BUDGET = 4 * 1024 * 1024
# Counts remembered across lists, so a refresh that changed nothing reads nothing.
COUNT_CACHE = 4096
# (status, added, removed); None: no counts from a version — HEAD's, if any.
_Counted = tuple[str | None, int | None, int | None] | None


class Baselines:
    """The change list's counts (``POST /api/workspace/changes``): a chat's
    files against their :func:`baseline`, in git and outside it alike.

    Each file costs a read of it and of its version, up to
    :data:`COUNT_BUDGET` per list; counts are kept by (workspace, path,
    version, size, mtime)."""

    def __init__(self, store: Originals, deps: "RouterDeps") -> None:
        self.store = store
        self.deps = deps
        self._cache: OrderedDict[tuple[Any, ...], _Counted] = OrderedDict()

    async def counter(self, session: str, cfg: Any) -> "CountFn | None":
        """The counts for chat ``session``'s list over ``cfg``, or None when
        it kept no version there."""
        meta = await self.deps.store.get(session)
        if meta is None:
            return None
        if meta.workspace_root:
            where = WorkspaceRef.parse(meta.workspace_root).key
        elif isinstance(cfg, LocalWorkspace):  # the agent's own folder
            where = resolve_root(cfg.root).as_posix()
        else:
            return None
        chat, _ = await self.deps.grant_owner(session)
        entries = {
            e.path: e
            for e in (await self.store.entries(chat)).values()
            if e.workspace == where
        }
        if not entries:
            return None

        async def count(
            files: WorkspaceSession, found: dict[str, ChangedFile], gone: list[str]
        ) -> tuple[dict[str, ChangedFile | None], bool]:
            rows = sorted(found.values(), key=lambda f: f.mtime or 0.0, reverse=True)
            rows += [ChangedFile(path=p, touched=True) for p in gone]
            out: dict[str, ChangedFile | None] = {}
            budget, cut = COUNT_BUDGET, False
            for f in rows:
                entry = entries.get(f.path)
                base = baseline(entry) if entry else None
                if entry is None or base is None or (base.existed and not base.kept):
                    continue
                if not base.existed and f.size is None:
                    continue  # made by the chat, then gone: nothing to show
                key = (where, f.path, base.id, f.size, f.mtime)
                if key in self._cache:
                    self._cache.move_to_end(key)
                    got = self._cache[key]
                else:
                    # Past the diff's limit nothing is read, so nothing is spent.
                    cost = (
                        0 if _too_large(f, base) else (f.size or 0) + (base.size or 0)
                    )
                    if cost > budget:
                        # Unread, so taken as changed: the chat wrote it.
                        status = (
                            "deleted"
                            if f.size is None
                            else "modified"
                            if base.existed
                            else "added"
                        )
                        update = {"status": status, "base": "version"}
                        out[f.path] = f.model_copy(update=update)
                        cut = True
                        continue
                    budget -= cost
                    got = await self._count(chat, files, f, base)
                    self._cache[key] = got
                    if len(self._cache) > COUNT_CACHE:
                        self._cache.popitem(last=False)
                if (
                    got == (None, None, None)
                    and all(v.source == "shell" for v in entry.versions)
                    and (f.mtime or 0.0) <= max(v.at for v in entry.versions)
                ):
                    # Only commands named it, it holds what it did before
                    # them, and nothing wrote it since: a program run, a file
                    # read (a copy its command's end never judged — a stop,
                    # a restart). No change. One undone since stays listed.
                    out[f.path] = None
                elif got is not None:
                    out[f.path] = f.model_copy(
                        update={
                            "status": got[0],
                            "added": got[1],
                            "removed": got[2],
                            "base": "version",
                        }
                    )
            return out, cut

        return count

    async def _count(
        self, chat: str, files: WorkspaceSession, f: ChangedFile, base: Version
    ) -> _Counted:
        if _too_large(f, base):
            if not base.existed:
                return "added", None, None
            return ("deleted", None, None) if f.size is None else None
        new = b""
        if f.size is not None:
            try:
                new = (await files.read_bytes(f.path, max_bytes=MAX_DIFF_BYTES)).data
            except (OSError, WorkspaceError):
                return None
        old = b""
        if base.existed:
            try:
                old = await self.store.content(chat, base)
            except (OSError, ValueError):
                return None
        got = await asyncio.to_thread(line_counts, old, new)
        added, removed = got or (None, None)
        if not base.existed:
            return "added", added, None
        if f.size is None:
            return "deleted", None, removed
        if got is None:
            return None
        return ("modified", added, removed) if added or removed else (None, None, None)


def _with_download(exc: WebError, own: bool = True) -> WebError:
    """``exc`` with a hint saying what still works — the download — after
    its own (``own``), if it has one."""
    detail = cast("dict[str, str]", exc.detail)
    hint = detail.get("hint") if own else None
    return WebError(
        exc.status_code,
        exc.code,
        detail["message"],
        hint=f"{hint}; {_DOWNLOAD}" if hint else _DOWNLOAD,
    )


def _moved(where: str) -> WebError:
    return WebError(
        409,
        "file_moved",
        f"the file's path now leads to {where}",
        hint="a link changed where it points",
    )


async def put_back(
    store: Originals,
    files: WorkspaceSession,
    chat: str,
    entry: Entry,
    data: bytes,
    spare: frozenset[str] = frozenset(),
) -> Version | Literal["created", "unchanged"]:
    """Write ``data`` (a version's content) back to ``entry``'s file through
    ``files`` (design §5), for the UI's restore and ``restore_file`` alike:
    what the file holds now is kept first as a ``before_restore`` version,
    and returned. ``"created"``: the file was gone and is made again;
    ``"unchanged"``: it already holds ``data``, and nothing is kept or
    written. A file saved between the read and the write starts it over, up
    to :data:`RESTORE_TRIES` times. ``spare``: contents (SHA-256) keeping
    this one must not evict — a batch's earlier undos. Raises
    :class:`WebError`, and what ``files`` raises."""
    path = entry.path
    for _ in range(RESTORE_TRIES):
        try:
            before = await files.stat(path)
        except FileNotFoundError as exc:
            text = str(exc)
            if not text.startswith(_MISSING):
                raise
            if text.removeprefix(_MISSING) != path:
                raise _moved(text.removeprefix(_MISSING)) from exc
            # Recreated; no undo, which would be a delete. Created only if
            # still absent, so a file saved meanwhile is kept and found on
            # the next try.
            made = await files.write_bytes(path, data, create_only=True)
            if made.ok:
                return "created"
            continue
        if before.is_dir or before.path != path:
            raise _moved(before.path)
        try:
            now = await files.read_bytes(path, max_bytes=MAX_FILE_BYTES)
        except FileNotFoundError:
            continue  # deleted meanwhile: the next try recreates it
        if now.path != path:
            raise _moved(now.path)
        if now.data == data:
            return "unchanged"
        kept = Version(kind="before_restore")
        try:
            added = await store.add(
                chat, entry.workspace, path, kept, now.data, spare=spare
            )
        except OSError as exc:
            added = None
            log.warning("could not keep %s before restoring it: %s", path, exc)
        if added is None:
            raise WebError(
                500,
                "workspace_io_error",
                "what the file holds now could not be kept",
            )
        try:
            after = await files.stat(path)
        except FileNotFoundError:
            continue
        if (after.path, after.size, after.mtime) != (
            before.path,
            before.size,
            before.mtime,
        ):
            continue  # saved again meanwhile: keep that, too
        await files.write_bytes(path, data)
        return added
    raise WebError(
        409,
        "file_changing",
        "the file kept changing while it was being restored",
        hint="try again once nothing is saving it",
    )


def build_originals_router(store: Originals, deps: "RouterDeps") -> APIRouter:
    """The four routes, for ``build_api_router`` to mount inside its guard.

    A request names a chat, a file key and a version; which workspace and
    path they mean is always the stored entry's."""
    # Here, not at the top: the API package imports this module (through
    # the supervisor and subagents.py).
    from .api.routing import GuardedRoute
    from .api.workspace import _attachment, _must_read, _not_modified, _view, raw_head

    router = APIRouter(route_class=GuardedRoute)
    queues: weakref.WeakValueDictionary[str, asyncio.Lock] = (
        weakref.WeakValueDictionary()
    )

    async def top(session: str) -> tuple[str, str | None]:
        """The top chat of ``session``'s task tree, and its agent's key."""
        if await deps.store.get(session) is None:
            raise WebError(404, "session_not_found", "session not found")
        return await deps.grant_owner(session)

    async def mode_of(chat: str) -> str | None:
        """The mode ``chat`` runs in: what its versions' diffs and counts may
        read of the file now, as its Files panel does."""
        meta = await deps.store.get(chat)
        return deps.effective_mode(meta.workspace_mode if meta is not None else None)

    async def version_of(chat: str, key: str, vid: str) -> tuple[Entry, Version]:
        entry = await store.entry(chat, key)
        found = [v for v in entry.versions if v.id == vid] if entry else []
        if entry is None or not found:
            raise WebError(404, "version_not_found", "no such version of this file")
        return entry, found[0]

    async def content(chat: str, version: Version) -> bytes:
        try:
            return await store.content(chat, version)
        except FileNotFoundError as exc:
            raise WebError(
                404,
                "version_not_found",
                "this version holds no content",
                hint=f"why: {version.reason}" if version.reason else None,
            ) from exc
        except ValueError as exc:
            raise WebError(
                409,
                "version_damaged",
                "the stored copy of this version was changed on disk",
            ) from exc

    def workspace(agent_key: str | None, where: str, mode: str | None) -> Any:
        """The entry's workspace as a chat of the top chat's agent would get
        it in ``mode`` — checked against what this server allows now."""
        agent = deps.pick(agent_key)
        deps.admit(agent, where, mode)
        cfg = files_config(
            deps.effective_agent(agent, ChatBinding(where, mode), hooks=False)
        )
        if cfg is None:
            raise WebError(404, "feature_unavailable", "agent has no workspace")
        return cfg

    def busy(chat_tree: Sequence[str]) -> None:
        sup = deps.supervisor
        for sid in chat_tree:
            if sup.get(sid) is not None:
                raise WebError(
                    409,
                    "run_active",
                    "a run is active in this chat or one of its tasks",
                    hint="stop it (or let it finish), then restore",
                )
            if sup.stopping(sid):
                raise WebError(
                    409,
                    "run_stopping",
                    "a stopped run is still winding down in this chat",
                    hint="try again in a moment",
                )

    @router.get("/api/originals", response_model=OriginalsListing)
    async def list_originals(
        session_id: str = Query(..., min_length=1, max_length=200),
    ) -> OriginalsListing:
        chat, _ = await top(session_id)
        entries = await store.entries(chat)
        return OriginalsListing(
            entries=[
                EntryOut(key=k, **e.model_dump())
                for k, e in sorted(entries.items(), key=lambda kv: kv[1].path)
            ]
        )

    @router.get("/api/originals/content")
    async def version_content(
        request: Request,
        session_id: str = Query(..., min_length=1, max_length=200),
        key: str = Query(..., min_length=1, max_length=64),
        version: str = Query(..., min_length=1, max_length=64),
        download: bool = Query(False),
    ) -> Response:
        """A version's bytes, served as ``/api/workspace/raw`` serves the
        file: inline only for images and PDFs, any file with ``download``."""
        chat, _ = await top(session_id)
        entry, v = await version_of(chat, key, version)
        data = await content(chat, v)
        name = PurePosixPath(entry.path).name
        media_type, headers = raw_head(name, len(data), MAX_FILE_BYTES, download)
        headers["etag"] = f'"{v.sha}"'
        if _not_modified(request, headers["etag"]):
            return Response(status_code=304, headers=headers)
        if download:
            headers["content-disposition"] = _attachment(name)
        return Response(data, media_type=media_type, headers=headers)

    @router.get("/api/originals/diff", response_model=WorkspaceDiff)
    async def version_diff(
        session_id: str = Query(..., min_length=1, max_length=200),
        key: str = Query(..., min_length=1, max_length=64),
        version: str = Query(..., min_length=1, max_length=64),
        end: str | None = Query(None, min_length=1, max_length=64),
    ) -> WorkspaceDiff:
        """The version against the file as it is now — or against the later
        version ``end``: what one message changed — unified: ``binary``
        when either side is not UTF-8, ``truncated`` (and no diff) when
        either is over 1 MB or 20,000 lines."""
        chat, agent_key = await top(session_id)
        entry, v = await version_of(chat, key, version)
        old = await content(chat, v)
        if end is not None:
            _, to = await version_of(chat, key, end)
            # A file that was gone by then: every line went.
            new = await content(chat, to) if to.existed else b""
            if new == old:
                return WorkspaceDiff(path=entry.path, diff="")
            return await asyncio.to_thread(_unified, entry.path, old, new)
        cfg = workspace(agent_key, entry.workspace, await mode_of(chat))
        async with _view(cfg) as files:
            await _must_read(files, entry.path)
            try:
                await files.stat(entry.path)
            except FileNotFoundError:  # deleted since: every line went
                return await asyncio.to_thread(_unified, entry.path, old, b"")
            try:
                # Up to a version's own cap: an identical copy, however big,
                # is "no change" rather than "too large".
                now = await files.read_bytes(entry.path, max_bytes=MAX_FILE_BYTES)
            except FileTooLargeError:
                return WorkspaceDiff(path=entry.path, diff="", truncated=True)
        if now.path != entry.path:
            raise _with_download(_moved(now.path))
        if now.data == old:  # binary or not: nothing changed
            return WorkspaceDiff(path=entry.path, diff="")
        return await asyncio.to_thread(_unified, entry.path, old, now.data)

    # A span between two kept versions never changes: counted once. One that
    # ends at the file now is kept by the file's size and mtime.
    counted: OrderedDict[tuple[Any, ...], SpanCount | None] = OrderedDict()

    @router.post("/api/originals/counts", response_model=SpanCounts)
    async def span_counts(body: CountsRequest) -> SpanCounts:
        """Lines each span added and removed — what a reply's "edited files"
        card shows for it — reading up to :data:`COUNT_BUDGET`."""
        chat, agent_key = await top(body.session_id)
        entries = await store.entries(chat)
        mode = await mode_of(chat)
        budget = COUNT_BUDGET
        out: list[SpanCount | None] = []
        cut = False
        views: dict[str, Any] = {}  # workspace -> its view, or None
        async with AsyncExitStack() as stack:

            async def view(where: str) -> Any:
                if where not in views:
                    try:
                        cfg = workspace(agent_key, where, mode)
                        views[where] = await stack.enter_async_context(_view(cfg))
                    except (WebError, WorkspaceError, OSError):
                        views[where] = None
                return views[where]

            for span in body.spans:
                entry = entries.get(span.key)
                by_id = {v.id: v for v in entry.versions} if entry else {}
                start = by_id.get(span.start)
                end = by_id.get(span.end) if span.end else None
                if (
                    entry is None
                    or start is None
                    or (span.end and end is None)
                    # Checked before the cache: quota cleanup unkeeps a version.
                    or not _countable(start)
                    or (end is not None and not _countable(end))
                ):
                    out.append(None)
                    continue
                if end is not None:
                    key: tuple[Any, ...] = (chat, start.id, end.id)
                    sizes = (start.size or 0) + (end.size or 0)
                    files, now = None, None
                else:
                    files = await view(entry.workspace)
                    now = await _stat_now(files, entry.path) if files else None
                    if now is None or (now.size or 0) > MAX_DIFF_BYTES:
                        out.append(None)
                        continue
                    key = (chat, start.id, now.size, now.mtime)
                    sizes = (start.size or 0) + (now.size or 0)
                if key in counted:
                    counted.move_to_end(key)
                    out.append(counted[key])
                    continue
                if sizes > budget:
                    out.append(None)
                    cut = True
                    continue
                budget -= sizes
                got = await _span_lines(chat, start, end, files, entry.path, now)
                counted[key] = got
                if len(counted) > COUNT_CACHE:
                    counted.popitem(last=False)
                out.append(got)
        return SpanCounts(counts=out, uncounted=cut)

    async def _stat_now(files: Any, path: str) -> DirEntry | None:
        """The file now, as the panel may read it; ``size`` None once it
        is gone. None: not readable unasked, or no stat."""
        try:
            await _must_read(files, path)
            return await files.stat(path)  # type: ignore[no-any-return]
        except FileNotFoundError:
            return DirEntry(path=path, is_dir=False)
        except (WebError, WorkspaceError, OSError):
            return None

    def _countable(version: Version) -> bool:
        """Whether a version has a side to count: content of a size to diff,
        or no file at all."""
        if not version.existed:
            return True
        return version.kept and (version.size or 0) <= MAX_DIFF_BYTES

    async def _side(chat: str, version: Version) -> bytes | None:
        """A version's bytes; ``b""`` for a file that wasn't there."""
        if not version.existed:
            return b""
        if not _countable(version):
            return None
        try:
            return await store.content(chat, version)
        except (OSError, ValueError):
            return None

    async def _span_lines(
        chat: str,
        start: Version,
        end: Version | None,
        files: Any,
        path: str,
        now: DirEntry | None,
    ) -> SpanCount | None:
        old = await _side(chat, start)
        if end is not None:
            new = await _side(chat, end)
        elif now is not None and now.size is None:  # deleted since
            new = b""
        else:
            try:
                got = await files.read_bytes(path, max_bytes=MAX_DIFF_BYTES)
                new = got.data if got.path == path else None
            except (OSError, WorkspaceError):
                new = None
        if old is None or new is None:
            return None
        lines = await asyncio.to_thread(line_counts, old, new)
        return SpanCount(added=lines[0], removed=lines[1]) if lines else None

    @router.post("/api/originals/restore", response_model=Restored)
    async def restore(body: RestoreRequest) -> Restored:
        """Write a version back (design §5): what the file holds now is kept
        first as a ``before_restore`` version, whose id comes back."""
        chat, agent_key = await top(body.session_id)
        # By file alone: two chats can hold versions of one file.
        queue = queues.get(body.key)
        if queue is None:
            queue = queues[body.key] = asyncio.Lock()
        async with queue:
            busy(await deps.store.task_tree(chat))
            entry, v = await version_of(chat, body.key, body.version)
            data = await content(chat, v)
            switch = deps.workspace_switch
            # The widest mode this server offers: what the deployment allows
            # at most — a click stands in for an approval, never for a deny.
            mode = switch.modes[-1] if switch is not None else None
            try:
                cfg = workspace(agent_key, entry.workspace, mode)
            except WebError as exc:  # its hint is about starting a chat there
                raise _with_download(exc, own=False) from exc
            spare: frozenset[str] = frozenset()
            if body.spare:
                ids = set(body.spare)
                spare = frozenset(
                    x.sha
                    for e in (await store.entries(chat)).values()
                    for x in e.versions
                    if x.id in ids and x.kept and x.sha
                )
            try:
                return await _restore(cfg, chat, entry, data, spare)
            except WebError as exc:
                raise _with_download(exc) from exc

    async def _restore(
        cfg: Any, chat: str, entry: Entry, data: bytes, spare: frozenset[str]
    ) -> Restored:
        remote = WorkspaceRef.parse(entry.workspace).remote
        root = cfg.root if remote else resolve_root(cfg.root).as_posix()
        path = entry.path
        inside = not (path.startswith("/") or PureWindowsPath(path).is_absolute())
        target = f"{root.rstrip('/')}/{path}" if inside else path
        # Both ops: the narrowed policy's allow would undo a deny in its rules.
        ops: tuple[Literal["read", "write"], ...] = ("read", "write")
        for op in ops:
            verdict = cfg.policy.decide_path(
                rel=path if inside else None, abs_posix=target, op=op
            )
            if verdict.action == "deny":
                why = verdict.reason or "this file may not be read or written"
                raise WebError(403, "path_denied", why)
        async with _view(cfg, policy=restore_policy(cfg.policy, target)) as files:
            kept = await put_back(store, files, chat, entry, data, spare)
        return Restored(path=path, undo=kept.id if isinstance(kept, Version) else None)

    return router
