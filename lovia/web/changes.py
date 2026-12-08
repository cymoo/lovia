"""The Files panel's change list and diff, read where the files are.

Two sources, merged by :func:`list_changes`: the paths this chat wrote (sent
by the page, each one ``stat``-ed — the cost follows the chat, not the tree)
and, in a git work tree, ``git status`` plus ``git diff --numstat HEAD``. Git
runs through the same readonly view session as every other panel read
(:func:`~lovia.web.workspaces.open_view` with ``git=True``), so a local,
SSH or Docker workspace answers alike, and every path git reports is held to
the view's read verdict before the page sees it.

Any failure to detect git — not installed, not a repository, a repository
git doesn't trust — reads as "not a git work tree": the list keeps the
chat's own files and the viewer has no diff.

A chat's own file is counted against what it held before the chat first
changed it, when that was kept (``count``, from :mod:`lovia.web.originals`),
in a git work tree and outside one alike; ``HEAD`` only stands in when it
was not.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import shlex
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ..workspace import (
    PermissionDeniedError,
    WorkspaceDisconnectedError,
    WorkspaceError,
)
from ..workspace.protocol import WorkspaceSession
from ..workspace.types import CommandResult
from .schemas import ChangedFile, WorkspaceChanges, WorkspaceDiff

# `GIT_OPTIONAL_LOCKS=0`: the panel's reads never take the index lock from a
# git command the agent is running. `GIT_LITERAL_PATHSPECS=1`: a path is a
# path — never a glob or `:(top)` magic that reaches files it doesn't name.
_GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "GIT_LITERAL_PATHSPECS": "1"}
_GIT_TIMEOUT = 15.0
# Rows git alone contributes (the chat's own are never cut).
MAX_OTHERS = 200
_BINARY = re.compile(r"^(Binary files .* differ|GIT binary patch)$", re.M)
# Statuses with a diff against HEAD.
_HEAD_DIFF = ("modified", "renamed", "deleted")
# How the workspace engine's ``stat`` says a path isn't there (local.py).
_MISSING = "No such file or directory: "

# The chat's files as their kept versions count them: given the rows found
# and the paths gone, the rows it counted (``base="version"``, a gone one as
# ``deleted``; None for one that is no change of the chat's, left out) and
# whether a byte budget left some uncounted.
CountFn = Callable[
    [WorkspaceSession, dict[str, ChangedFile], list[str]],
    Awaitable[tuple[dict[str, ChangedFile | None], bool]],
]


@dataclass(frozen=True)
class GitEntry:
    """One ``git status`` record, workspace-relative."""

    path: str
    status: str
    is_dir: bool = False
    old_path: str | None = None


async def _git(session: WorkspaceSession, args: str) -> CommandResult:
    return await session.run(f"git {args}", env=_GIT_ENV, timeout=_GIT_TIMEOUT)


async def git_prefix(session: WorkspaceSession) -> str | None:
    """The root's place in its repository (``""`` at the top, ``"sub/"``
    below it), or ``None`` when the root is not in a git work tree."""
    try:
        result = await _git(session, "rev-parse --show-prefix")
    except WorkspaceDisconnectedError:
        raise  # the host is gone: that is the answer, not "no git"
    except WorkspaceError:  # a view without git=True, an executor refusing
        return None
    return result.stdout.strip() if result.ok else None


def _under(path: str, prefix: str) -> str | None:
    """A repository-relative path as the workspace names it, or ``None``
    outside the workspace."""
    if not prefix:
        return path
    return path[len(prefix) :] if path.startswith(prefix) else None


def _status_of(xy: str) -> str:
    if xy == "??":
        return "untracked"
    if "D" in xy:
        return "deleted"
    if xy[0] in "RC":
        return "renamed"
    if xy[0] == "A":
        return "added"
    return "modified"


def parse_status(out: str, prefix: str) -> list[GitEntry]:
    """``git status --porcelain=v1 -z`` records (paths repository-relative)."""
    records = out.split("\0")
    entries: list[GitEntry] = []
    i = 0
    while i < len(records):
        rec = records[i]
        i += 1
        if len(rec) < 4 or rec[2] != " ":
            continue  # the trailing empty record
        xy, raw = rec[:2], rec[3:]
        old = None
        if xy[0] in "RC" and i < len(records):  # `XY new\0old\0`
            old = _under(records[i], prefix)
            i += 1
        path = _under(raw, prefix)
        if not path:
            continue
        is_dir = path.endswith("/")  # an untracked directory, folded
        entries.append(GitEntry(path.rstrip("/"), _status_of(xy), is_dir, old))
    return entries


def parse_numstat(out: str, prefix: str) -> dict[str, tuple[int, int]]:
    """``git diff --numstat -z`` as ``{path: (added, removed)}``; binary
    files (``-``) are left out."""
    records = out.split("\0")
    counts: dict[str, tuple[int, int]] = {}
    i = 0
    while i < len(records):
        added, _, rest = records[i].partition("\t")
        removed, _, path = rest.partition("\t")
        i += 1
        if not path and i + 1 < len(records):  # a rename: `a\tr\t\0old\0new`
            path = records[i + 1]
            i += 2
        rel = _under(path, prefix) if path else None
        if rel and added.isdigit() and removed.isdigit():
            counts[rel] = (int(added), int(removed))
    return counts


async def _readable(session: WorkspaceSession, path: str) -> bool:
    """Whether the view may read ``path`` without asking — what the panel
    shows is never more than the agent could read unasked."""
    verdict = session.decide_path(path)
    if inspect.isawaitable(verdict):  # a remote session asks its host
        verdict = await verdict
    return verdict.action == "allow"


async def _stat_touched(
    session: WorkspaceSession, paths: list[str]
) -> tuple[dict[str, ChangedFile], list[str]]:
    """The chat's writes that are still there to show, by workspace path,
    and the readable ones that are gone."""

    async def one(path: str) -> ChangedFile | str | None:
        try:
            if not await _readable(session, path):
                return None
            entry = await session.stat(path)
        except FileNotFoundError as exc:
            # As the engine resolved it (`./a`, an absolute path inside the
            # root: `a`), named in the error's text only.
            text = str(exc)
            return text.removeprefix(_MISSING) if text.startswith(_MISSING) else path
        except (OSError, PermissionDeniedError):
            return None  # never the panel's to show
        if entry.is_dir:
            return None
        return ChangedFile(
            path=entry.path,
            touched=True,
            size=entry.size,
            mtime=entry.mtime,
        )

    found = await asyncio.gather(*(one(p) for p in dict.fromkeys(paths)))
    files = {f.path: f for f in found if isinstance(f, ChangedFile)}
    return files, [p for p in found if isinstance(p, str)]


async def _shown(session: WorkspaceSession, entries: list[GitEntry]) -> list[GitEntry]:
    """The entries the list may show: those readable unasked."""
    ok = await asyncio.gather(*(_readable(session, e.path) for e in entries))
    return [e for e, yes in zip(entries, ok) if yes]


async def _unfold(
    session: WorkspaceSession,
    prefix: str,
    entries: list[GitEntry],
    held: list[GitEntry],
) -> list[GitEntry]:
    """``entries`` with each of the ``held`` untracked directories — folded
    ones that hold the chat's own files — replaced by the files inside it.
    The chat's own then list once, as theirs, and a directory of nothing
    else (an ``uploads/``) leaves the other group altogether. One more
    ``git status``, run only when such a directory exists; a list it can't
    give whole keeps the fold."""
    full = await _git(session, "status --porcelain=v1 -z --untracked-files=all -- .")
    if not full.ok or full.truncated:
        return entries
    dirs = tuple(f"{e.path}/" for e in held)
    inside = [
        e
        for e in parse_status(full.stdout, prefix)
        if e.status == "untracked" and e.path.startswith(dirs)
    ]
    return [e for e in entries if e not in held] + await _shown(session, inside)


async def list_changes(
    session: WorkspaceSession,
    touched_paths: list[str],
    count: CountFn | None = None,
) -> WorkspaceChanges:
    """The change list: the chat's own files, newest first, then what else
    git sees uncommitted under the root. ``count`` counts the chat's files
    from their kept versions; the rest fall back to ``HEAD`` (or nothing)."""
    touched, gone = await _stat_touched(session, touched_paths)
    counted, uncounted = await count(session, touched, gone) if count else ({}, False)
    for path, row in counted.items():
        if row is None:
            touched.pop(path, None)
        else:
            touched[path] = row
    prefix = await git_prefix(session)
    if prefix is None:
        files = sorted(touched.values(), key=lambda f: f.mtime or 0.0, reverse=True)
        return WorkspaceChanges(git=False, files=files, uncounted=uncounted)

    status, numstat = await asyncio.gather(
        _git(session, "status --porcelain=v1 -z --untracked-files=normal -- ."),
        _git(session, "diff --numstat -z HEAD -- ."),
    )
    entries = parse_status(status.stdout, prefix) if status.ok else []
    # No HEAD yet (a repository without a commit): no counts, every file new.
    counts = parse_numstat(numstat.stdout, prefix) if numstat.ok else {}

    entries = await _shown(session, entries)
    held = [
        e
        for e in entries
        if e.is_dir and any(p.startswith(f"{e.path}/") for p in touched)
    ]
    if held:
        entries = await _unfold(session, prefix, entries, held)
    by_path = {e.path: e for e in entries}
    new_dirs = [e.path + "/" for e in entries if e.is_dir]

    def with_git(f: ChangedFile, e: GitEntry | None) -> ChangedFile:
        if f.base == "version":  # counted from the chat's own kept version
            return f
        added, removed = counts.get(f.path, (None, None))
        if e is None:  # inside an untracked directory, or unchanged
            inside = any(f.path.startswith(d) for d in new_dirs)
            return f.model_copy(update={"status": "untracked" if inside else None})
        return f.model_copy(
            update={
                "status": e.status,
                "old_path": e.old_path,
                "added": added,
                "removed": removed,
                "base": "head" if added is not None or e.status in _HEAD_DIFF else None,
            }
        )

    mine = sorted(
        (with_git(f, by_path.get(f.path)) for f in touched.values()),
        key=lambda f: f.mtime or 0.0,
        reverse=True,
    )
    others = [
        with_git(ChangedFile(path=e.path, is_dir=e.is_dir), e)
        for e in sorted(entries, key=lambda e: e.path)
        if e.path not in touched
    ]
    truncated = len(others) > MAX_OTHERS or status.truncated
    return WorkspaceChanges(
        git=True,
        truncated=truncated,
        files=mine + others[:MAX_OTHERS],
        uncounted=uncounted,
        head=numstat.ok,
    )


def _clip(text: str, limit: int) -> tuple[str, bool]:
    """``text`` cut to whole lines within ``limit`` characters."""
    if len(text) <= limit:
        return text, False
    cut = text.rfind("\n", 0, limit)
    return text[: cut + 1 if cut > 0 else limit], True


async def file_diff(
    session: WorkspaceSession,
    path: str,
    *,
    limit: int,
    old: str | None = None,
    windows: bool = False,
) -> WorkspaceDiff | None:
    """``path`` against ``HEAD`` as unified text, or ``None`` outside a git
    work tree (or before its first commit). ``old`` is a rename's former
    path: with both named, git diffs the move instead of a new file.
    ``windows``: the command runs under cmd.exe, which knows no ``'``."""
    prefix = await git_prefix(session)
    if prefix is None:
        return None
    quote = (lambda p: subprocess.list2cmdline([p])) if windows else shlex.quote
    paths = " ".join(quote(p) for p in (path, old) if p)
    # A pathspec may name a directory (`.`, `src`): git then diffs every file
    # under it, a denied one too. Each file the diff would carry is judged
    # first, as the change list judges what it lists — with renames split, so
    # a denied file moved to a readable name is judged by both (its deleted
    # lines would otherwise show under the new one).
    names = await _git(session, f"diff --no-renames --name-only -z HEAD -- {paths}")
    if not names.ok:
        return None
    if names.truncated:  # a list cut in the middle can't vouch for what it lost
        raise PermissionDeniedError("too many files to check for a diff")
    for name in filter(None, names.stdout.split("\0")):
        rel = _under(name, prefix)
        if rel is None or not await _readable(session, rel):
            raise PermissionDeniedError(f"{rel or name} is not readable")
    result = await _git(session, f"diff -M --no-ext-diff --no-textconv HEAD -- {paths}")
    if not result.ok:
        return None
    if _BINARY.search(result.stdout):
        return WorkspaceDiff(path=path, diff="", binary=True)
    diff, truncated = _clip(result.stdout, limit)
    return WorkspaceDiff(path=path, diff=diff, truncated=truncated or result.truncated)
