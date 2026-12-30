"""Local filesystem-backed workspace session.

A :class:`LocalWorkspaceSession` is the single enforcement point for the
workspace policy's path ACL: every file operation resolves its path (symlinks
followed) and asks :meth:`~lovia.workspace.policy.WorkspacePolicy.decide_path`
— ``deny`` raises here, ``ask`` passes because the tool layer has already
routed it through the approval channel (the same split ``run`` uses for
command decisions). It is **not** an OS security boundary: an allowed shell
command runs as the host user. Hard isolation needs a sandboxed executor or
backend implementing the same protocols.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import glob
import hashlib
import logging
import os
import platform
import re
import signal
import stat as stat_module
import subprocess
import tempfile
import time
import uuid
import weakref
from collections import deque
from dataclasses import dataclass, field, replace
from fnmatch import fnmatch
from functools import partial
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Callable,
    Iterable,
    Iterator,
    Literal,
    Mapping,
    Sequence,
    TypeVar,
)

from ..exceptions import UserError
from .command_guard import extract_path_claims
from .errors import (
    FileTooLargeError,
    PermissionDeniedError,
    WorkspaceClosedError,
    WorkspaceError,
)
from .paths import (
    FOLD_CASE,
    ResolvedPath,
    private_temp_base,
    private_temp_dir,
    resolve_path,
)
from .policy import FileOp, PathRule, Verdict, WorkspacePolicy, merge_verdicts

if TYPE_CHECKING:
    from .protocol import ShellExecutor
from .types import (
    ClippedList,
    CommandResult,
    DirEntry,
    EditResult,
    FileBytes,
    FileChange,
    FileContent,
    GrepMatch,
    InstructionFile,
    ProcessChunk,
    ProcessOutput,
    ProcessStart,
    ProcessStatus,
    RootFacts,
    WorkspaceLimits,
)

__all__ = ["LocalWorkspaceSession"]

logger = logging.getLogger(__name__)

# Host env vars passed to shell commands by default: a minimal, non-secret
# base (a working PATH/locale) that deliberately excludes credentials —
# API keys, tokens — living in the parent process's environment. Widen with
# inherit_env=True, or pass specific vars via env=.
_ENV_PASSTHROUGH = frozenset(
    {"PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TERM", "TZ", "TMPDIR"}
)
# Winsock expands %SystemRoot% to load mswsock.dll; stripping it can make
# even socket.socket() fail with WinError 10106. Keep Windows' shell and
# temp-directory plumbing too, plus the HOME/USER equivalents
# (Path.home() and getpass.getuser() need them) and the standard folders
# tools locate themselves by — paths and names only, never secrets.
_WINDOWS_ENV_PASSTHROUGH = frozenset(
    {
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "USERNAME",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
    }
)


# Binary/encoding sniffing shared by read_text and grep. A NUL in the leading
# bytes is git's text-vs-binary test; the replacement-character ratio catches
# what NUL can't — text in a legacy encoding (GBK, Latin-1) that decodes to
# mojibake rather than failing outright.
_BINARY_SNIFF_BYTES = 1024
_ENCODING_SNIFF_CHARS = 4096
_MAX_REPLACEMENT_RATIO = 0.10


def _looks_binary(data: bytes) -> bool:
    return b"\0" in data[:_BINARY_SNIFF_BYTES]


def clip_text(
    text: str,
    limit: int,
    *,
    hint: str = "",
    keep_tail: bool = False,
) -> tuple[str, bool]:
    """Clip ``text`` to roughly ``limit`` characters with an explicit notice.

    Returns ``(clipped_text, truncated)``. When ``keep_tail`` is True the
    head and tail halves are kept with the notice in between (useful for
    shell output where exit diagnostics sit at the end); otherwise only the
    head is kept and the notice is appended.
    """
    if len(text) <= limit:
        return text, False
    omitted_note = f"showing {limit} of {len(text)} chars"
    notice = f"\n[... truncated: {omitted_note}.{' ' + hint if hint else ''}]\n"
    if limit <= 0:
        return notice.strip(), True
    if keep_tail:
        head = limit // 2
        tail = limit - head
        return text[:head] + notice + text[-tail:], True
    return text[:limit] + notice.rstrip("\n"), True


def _has_tool_table(text: str, tool: str) -> bool:
    """True if ``pyproject.toml`` declares a ``[tool.<tool>]`` table (or a
    sub-table like ``[tool.<tool>.sources]``).

    Line-anchored on purpose: a real TOML header is the first non-space token
    on its line, so this won't fire on the tool name buried in a comment or a
    string value. ``[tool.uvicorn]`` doesn't match ``uv`` — the ']' / '.' after
    the name is part of the compared prefix.
    """
    head, sub = f"[tool.{tool}]", f"[tool.{tool}."
    return any(
        (s := line.strip()).startswith(head) or s.startswith(sub)
        for line in text.splitlines()
    )


def _python_pkg_flavor(root: Path) -> Literal["uv", "poetry", "pip"]:
    """Which Python package manager owns this workspace: 'uv', 'poetry', 'pip'.

    Read from lockfiles and ``pyproject.toml`` markers so the shell guidance
    names the tool that actually works here. The stakes are highest for uv:
    ``uv venv`` deliberately omits pip, so a generic "python/pip resolve to the
    venv" story sends the model down three dead ends ('.venv/bin/pip' missing,
    'python -m pip' with no pip module, host pip with a broken interpreter).
    Lockfiles are the strongest signal; a ``[tool.<mgr>]`` table is the
    fallback for a project that hasn't locked yet.
    """
    if (root / "uv.lock").is_file():
        return "uv"
    if (root / "poetry.lock").is_file():
        return "poetry"
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            text = pyproject.read_text("utf-8", "ignore")
        except OSError:
            return "pip"
        if _has_tool_table(text, "uv"):
            return "uv"
        if _has_tool_table(text, "poetry"):
            return "poetry"
    return "pip"


def root_facts(root: Path, *, writes: bool = True) -> RootFacts:
    """What the workspace prompt needs to know about ``root`` (resolved).

    Here, next to the session, because it reads the root's filesystem: a
    backend whose files are elsewhere asks for it where they are. Only a
    workspace that ``writes`` gets (and makes) a scratch folder.
    """
    scratch = scratch_dir(root) if writes else None
    return RootFacts(
        name=root.name or str(root),
        path=root.as_posix(),
        git=_git_level((root, *root.parents)) is not None,
        python=_python_pkg_flavor(root),
        system=platform.system(),
        scratch=scratch.as_posix() if scratch else "",
    )


def scratch_dir(root: Path) -> Path | None:
    """Where the agent at ``root`` (resolved) keeps scratch files: a folder
    of its own under this host's :func:`private_temp_dir`, one per root,
    outside the root so nothing lands in the user's project, and left to the
    system's temp cleaning. Made here; ``None`` when it can't be, or when the
    temp directory is itself in the root (a project's own ``TMPDIR``)."""
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:12]
    try:
        if private_temp_base().is_relative_to(root):
            return None
        folder = private_temp_dir() / "scratch" / key
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        return None
    return folder


def with_scratch(policy: WorkspacePolicy, scratch: Path | None) -> WorkspacePolicy:
    """``policy`` with the scratch folder readable, and writable as the root
    is (``ask`` asks, a read-only workspace gets none). Its rules go after
    the deployer's ``path_rules``, so one of those that names the folder
    still wins; ``denied_paths`` and the baseline bind it as everywhere."""
    if scratch is None or policy.write == "deny":
        return policy
    # Patterns are globs: a `[` in the temp path must match itself.
    where = glob.escape(scratch.as_posix())
    rules = (
        PathRule(where, "allow", ops=frozenset({"read"})),
        PathRule(where, policy.write, ops=frozenset({"write"})),
    )
    return replace(policy, path_rules=(*policy.path_rules, *rules))


def _git_level(ups: tuple[Path, ...]) -> int | None:
    """Index of the first of ``ups`` holding a ``.git`` (a worktree's or
    submodule's *file* too), or None outside any repository."""
    # os.path, not Path: its checks answer False on any OSError (EACCES too).
    return next((i for i, d in enumerate(ups) if os.path.exists(d / ".git")), None)


INSTRUCTIONS_FILES: tuple[str, ...] = ("AGENTS.md",)
"""A directory's project instructions, by convention; the first one present."""
INSTRUCTIONS_MAX_BYTES = 256 * 1024
"""The most project instructions that load, all files together."""


def instruction_files(root: Path, policy: WorkspacePolicy) -> list[InstructionFile]:
    """The project instructions for a chat in ``root``, outermost first.

    One file per directory from the Git root (the first one up that holds a
    ``.git``, a worktree's file too) down to ``root``; ``root``'s alone when
    there is none. The walk starts from the resolved root, so its ancestors
    are real directories. Each file is judged where it resolves to, by the
    explicit rules only: the defaults decide what the agent may explore, not
    what loads as its instructions, but a rule hiding a credential store
    must hide it from the prompt too, however the file links there. Files
    fill :data:`INSTRUCTIONS_MAX_BYTES` from ``root`` outwards; one that
    does not fit is left out whole.
    """
    root = root.resolve()
    ups = (root, *root.parents)
    top = _git_level(ups) or 0
    room = INSTRUCTIONS_MAX_BYTES
    found: list[InstructionFile] = []
    for level, d in enumerate(ups[: top + 1]):
        for name in INSTRUCTIONS_FILES:
            path = d / name
            try:
                real = path.resolve()
            except (OSError, RuntimeError):  # a link loop
                continue
            if not os.path.isfile(real):
                continue
            text, skipped = "", ""
            if _rule_hides(policy, real, root):
                skipped = "a workspace rule covers it"
            else:
                try:
                    with real.open("rb") as fh:
                        data = fh.read(room + 1)  # bounds memory too
                except OSError as exc:
                    skipped = f"cannot read it: {exc}"
                else:
                    if len(data) > room:
                        skipped = (
                            f"instructions are limited to "
                            f"{INSTRUCTIONS_MAX_BYTES:,} bytes in all"
                        )
                    else:
                        room -= len(data)
                        text = data.decode("utf-8", errors="replace")
            found.append(
                InstructionFile(
                    path=path.as_posix(), level=level, text=text, skipped=skipped
                )
            )
            break
    return found[::-1]


def _rule_hides(policy: WorkspacePolicy, real: Path, root: Path) -> bool:
    try:
        rel: str | None = real.relative_to(root).as_posix()
    except ValueError:
        rel = None
    abs_posix = real.as_posix()
    if not policy.rule_bound(rel=rel, abs_posix=abs_posix, op="read"):
        return False
    # A rule decides, and only an explicit allow lets the file through.
    return policy.decide_path(rel=rel, abs_posix=abs_posix, op="read").action != "allow"


def _has_hidden_segment(rel: str) -> bool:
    return any(seg.startswith(".") for seg in rel.split("/") if seg)


_GIT_TIMEOUT = 10.0

# Whether lstat (and os.path.islink) see every link that redirects a path.
# Not on Windows: a directory junction reads as a plain directory to both,
# so there only resolve() finds where a path really leads.
_LSTAT_SEES_LINKS = os.name != "nt"


def _git(base: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    # No fsmonitor: a repository's own config must not run a hook on search.
    # No optional locks: never take the index lock from the agent's own git.
    return subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-C", str(base), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_GIT_TIMEOUT,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
    )


def _git_files(base: Path) -> list[str] | None:
    """The files a search under ``base`` covers, as git sees them.

    Tracked files plus untracked ones no ignore rule excludes, as
    ``base``-relative POSIX paths, unordered. ``None`` means "walk the tree
    instead": ``base`` is not in a work tree, git is missing, fails or times
    out — or ``base`` itself is ignored, since naming an ignored directory
    is asking to search it. A directory git lists whole (a submodule, a
    nested repository) is expanded the same way, so its files stay
    searchable; entries gone from disk (deleted, not committed) are dropped,
    and so are entries under a directory that is now a symlink — the index
    still lists ``pkg/x`` after ``pkg`` became a link out of the root, and
    no later check sees a symlinked *parent*. The walk never enters one.
    """
    linked: dict[str, bool] = {}  # directory → it or an ancestor is a symlink

    def under_link(rel: str) -> bool:
        head = rel.rpartition("/")[0]
        if not head:
            return False
        if head not in linked:
            linked[head] = under_link(head) or os.path.islink(base / head)
        return linked[head]

    try:
        if _git(base, "check-ignore", "-q", ".").returncode != 1:
            return None
        out = _git(base, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    files: list[str] = []
    for raw in set(out.stdout.split(b"\0")):
        rel = os.fsdecode(raw).rstrip("/")
        if rel in ("", ".") or under_link(rel):  # "./": uninitialized submodule
            continue
        try:
            mode = os.lstat(base / rel).st_mode
        except OSError:
            continue
        if not stat_module.S_ISDIR(mode):
            files.append(rel)
            continue
        inner = _git_files(base / rel)
        if inner is None:
            return None
        files.extend(f"{rel}/{name}" for name in inner)
    return files


def _walk_order(rel: str) -> list[tuple[bool, str]]:
    """Sort key reproducing ``os.walk``'s sorted top-down order: a
    directory's files first, then each subdirectory's tree, by name."""
    *dirs, name = rel.split("/")
    return [(True, d) for d in dirs] + [(False, name)]


def _glob_match(parts: Sequence[str], segs: Sequence[str]) -> bool:
    """``Path.glob`` matching of one path's segments; ``**`` spans zero or more."""
    if not segs:
        return not parts
    if segs[0] == "**":
        return any(_glob_match(parts[i:], segs[1:]) for i in range(len(parts) + 1))
    return (
        bool(parts) and fnmatch(parts[0], segs[0]) and _glob_match(parts[1:], segs[1:])
    )


def _glob_listed(files: list[str], pattern: str) -> list[str]:
    """``files`` and their directories matching a glob ``pattern``, sorted.

    Directories come from the files' ancestors, so an ignored one never
    shows — nor an empty one (git tracks no directories). A trailing ``/``
    keeps directories only, as ``Path.glob`` does.
    """
    dirs: set[str] = set()
    for rel in files:
        head = rel.rpartition("/")[0]
        while head and head not in dirs:
            dirs.add(head)
            head = head.rpartition("/")[0]
    segs = Path(pattern).parts
    pool = dirs if pattern.endswith(("/", os.sep)) else dirs.union(files)
    return sorted(rel for rel in pool if _glob_match(rel.split("/"), segs))


def _venv_bin_dir(root: Path) -> tuple[Path, Path] | None:
    """Locate a root-level virtualenv: ``(venv dir, its bin dir)``, or None.

    Checks the conventional names most-specific-first, accepting a directory
    only when *this host's* interpreter lives at the expected spot. So a
    directory that merely shares the name never hijacks PATH — and neither
    does a stale cross-OS venv (a Windows layout on POSIX, or vice versa),
    whose interpreter this host can't run: recognizing it would set
    VIRTUAL_ENV and prepend a bin dir that ``python`` never resolves into,
    leaving a misleading half-activation.
    """
    bin_name, exe = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    for name in (".venv", "venv"):
        venv = root / name
        if (venv / bin_name / exe).exists():
            return venv, venv / bin_name
    return None


class _OutputRing:
    """The newest output of one background process, at most ``cap`` chars.

    Addressed by absolute offset: characters since the process started, which
    stay valid while older text is dropped. Any number of readers page with
    :meth:`read`; the model's reads (:meth:`take`) have a cursor of their own.
    Single-threaded by construction (only touched from the event loop), so no
    locking.
    """

    __slots__ = ("_cap", "_parts", "_start", "end", "cursor", "_unread_only")

    def __init__(self, cap: int) -> None:
        self._cap = max(0, cap)
        self._parts: deque[str] = deque()
        # Offset of the first part, which may reach back past ``base``: parts
        # are dropped whole, so an append never copies one.
        self._start = 0
        self.end = 0
        self.cursor = 0
        self._unread_only = False

    @property
    def base(self) -> int:
        """Offset of the oldest character still held."""
        return max(self._start, self.end - self._cap)

    def append(self, text: str) -> None:
        if not text:
            return
        # A process printing line by line must not leave a string per line.
        if self._parts and len(self._parts[-1]) + len(text) <= _RING_MERGE_CHARS:
            self._parts[-1] += text
        else:
            self._parts.append(text)
        self.end += len(text)
        base = self.base
        while self._parts and self._start + len(self._parts[0]) <= base:
            self._start += len(self._parts.popleft())

    def read(self, after: int, limit: int) -> tuple[str, int]:
        """Up to ``limit`` characters from ``after``, or from ``base`` when
        that is later; and the offset that follows them."""
        lo = min(max(after, self.base), self.end)
        hi = min(self.end, lo + max(0, limit))
        out, at = [], self._start
        for part in self._parts:
            if at >= hi:
                break
            if at + len(part) > lo:
                out.append(part[max(0, lo - at) : hi - at])
            at += len(part)
        return "".join(out), hi

    def take(self, limit: int) -> tuple[str, bool]:
        """The newest ``limit`` characters past the cursor, which moves to the
        end; and whether older unread text was left out."""
        lo = max(self.cursor, self.base, self.end - max(0, limit))
        dropped = lo > self.cursor
        text, self.cursor = self.read(lo, self.end - lo)
        if self._unread_only:
            self._keep(self.end)
        return text, dropped

    def keep_unread(self, limit: int) -> None:
        """Hold only what a :meth:`take` has yet to return, from now on."""
        self._unread_only = True
        self._keep(max(self.cursor, self.base, self.end - max(0, limit)))

    def _keep(self, after: int) -> None:
        text, _ = self.read(after, self.end - after)
        self._parts = deque([text] if text else [])
        self._start = after

    def last_line(self) -> str:
        tail, _ = self.read(self.end - _LAST_LINE_WINDOW, _LAST_LINE_WINDOW)
        # splitlines() also splits at "\r": of a redrawn progress bar, the
        # latest state.
        lines = [line for line in tail.splitlines() if line.strip()]
        return lines[-1].strip()[:_LAST_LINE_CHARS] if lines else ""


# Appends are merged into the newest part up to this size.
_RING_MERGE_CHARS = 4096
# How far back last_line() looks, and how much of the line it returns.
_LAST_LINE_WINDOW = 4096
_LAST_LINE_CHARS = 300

# How long a finished process keeps its whole buffer, for a UI to fetch,
# before it shrinks to what the model has not read.
_SHRINK_DELAY = 60.0


@dataclass
class _BackgroundProcess:
    """A session-owned background process and its output plumbing."""

    id: str
    command: str
    cwd: str
    proc: asyncio.subprocess.Process
    buffer: _OutputRing
    # How much of the buffer one model read returns at most.
    read_chars: int
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    # One task per output pipe, each draining it into ``buffer`` until EOF:
    # the merged pipe of a spawn, or the two a foreground command started
    # with. Always draining matters beyond bookkeeping: an unread pipe fills
    # up and blocks the process.
    pumps: list[asyncio.Task[None]] = field(default_factory=list, repr=False)
    # Waits for the pumps, then reaps the child.
    reader: asyncio.Task[None] = field(init=False, repr=False)
    # All the output is in ``buffer``. The reader finishes with the process,
    # which may go on after closing its output.
    drained: bool = False
    killed: bool = False
    # Whether a read/kill has delivered the exit to its caller. The per-turn
    # status reminder announces an exited process until this flips — sturdier
    # than notifying exactly once, which an injected (never persisted) entry
    # cannot promise across resumes.
    exit_seen: bool = False
    # Pending buffer shrink, see _SHRINK_DELAY.
    shrink: asyncio.TimerHandle | None = field(default=None, repr=False)

    @property
    def status(self) -> Literal["running", "exited", "killed"]:
        # returncode flips on its own (asyncio's child watcher reaps), so
        # exit is visible even before anyone awaits the reader.
        if self.proc.returncode is None:
            return "running"
        return "killed" if self.killed else "exited"

    def note_end(self) -> None:
        # Nothing calls back at the exit itself (asyncio's wait() also waits
        # for the pipes), so it is timed when first noticed: at the latest by
        # the reader, which in the usual case finishes right after it.
        if self.ended_at is None and self.proc.returncode is not None:
            self.ended_at = time.time()

    def shrink_later(self) -> None:
        self.shrink = asyncio.get_running_loop().call_later(
            _SHRINK_DELAY, self.buffer.keep_unread, self.read_chars
        )

    def release(self) -> None:
        """Let go of the tasks and timers that run for this process."""
        self.reader.cancel()
        for pump in self.pumps:
            pump.cancel()
        if self.shrink is not None:
            self.shrink.cancel()

    def passive_status(self) -> ProcessStatus:
        self.note_end()
        return ProcessStatus(
            process_id=self.id,
            command=self.command,
            status=self.status,
            exit_code=self.proc.returncode,
            exit_seen=self.exit_seen,
            cwd=self.cwd,
            started_at=self.started_at,
            ended_at=self.ended_at,
            output_chars=self.buffer.end,
            output_closed=self.drained,
            last_line=self.buffer.last_line(),
        )

    def snapshot(self) -> ProcessOutput:
        """Take the unread output into a read result with current status."""
        self.note_end()
        output, dropped = self.buffer.take(self.read_chars)
        status = self.status
        if status != "running":
            self.exit_seen = True
        return ProcessOutput(
            process_id=self.id,
            status=status,
            exit_code=self.proc.returncode,
            output=output,
            truncated=dropped,
        )


@dataclass
class LocalWorkspaceSession:
    """A workspace session rooted at a local directory."""

    root: str | Path
    policy: WorkspacePolicy = field(default_factory=WorkspacePolicy)
    env: Mapping[str, str] | None = None
    shell_timeout: float | None = 300.0
    limits: WorkspaceLimits = field(default_factory=WorkspaceLimits)
    inherit_env: bool = False
    # Optional OS-sandboxing strategy for shell commands; None spawns the
    # command directly as the host user. See protocol.ShellExecutor.
    executor: "ShellExecutor | None" = None
    id: str = field(default_factory=lambda: f"local-{uuid.uuid4().hex[:8]}")
    _root: Path = field(init=False, repr=False)
    # The root as a POSIX prefix ending in "/": what a path under it starts with.
    _root_prefix: str = field(init=False, repr=False)
    _closed: bool = field(default=False, init=False, repr=False)
    # The scratch folder (scratch_dir), made the first time a policy that
    # writes is judged; then the policy as judged, keyed by the `policy` it
    # was built from (see _acl).
    _scratch: Path | None = field(default=None, init=False, repr=False)
    _scratch_made: bool = field(default=False, init=False, repr=False)
    _judged: "tuple[WorkspacePolicy, WorkspacePolicy] | None" = field(
        default=None, init=False, repr=False
    )
    # Per-path write locks keyed by _path_key, so a symlink and its target
    # (and, where the volume ignores case, every spelling) share one lock.
    # Weak-valued so an entry disappears once no in-flight
    # operation references its lock — the map can't grow without bound across
    # a long-lived session.
    _locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = field(
        default_factory=weakref.WeakValueDictionary, init=False, repr=False
    )
    _locks_guard: asyncio.Lock = field(
        default_factory=asyncio.Lock, init=False, repr=False
    )
    # The stale-edit baselines: (st_mtime_ns, st_size) of each file as this
    # session last read or wrote it, keyed like _locks. See _refuse_stale.
    _seen: "dict[str, tuple[int, int]]" = field(
        default_factory=dict, init=False, repr=False
    )
    # Live subprocesses, so close() (and only close()) can reap strays; each
    # run() also kills its own process on every exit path, including
    # cancellation.
    _procs: "set[asyncio.subprocess.Process]" = field(
        default_factory=set, init=False, repr=False
    )
    # Background processes by process_id. Entries survive exit as cheap
    # tombstones (see _SHRINK_DELAY) so a read after exit reports the outcome
    # instead of "unknown id"; the whole registry dies with the session.
    _bg: "dict[str, _BackgroundProcess]" = field(
        default_factory=dict, init=False, repr=False
    )

    def __post_init__(self) -> None:
        root = Path(self.root).expanduser().resolve()
        if not root.is_dir():
            raise UserError(
                f"Workspace root does not exist: {root}",
                hint="Point Workspace.local(root=...) at an existing directory.",
            )
        self._root = root
        posix = root.as_posix()
        self._root_prefix = posix if posix.endswith("/") else posix + "/"

    def set_policy(self, policy: WorkspacePolicy) -> None:
        """Judge every later operation by ``policy``.

        The session keeps its processes, locks and root: this is how a
        serving layer changes a conversation's permissions without killing
        the dev server it started. Safe mid-run: every later gate judges by
        ``policy``, while an operation already past its gate is not
        re-judged. The tools a run was given stay as they were.
        """
        self.policy = policy

    @property
    def _acl(self) -> WorkspacePolicy:
        """``policy`` as every path and command is judged: with the scratch
        folder (:func:`with_scratch`). Rebuilt when ``policy`` is replaced."""
        judged = self._judged
        if judged is None or judged[0] is not self.policy:
            if self.policy.write != "deny" and not self._scratch_made:
                self._scratch, self._scratch_made = scratch_dir(self._root), True
            judged = (self.policy, with_scratch(self.policy, self._scratch))
            self._judged = judged
        return judged[1]

    def _remake_scratch(self, p: Path) -> None:
        """Before a write into the scratch folder: its private base vouched
        for again (:func:`scratch_dir`) — the system's temp cleaning may have
        removed it since, and someone else made it again — and the folder made
        again privately, never by the write's ``mkdir`` with the umask's modes."""
        scratch = self._scratch
        if scratch is None or not p.is_relative_to(scratch):
            return
        if scratch_dir(self._root) != scratch:
            raise PermissionDeniedError(
                f"The scratch folder is not private to this account: {scratch.as_posix()}"
            )

    async def __aenter__(self) -> "LocalWorkspaceSession":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        self._closed = True
        procs, self._procs = list(self._procs), set()
        bgs, self._bg = list(self._bg.values()), {}
        for proc in procs:
            _kill_process_group(proc)
        for bp in bgs:
            # Idempotent with an earlier kill_process: killing an already
            # dead group is suppressed inside _kill_process_group.
            _kill_process_group(bp.proc)
            bp.release()
        # One by one is fine: once a reap has sat out its grace period, every
        # other killed shell has exited too and its wait() returns at once.
        for proc in procs:
            await _reap(proc)
        for bp in bgs:
            await _reap(bp.proc)
        if bgs:
            # Let the cancelled readers finish unwinding so no task outlives
            # the session; return_exceptions collects their CancelledError.
            await asyncio.gather(
                *(task for bp in bgs for task in (bp.reader, *bp.pumps)),
                return_exceptions=True,
            )

    # ------------------------------------------------------------------ #
    # Decisions
    # ------------------------------------------------------------------ #

    def decide_path(self, path: str, *, write: bool = False) -> Verdict:
        """Policy verdict for one path (used by the tools' permission predicates)."""
        rp = resolve_path(self._root, path)
        op: FileOp = "write" if write else "read"
        return self._acl.decide_path(rel=rp.rel, abs_posix=rp.abs_posix, op=op)

    def decide_command(self, command: str, cwd: str = ".") -> Verdict:
        """Combined verdict for a shell command: static rules ⊕ path guard.

        The static :meth:`WorkspacePolicy.decide_command` verdict is merged
        (most restrictive wins) with a path-ACL verdict for the working
        directory and for every path claim lexically extracted from the
        command (redirect targets as writes, path-looking arguments as
        reads). The extraction is advisory — see
        :mod:`lovia.workspace.command_guard` — but never *looser* than the
        static rules alone.
        """
        verdict = self._acl.decide_command(command)
        if verdict.action == "deny":
            return verdict
        # A command that asks anyway gains nothing from an argument's ask but
        # a reason the person need not weigh; one that would run unasked may
        # be writing where it reads (see WorkspacePolicy.decide_argument) —
        # the working directory included: a bare `pytest` or `ruff format`
        # writes there.
        allowed = verdict.action == "allow"

        def judge(rp: ResolvedPath, op: FileOp) -> Verdict:
            if op == "read" and allowed:
                return self._acl.decide_argument(rel=rp.rel, abs_posix=rp.abs_posix)
            return self._acl.decide_path(rel=rp.rel, abs_posix=rp.abs_posix, op=op)

        cwd_rp = resolve_path(self._root, cwd)
        verdicts: list[Verdict] = [verdict, judge(cwd_rp, "read")]
        for op, token in extract_path_claims(command):
            verdicts.append(judge(resolve_path(self._root, token, base=cwd_rp.abs), op))
        return merge_verdicts(*verdicts)

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #

    def _check_open(self) -> None:
        if self._closed:
            raise WorkspaceClosedError(f"Workspace session {self.id} is closed.")

    def _decide_or_raise(self, rp: ResolvedPath, op: FileOp) -> None:
        """Enforce the ACL: raise on ``deny``, pass ``allow`` and ``ask``.

        ``ask`` cannot be resolved here (approval is a runner concern); the
        tools gate it via ``permission``, so by the time a call reaches
        the session it has either been approved or comes from custom code
        using the session directly — which is gated the same way ``run``
        handles command decisions.
        """
        verdict = self._acl.decide_path(rel=rp.rel, abs_posix=rp.abs_posix, op=op)
        if verdict.action != "deny":
            return
        verb = "Writing" if op == "write" else "Reading"
        if rp.rel is None:
            raise PermissionDeniedError(
                f"{verb} outside the workspace is not permitted: {rp.display()}",
                hint=(
                    "Access beyond the workspace root is controlled by policy. "
                    "The user can grant it via Workspace.local(readable=[...] / "
                    "writable=[...]); otherwise work within the workspace."
                ),
            )
        if (
            op == "write"
            and self._acl.decide_path(
                rel=rp.rel, abs_posix=rp.abs_posix, op="read"
            ).action
            != "deny"
        ):
            # Reads pass but writes don't: a read-only workspace (or a
            # write-scoped rule), not a denied path.
            raise PermissionDeniedError(
                f"Workspace policy denies writing to {rp.display()!r}.",
                hint="Use mode='coding' (or a writable rule) to enable writes.",
            )
        raise PermissionDeniedError(
            f"Path {rp.display()!r} is denied by workspace policy: {verdict.reason}.",
        )

    def _resolve_checked(self, path: str, *ops: FileOp) -> ResolvedPath:
        rp = resolve_path(self._root, path)
        for op in ops:
            self._decide_or_raise(rp, op)
        return rp

    def _display_and_rel(self, p: Path) -> tuple[str, str | None]:
        """(display path, workspace-relative path or None) for ``p``."""
        # A prefix test settles the common case: Path.relative_to walks the
        # parents, and a bulk walk asks several times per entry. Anything
        # else (the root itself, a case-only mismatch on Windows) falls
        # through to it.
        posix = p.as_posix()
        if posix.startswith(self._root_prefix):
            rel = posix[len(self._root_prefix) :] or "."
            return rel, rel
        try:
            rel = p.relative_to(self._root).as_posix()
            return rel, rel
        except ValueError:
            return p.as_posix(), None

    def _read_hidden(self, p: Path, *, under_outside: bool) -> bool:
        """Whether a bulk walk (list / glob / grep) leaves ``p`` out.

        Anything short of ``allow`` is skipped — ``ask`` cannot be resolved
        mid-walk — with one exception: under an outside directory the walk
        was pointed at (``under_outside``), the *default* outside-root ``ask``
        is already answered, since the target itself was the operation's
        subject and got through the approval gate. A rule's ``ask`` or
        ``deny`` (``.env*``, a credential store) still hides the entry.
        """
        _, rel = self._display_and_rel(p)
        abs_posix = p.as_posix()
        verdict = self._acl.decide_path(rel=rel, abs_posix=abs_posix, op="read")
        if verdict.action == "allow":
            return False
        if verdict.action == "deny":
            return True
        if under_outside and rel is None:
            return self._acl.rule_bound(rel=rel, abs_posix=abs_posix, op="read")
        return True

    def _is_outside(self, p: Path) -> bool:
        return self._display_and_rel(p)[1] is None

    async def _lock_for(self, rp: ResolvedPath) -> asyncio.Lock:
        key = _path_key(rp)
        async with self._locks_guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[key] = lock
            return lock

    def _refuse_stale(self, rp: ResolvedPath) -> None:
        """Refuse to change a file that changed since this session last saw it.

        Call under the path's lock. No baseline passes: a file never read
        (or read before a restart) has nothing to be stale against.
        """
        seen = self._seen.get(_path_key(rp))
        if seen is None:
            return
        try:
            now: tuple[int, int] | None = _stamp(rp.abs.stat())
        except OSError:
            now = None
        if now == seen:
            return
        if now is None:
            raise WorkspaceError(
                f"{rp.display()} was deleted after it was last read.",
                hint=(
                    "Read it again to see its current state; write it only if "
                    "it should come back."
                ),
            )
        raise WorkspaceError(
            f"{rp.display()} changed after it was last read.",
            hint="Read it again and redo the change against what is there now.",
        )

    def _base_env(self) -> dict[str, str]:
        """Environment for shell commands.

        By default a minimal allowlist so commands get a working PATH/locale
        without inheriting the parent process's secrets (API keys, tokens).
        ``inherit_env=True`` passes the full host environment instead.

        Either way, a virtualenv at the workspace root (``.venv``/``venv``)
        is auto-activated: its bin dir is prepended to PATH so python/pip
        resolve there rather than in the host environment (which may well be
        the venv lovia itself runs in). Re-detected on every command — each
        run is a fresh process, so the model cannot keep a venv activated
        itself, and one it just created must take effect immediately.
        ``env=`` overrides merge after this and still win.
        """
        if self.inherit_env:
            env = dict(os.environ)
        else:
            windows = os.name == "nt"
            allowed = _ENV_PASSTHROUGH
            if windows:
                allowed = allowed | _WINDOWS_ENV_PASSTHROUGH
            env = {}
            for key, value in os.environ.items():
                # Windows environment names are case-insensitive; normalize
                # them like os.environ so the venv PATH handling below agrees.
                name = key.upper() if windows else key
                if name in allowed or name.startswith("LC_"):
                    env[name] = value
        found = _venv_bin_dir(self._root)
        if found is not None:
            venv_dir, bin_dir = found
            path = env.get("PATH")
            env["PATH"] = f"{bin_dir}{os.pathsep}{path}" if path else str(bin_dir)
            env["VIRTUAL_ENV"] = str(venv_dir)
            # As `activate` does — a lingering PYTHONHOME would override the
            # venv's interpreter paths.
            env.pop("PYTHONHOME", None)
        return env

    # ------------------------------------------------------------------ #
    # Files
    # ------------------------------------------------------------------ #

    async def read_text(
        self, path: str, *, start: int | None = None, end: int | None = None
    ) -> FileContent:
        self._check_open()
        rp = self._resolve_checked(path, "read")
        p = rp.abs
        if not p.is_file():
            # Seen gone: a write may now recreate it.
            self._seen.pop(_path_key(rp), None)
            raise WorkspaceError(f"Not a file: {rp.display()}")
        if start is not None and start < 1:
            raise WorkspaceError("start must be >= 1.")
        if end is not None and end < 1:
            raise WorkspaceError("end must be >= 1.")
        if start is not None and end is not None and end < start:
            raise WorkspaceError("end must be >= start.")

        def _read() -> FileContent:
            hint = "Use start/end to read the rest in pages."
            # Guard against loading a pathologically large file fully into
            # memory: read only a bounded prefix. Line ranges beyond that
            # prefix aren't reachable here — use the shell (e.g. sed -n) for
            # arbitrary ranges in very large files.
            # Bytes, not text mode: text mode's universal newlines would
            # silently normalize CRLF to LF, so the model would edit content
            # that does not match the file on disk.
            with p.open("rb") as fh:
                # The open file, before reading: the stale-edit baseline must
                # be the version read, never a change that lands after it.
                st = os.fstat(fh.fileno())
                oversized = st.st_size > self.limits.max_file_read_bytes
                raw = fh.read(self.limits.max_file_read_bytes if oversized else -1)
            # Refuse non-text instead of returning replacement-character soup:
            # it burns context (U+FFFD compresses terribly) and tells the model
            # nothing a targeted shell command wouldn't tell it better.
            if _looks_binary(raw):
                raise WorkspaceError(
                    f"Binary file: {rp.display()}",
                    hint=(
                        "read_file handles UTF-8 text only; inspect binary "
                        "content via the shell (file, xxd, sqlite3, ...)."
                    ),
                )
            text = raw.decode("utf-8", errors="replace")
            sample = text[:_ENCODING_SNIFF_CHARS]
            if sample.count("\ufffd") / max(len(sample), 1) > _MAX_REPLACEMENT_RATIO:
                raise WorkspaceError(
                    f"Not UTF-8 text: {rp.display()}",
                    hint=(
                        "the file likely uses a legacy encoding (e.g. GBK); "
                        "convert it via the shell, e.g. iconv -f gbk -t utf-8."
                    ),
                )
            if oversized:
                hint = (
                    "Large file: only its leading portion was read (line numbers "
                    "and total are for that portion). Use the shell, e.g. "
                    "sed -n, to read arbitrary ranges of very large files."
                )
            lines = text.splitlines(keepends=True)
            total = len(lines)
            start_line = start or 1
            end_line = end or total
            selected = "".join(lines[start_line - 1 : end_line])
            content, clipped = clip_text(
                selected, self.limits.max_file_read_chars, hint=hint
            )
            if oversized and selected and not clipped:
                # The byte cap cut the file mid-content, but the returned slice
                # still fit under the char cap, so clip_text added no notice.
                # Say so explicitly, or the model thinks it read the whole file.
                content = f"{content}\n[... {hint}]"
            # The whole file's, even for a page: an edit anywhere must see a
            # change anywhere.
            self._seen[_path_key(rp)] = _stamp(st)
            return FileContent(
                path=rp.display(),
                content=content,
                start=start_line,
                end=min(end_line, total),
                total_lines=total,
                truncated=clipped or end_line < total or oversized,
            )

        # Take the per-path lock so a read never observes a half-written file
        # (write_text/edit_text hold the same lock).
        lock = await self._lock_for(rp)
        async with lock:
            return await asyncio.to_thread(_read)

    async def stat(self, path: str) -> DirEntry:
        self._check_open()
        rp = self._resolve_checked(path, "read")

        def _stat() -> DirEntry:
            if not rp.abs.exists():
                raise FileNotFoundError(f"No such file or directory: {rp.display()}")
            return self._entry_for(rp.abs, is_dir=rp.abs.is_dir())

        return await asyncio.to_thread(_stat)

    async def read_instructions(self) -> list[InstructionFile]:
        """:func:`instruction_files` for this root, under this policy.

        A read outside the root that ``read_outside`` does not stop: it takes
        no path, so it can only reach the instructions files up the root's
        own Git tree.
        """
        self._check_open()
        return await asyncio.to_thread(instruction_files, self._root, self.policy)

    async def read_bytes(
        self,
        path: str,
        *,
        max_bytes: int | None = None,
        offset: int = 0,
        length: int | None = None,
    ) -> FileBytes:
        self._check_open()
        rp = self._resolve_checked(path, "read")
        p = rp.abs
        if not p.is_file():
            raise WorkspaceError(f"Not a file: {rp.display()}")
        if offset < 0 or (length is not None and length < 0):
            raise WorkspaceError("offset and length must be >= 0.")

        def _read() -> FileBytes:
            if max_bytes is not None:
                # Sized before reading, so the caller's cap also bounds memory.
                try:
                    size = p.stat().st_size
                except OSError as exc:
                    raise WorkspaceError(f"Cannot stat {rp.display()}: {exc}") from exc
                if size > max_bytes:
                    raise FileTooLargeError(
                        f"{rp.display()} is {size:,} bytes (limit {max_bytes:,} bytes)."
                    )
            with p.open("rb") as fh:
                fh.seek(offset)
                data = fh.read(-1 if length is None else length)
            return FileBytes(path=rp.display(), data=data)

        lock = await self._lock_for(rp)
        async with lock:
            return await asyncio.to_thread(_read)

    async def write_text(
        self, path: str, content: str, *, create_only: bool = False
    ) -> FileChange:
        return await self.write_bytes(
            path, content.encode("utf-8"), create_only=create_only
        )

    async def write_bytes(
        self, path: str, data: bytes, *, create_only: bool = False
    ) -> FileChange:
        self._check_open()
        rp = self._resolve_checked(path, "write")
        if rp.rel == ".":
            raise WorkspaceError(
                "Cannot write to the workspace root as a file.",
            )
        p = rp.abs
        lock = await self._lock_for(rp)
        async with lock:

            def _write() -> FileChange:
                if p.is_dir():
                    raise WorkspaceError(f"Is a directory: {rp.display()}")
                # Before create_only too: a read file deleted since must not
                # quietly come back, even as a "create".
                self._refuse_stale(rp)
                self._remake_scratch(p)
                p.parent.mkdir(parents=True, exist_ok=True)
                if create_only:
                    # O_EXCL makes create-or-fail atomic (no exists() race).
                    try:
                        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                    except FileExistsError:
                        return FileChange(
                            ok=False,
                            path=rp.display(),
                            action="unchanged",
                            message=(
                                "file already exists; retry without create_only "
                                "to overwrite"
                            ),
                        )
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(data)
                        fh.flush()
                        self._seen[_path_key(rp)] = _stamp(os.fstat(fd))
                    return FileChange(
                        path=rp.display(), action="created", bytes_written=len(data)
                    )
                existed = p.exists()
                self._seen[_path_key(rp)] = _stamp(_atomic_write(p, data))
                return FileChange(
                    path=rp.display(),
                    action="updated" if existed else "created",
                    bytes_written=len(data),
                )

            return await _in_thread_to_end(_write)

    async def edit_text(
        self, path: str, old: str, new: str, *, replace_all: bool = False
    ) -> EditResult:
        """Atomic read-modify-write under the per-path lock."""
        self._check_open()
        if old == "":
            return EditResult(
                ok=False,
                path=path,
                message="old must not be empty; read the file and provide an exact span",
            )
        # Editing both reads and writes the target, so it needs both sides of
        # the ACL (e.g. write_outside="ask" alone must not leak reads).
        rp = self._resolve_checked(path, "read", "write")
        p = rp.abs
        if not p.is_file():
            raise WorkspaceError(f"Not a file: {rp.display()}")
        lock = await self._lock_for(rp)
        async with lock:

            def _edit() -> EditResult:
                self._refuse_stale(rp)
                try:
                    if p.stat().st_size > self.limits.max_file_read_bytes:
                        return EditResult(
                            ok=False,
                            path=rp.display(),
                            message=(
                                "file is too large to edit safely; use the "
                                "shell for very large files"
                            ),
                        )
                except OSError:
                    pass
                # Bytes + strict decode: editing writes the file back, so a
                # lenient (errors="replace") read would persist U+FFFD and
                # destroy the original bytes. Refuse instead of corrupting.
                # Reading bytes (not text mode) also preserves CRLF line
                # endings instead of silently rewriting the whole file to LF.
                try:
                    text = p.read_bytes().decode("utf-8")
                except UnicodeDecodeError:
                    return EditResult(
                        ok=False,
                        path=rp.display(),
                        message=(
                            "file is not valid UTF-8; cannot edit safely "
                            "(use the shell for binary/encoded files)"
                        ),
                    )
                old_text, new_text = old, new
                count = text.count(old_text)
                if count == 0 and "\r" not in old_text and "\r\n" in text:
                    # The model usually quotes the span with plain \n; if the
                    # file uses CRLF, retry with the CRLF form of the span (and
                    # of the replacement, so the file stays consistent).
                    crlf_old = old_text.replace("\n", "\r\n")
                    crlf_count = text.count(crlf_old)
                    if crlf_count:
                        old_text = crlf_old
                        new_text = new_text.replace("\n", "\r\n")
                        count = crlf_count
                if count == 0:
                    return EditResult(
                        ok=False,
                        path=rp.display(),
                        message=(
                            "old text not found; read the file again and retry "
                            "with the exact text (whitespace matters)"
                        ),
                    )
                if count > 1 and not replace_all:
                    return EditResult(
                        ok=False,
                        path=rp.display(),
                        replacements=count,
                        message=(
                            f"old text matched {count} times; include more "
                            "surrounding context to make it unique, or pass "
                            "replace_all=true to replace every occurrence"
                        ),
                    )
                if old_text == new_text:
                    return EditResult(
                        ok=True, path=rp.display(), replacements=count, changed=False
                    )
                updated = text.replace(old_text, new_text)
                written = _atomic_write(p, updated.encode("utf-8"))
                self._seen[_path_key(rp)] = _stamp(written)
                return EditResult(
                    ok=True, path=rp.display(), replacements=count, changed=True
                )

            return await _in_thread_to_end(_edit)

    # ------------------------------------------------------------------ #
    # Listing & search
    # ------------------------------------------------------------------ #

    async def list_files(
        self,
        path: str = ".",
        *,
        pattern: str | None = None,
        include_hidden: bool = False,
        max_results: int | None = None,
    ) -> list[DirEntry]:
        self._check_open()
        cap = self.limits.max_list_results if max_results is None else max_results
        rp = self._resolve_checked(path, "read")
        if not rp.abs.is_dir():
            raise WorkspaceError(f"Not a directory: {rp.display()}")
        if pattern is None:
            return await asyncio.to_thread(
                self._list_children, rp.abs, include_hidden, cap
            )
        return await asyncio.to_thread(
            self._list_matching, rp.abs, pattern, include_hidden, cap
        )

    def _entry_for(
        self, p: Path, *, is_dir: bool, lst: os.stat_result | None = None
    ) -> DirEntry:
        """``p``'s listing entry. ``lst``: its ``lstat``, already taken by a
        caller that found it is not a symlink — it stands in for ``stat``."""
        display, _ = self._display_and_rel(p)
        symlink_target: str | None = None
        if lst is None:
            try:
                if p.is_symlink():
                    symlink_target = p.resolve().as_posix()
            except OSError:
                symlink_target = None
        try:
            st = lst if lst is not None else p.stat()
            size = None if is_dir else st.st_size
            mtime = st.st_mtime
        except OSError as exc:
            logger.debug("list_files: stat failed for %s (%s)", display, exc)
            size, mtime = None, None
        return DirEntry(
            path=display,
            is_dir=is_dir,
            size=size,
            mtime=mtime,
            symlink_target=symlink_target,
        )

    def _list_children(
        self, base: Path, include_hidden: bool, max_results: int
    ) -> ClippedList[DirEntry]:
        entries: list[DirEntry] = []
        truncated = False
        under_outside = self._is_outside(base)
        with os.scandir(base) as it:
            for entry in it:
                if not include_hidden and entry.name.startswith("."):
                    continue
                p = base / entry.name
                if self._read_hidden(p, under_outside=under_outside):
                    continue
                # A symlink is also judged by where it leads: a link to a
                # denied or rule-gated path (a credential store, ``.env``) is
                # hidden just like the path itself would be. Listing shows a
                # link's name and target, not its content, so a link merely
                # escaping the root stays visible; reading it asks.
                try:
                    if entry.is_symlink() and self._read_hidden(
                        p.resolve(), under_outside=True
                    ):
                        continue
                except OSError:
                    pass
                if len(entries) >= max_results:
                    truncated = True
                    break
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                entries.append(self._entry_for(p, is_dir=is_dir))
        entries.sort(key=lambda e: (not e.is_dir, e.path))
        return ClippedList(entries, truncated=truncated)

    def _list_matching(
        self, base: Path, pattern: str, include_hidden: bool, max_results: int
    ) -> ClippedList[DirEntry]:
        if not pattern or pattern == "." or Path(pattern).is_absolute():
            raise WorkspaceError(f"Invalid glob pattern: {pattern!r}")
        if ".." in Path(pattern).parts:
            raise WorkspaceError(
                f"Invalid glob pattern: {pattern!r} ('..' is not supported; "
                "pass the directory as path= instead)"
            )
        results: dict[str, DirEntry] = {}
        truncated = False
        under_outside = self._is_outside(base)
        listed = _git_files(base)
        # Sorted when git lists the files, so the cap below keeps the first.
        # Each comes with its path under base, or None to work it out.
        found: Iterable[tuple[Path, str | None]] = (
            ((p, None) for p in base.glob(pattern))
            if listed is None
            else ((base / rel, rel) for rel in _glob_listed(listed, pattern))
        )
        for p, base_rel in found:
            # Hidden filtering is relative to the *listed* directory: listing
            # ".config" explicitly must not hide everything just because the
            # base itself is a dotdir, and an outside base gets the same
            # treatment as an inside one.
            if base_rel is None:
                try:
                    base_rel = p.relative_to(base).as_posix()
                except ValueError:  # defensive; glob yields paths under base
                    base_rel = p.name
            if not include_hidden and _has_hidden_segment(base_rel):
                continue
            # Judge the resolved target (symlinks may point anywhere). Git's
            # list never runs through a symlinked directory (_git_files drops
            # those) and base is resolved, so there only the entry itself can
            # be a link: one lstat says, where resolve() costs one per level.
            # Only where lstat sees every link (see _LSTAT_SEES_LINKS).
            lst: os.stat_result | None = None
            try:
                if listed is None or not _LSTAT_SEES_LINKS:
                    resolved = p.resolve()
                else:
                    lst = os.lstat(p)
                    linked = stat_module.S_ISLNK(lst.st_mode)
                    resolved = p.resolve() if linked else p
                    if linked:
                        lst = None
            except OSError:
                continue
            # Symlink targets as in _list_children: hidden when denied or
            # rule-gated, visible when merely outside.
            if self._read_hidden(p, under_outside=under_outside) or (
                resolved != p and self._read_hidden(resolved, under_outside=True)
            ):
                continue
            display, _ = self._display_and_rel(p)
            if display in results:
                continue
            if len(results) >= max_results:
                truncated = True
                break
            if lst is not None:
                is_dir = stat_module.S_ISDIR(lst.st_mode)
            else:
                try:
                    is_dir = p.is_dir()
                except OSError:
                    is_dir = False
            results[display] = self._entry_for(p, is_dir=is_dir, lst=lst)
        ordered = [results[key] for key in sorted(results)]
        return ClippedList(ordered, truncated=truncated)

    async def grep(
        self,
        pattern: str,
        *,
        path: str = ".",
        glob: str | None = None,
        ignore_case: bool = False,
        include_hidden: bool = False,
        max_matches: int | None = None,
    ) -> list[GrepMatch]:
        self._check_open()
        cap = self.limits.max_grep_matches if max_matches is None else max_matches
        rp = self._resolve_checked(path, "read")
        base = rp.abs
        under_outside = self._is_outside(base)
        try:
            regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        except re.error as exc:
            raise WorkspaceError(f"Invalid regular expression: {exc}") from exc

        def _search() -> ClippedList[GrepMatch]:
            single_file = base.is_file()
            if single_file:
                files: Iterator[tuple[str, Path]] = iter([(rp.display(), base)])
            elif base.is_dir():
                files = self._walk_files(base, include_hidden)
            else:
                raise WorkspaceError(f"Not a file or directory: {rp.display()}")
            matches: list[GrepMatch] = []
            for file_display, file_path in files:
                # Filename-glob semantics: match the display path or its
                # basename — a filename *filter*, deliberately not the
                # gitignore-style *deny* matching used for policy patterns.
                if glob is not None and not (
                    fnmatch(file_display, glob)
                    or fnmatch(os.path.basename(file_display), glob)
                ):
                    continue
                # The walk only descends real directories under the target
                # (os.walk does not follow symlinked dirs), so only a
                # symlinked *file* can lead elsewhere — and grep *reads* it,
                # so the target is judged on its own: anything short of
                # "allow" is skipped ("ask" is not resolvable mid-walk), a
                # link to a gated file inside the tree included. A target
                # still under the walk's (approved) outside base is covered
                # by that approval like any other file there; one escaping
                # it is not. A single-file target was already gated as the
                # operation's subject, so it is exempt from this re-check.
                try:
                    if not single_file and file_path.is_symlink():
                        resolved = file_path.resolve()
                        if self._read_hidden(
                            resolved,
                            under_outside=under_outside
                            and resolved.is_relative_to(base),
                        ):
                            continue
                except OSError as exc:
                    logger.debug("grep: resolve failed for %s (%s)", file_display, exc)
                    continue
                try:
                    if file_path.stat().st_size > self.limits.max_grep_file_bytes:
                        continue
                    with open(file_path, "rb") as fh:
                        head = fh.read(_BINARY_SNIFF_BYTES)
                        if _looks_binary(head):
                            continue
                        data = head + fh.read()
                except OSError as exc:
                    logger.debug("grep: read failed for %s (%s)", file_display, exc)
                    continue
                text = data.decode("utf-8", errors="replace")
                for line_no, line in enumerate(text.splitlines(), start=1):
                    if regex.search(line):
                        matches.append(
                            GrepMatch(
                                path=file_display,
                                line=line_no,
                                text=line.strip()[: self.limits.max_grep_line_chars],
                            )
                        )
                        if len(matches) >= cap:
                            return ClippedList(matches, truncated=True)
            return ClippedList(matches, truncated=False)

        return await asyncio.to_thread(_search)

    def _walk_files(
        self, base: Path, include_hidden: bool = False
    ) -> Iterator[tuple[str, Path]]:
        """Yield (display path, absolute path) for searchable files.

        In a git work tree the files are git's (see ``_git_files``), so
        ignored ones are left out; otherwise the tree is walked. Either way
        policy-denied paths are skipped (and dotfiles too unless
        ``include_hidden``). Neither descends through symlinked directories,
        so the files stay under ``base``; a symlinked *file* is still listed,
        so grep re-checks each one before reading.
        """
        under_outside = self._is_outside(base)
        listed = _git_files(base)
        if listed is not None:
            for rel in sorted(listed, key=_walk_order):
                if not include_hidden and _has_hidden_segment(rel):
                    continue
                p = base / rel
                if not self._read_hidden(p, under_outside=under_outside):
                    yield self._display_and_rel(p)[0], p
            return
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dp = Path(dirpath)
            # In-place assignment (note the [:]) prunes os.walk's recursion:
            # hidden/gated subdirs are never descended into; the rest are
            # walked in sorted order. Rebinding dirnames would not prune.
            dirnames[:] = sorted(
                d
                for d in dirnames
                if (include_hidden or not d.startswith("."))
                and not self._read_hidden(dp / d, under_outside=under_outside)
            )
            for name in sorted(filenames):
                if not include_hidden and name.startswith("."):
                    continue
                p = dp / name
                if self._read_hidden(p, under_outside=under_outside):
                    continue
                display, _ = self._display_and_rel(p)
                yield display, p

    # ------------------------------------------------------------------ #
    # Shell
    # ------------------------------------------------------------------ #

    def _prepare_command(
        self, command: str, cwd: str, env: Mapping[str, str] | None
    ) -> tuple[Path, dict[str, str]]:
        """Shared gate and setup for ``run`` and ``spawn``.

        Defense in depth: a policy-denied command is refused even when a
        custom tool calls the session directly. "ask" cannot be resolved
        here (approval is a runner concern); the shell tool gates it.
        """
        verdict = self.decide_command(command, cwd)
        if verdict.action == "deny":
            raise PermissionDeniedError(
                f"Command denied by workspace policy: {verdict.reason}.",
                hint=(
                    "The command (or a path it references) is denied. Adjust "
                    "WorkspacePolicy rules or use a less restrictive mode."
                ),
            )
        cwd_rp = resolve_path(self._root, cwd)
        run_cwd = cwd_rp.abs
        if not run_cwd.is_dir():
            raise WorkspaceError(f"Not a directory: {cwd}")
        merged_env = self._base_env()
        # PWD should reflect the command's actual working directory, not the
        # host process's; set it before user overrides so env= can still win.
        merged_env["PWD"] = str(run_cwd)
        if self.env:
            merged_env.update(self.env)
        if env:
            merged_env.update(env)
        return run_cwd, merged_env

    async def run(
        self,
        command: str,
        *,
        cwd: str = ".",
        timeout: float | None = None,
        env: Mapping[str, str] | None = None,
        on_timeout: Literal["kill", "background"] = "kill",
        on_output: Callable[[str], None] | None = None,
    ) -> CommandResult:
        """Run ``command`` and wait for it, for ``timeout`` seconds at most
        (the session's ``shell_timeout`` when None).

        At the timeout the command is killed, or with
        ``on_timeout="background"`` goes on as a background process: the
        result then carries its ``process_id`` and the output so far, which
        counts as read. ``on_output`` sees the output as it is read, until
        then (:meth:`WorkspaceSession.run`). A custom executor keeps its own
        timeout behaviour and doesn't stream.
        """
        self._check_open()
        run_cwd, merged_env = self._prepare_command(command, cwd, env)
        command_timeout = self.shell_timeout if timeout is None else timeout

        if self.executor is not None:
            result = await self.executor.run(
                command,
                cwd=run_cwd,
                env=merged_env,
                timeout=command_timeout,
                policy=self._acl,
                root=self._root,
            )
            return self._clip_command_result(result)

        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(run_cwd),
            env=merged_env,
            # No stdin, same as spawn(): a command that reads it gets EOF at
            # once instead of the host's terminal (a hang until the timeout)
            # or whatever pipe the host process itself is reading.
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        started_at = time.time()
        self._procs.add(proc)
        # close() may have run during the await above, after _check_open() and
        # before this registration — in which case it snapshotted an empty set
        # and this child would never be reaped. Re-check and self-reap so
        # close() stays best-effort even under that race.
        if self._closed:
            self._procs.discard(proc)
            _kill_process_group(proc)
            await _reap(proc)
            raise WorkspaceClosedError(f"Workspace session {self.id} is closed.")

        capture = _Capture(
            proc,
            _OutputRing(self.limits.max_process_buffer_chars)
            if on_timeout == "background"
            else None,
            on_output,
        )
        adopted = False
        try:
            held = await capture.wait(command_timeout)
            if held is None and capture.ring is not None:
                result = self._adopt(
                    capture, command, run_cwd, started_at, command_timeout
                )
                adopted = True
                return result
            if held is not False:
                # Past the timeout, or the shell is gone and what it started
                # holds the output: a foreground command must not outlive its
                # call (long-lived processes belong in spawn()). Killed before
                # any await, so no cancellation can skip it once the process
                # has left _procs.
                _kill_process_group(proc)
            if held is None:
                await _reap(proc)
                return CommandResult(
                    exit_code=None,
                    stdout="",
                    stderr=f"[timeout after {command_timeout}s]",
                    timed_out=True,
                    timeout=command_timeout,
                )
        except BaseException:
            # Cancellation (run aborted, tool timeout) or any other abrupt
            # exit must not orphan the child: kill its whole process group.
            _kill_process_group(proc)
            await _reap(proc)
            raise
        finally:
            self._procs.discard(proc)
            if not adopted:
                await capture.stop()

        stderr = "".join(capture.stderr)
        if held:
            note = (
                "[the shell exited but a process it started kept the output "
                "open; stopped reading and killed what was left — run "
                "long-lived processes with background=true]"
            )
            stderr = f"{stderr}\n{note}" if stderr else note
        return self._clip_command_result(
            CommandResult(
                exit_code=proc.returncode,
                stdout="".join(capture.stdout),
                stderr=stderr,
            )
        )

    def _adopt(
        self,
        capture: _Capture,
        command: str,
        cwd: Path,
        started_at: float,
        timeout: float | None,
    ) -> CommandResult:
        """Make a foreground command that outlived its timeout a background
        process, and report it with its output so far.

        Awaits nothing, and the caller awaits nothing before returning the
        result. close() marks the session closed and empties the registries
        before its first await, so it either ran before the check here (and
        the caller kills the command) or finds the process in ``_bg``; and a
        cancellation can only land where the caller still kills, or after
        the result is out. Registering is the last step: until then a
        failure leaves the command to the caller, which kills it.
        """
        self._check_open()
        assert capture.ring is not None
        process_id = f"bg-{uuid.uuid4().hex[:6]}"
        bp = _BackgroundProcess(
            id=process_id,
            command=command,
            cwd=cwd.as_posix(),
            proc=capture.proc,
            buffer=capture.ring,
            read_chars=self.limits.max_shell_output_chars,
            started_at=started_at,
            pumps=capture.pumps,
        )
        capture.merge()
        # Reading it marks an exit as seen, so one that slipped in is reported
        # here: nothing else would announce it.
        out = bp.snapshot()
        bp.reader = asyncio.create_task(
            _drain_background(bp), name=f"lovia-bg-{process_id}"
        )
        self._bg[process_id] = bp
        self._procs.discard(capture.proc)
        return CommandResult(
            exit_code=out.exit_code,
            stdout=out.output,
            stderr="",
            timed_out=True,
            truncated=out.truncated,
            timeout=timeout,
            process_id=process_id,
            pid=capture.proc.pid,
        )

    def _clip_command_result(self, result: CommandResult) -> CommandResult:
        """Apply the session's output limits to a raw command result."""
        hint = "Re-run with a filter (e.g. pipe through grep/head) for more."
        stdout, stdout_clipped = clip_text(
            result.stdout,
            self.limits.max_shell_output_chars,
            hint=hint,
            keep_tail=True,
        )
        stderr, stderr_clipped = clip_text(
            result.stderr,
            self.limits.max_shell_output_chars,
            hint=hint,
            keep_tail=True,
        )
        if not stdout_clipped and not stderr_clipped:
            return result
        return replace(result, stdout=stdout, stderr=stderr, truncated=True)

    # ------------------------------------------------------------------ #
    # Background processes
    # ------------------------------------------------------------------ #

    async def spawn(
        self,
        command: str,
        *,
        cwd: str = ".",
        env: Mapping[str, str] | None = None,
    ) -> ProcessStart:
        """Start ``command`` as a session-owned background process.

        Judged by the same policy gate as :meth:`run`. Returns immediately;
        stdout and stderr are merged and kept in a bounded buffer: the model
        reads it incrementally (:meth:`read_process_output`), a UI pages
        through it (:meth:`peek_process_output`). The process (its
        whole group) dies with the session — or via :meth:`kill_process`.
        """
        self._check_open()
        if self.executor is not None:
            # Falling back to a direct spawn would silently bypass the
            # executor's OS sandbox — refuse instead.
            raise WorkspaceError(
                "Background execution is not supported with a custom shell executor.",
                hint="Run the command in the foreground, or drop executor=.",
            )
        run_cwd, merged_env = self._prepare_command(command, cwd, env)
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(run_cwd),
            env=merged_env,
            # No stdin: a background process that prompts must fail fast
            # (read EOF), not sit waiting on input nobody can type.
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            # Merged into one stream: interleaving preserves the temporal
            # order a human would see in a terminal, and incremental reads
            # stay one cursor instead of two.
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        # Random ids on purpose: sequential ones ("p1") would alias across a
        # checkpoint resume — processes are ephemeral, ids must be too.
        process_id = f"bg-{uuid.uuid4().hex[:6]}"
        bp = _BackgroundProcess(
            id=process_id,
            command=command,
            cwd=run_cwd.as_posix(),
            proc=proc,
            buffer=_OutputRing(self.limits.max_process_buffer_chars),
            read_chars=self.limits.max_shell_output_chars,
        )
        assert proc.stdout is not None
        bp.pumps.append(asyncio.create_task(_pump(proc.stdout, bp.buffer.append)))
        bp.reader = asyncio.create_task(
            _drain_background(bp), name=f"lovia-bg-{process_id}"
        )
        self._bg[process_id] = bp
        # Same close() race as run(): registration may have happened after
        # close() snapshotted the registry — self-reap in that case.
        if self._closed:
            self._bg.pop(process_id, None)
            _kill_process_group(proc)
            bp.release()
            await _reap(proc)
            raise WorkspaceClosedError(f"Workspace session {self.id} is closed.")
        return ProcessStart(process_id=process_id, pid=proc.pid, command=command)

    async def read_process_output(self, process_id: str) -> ProcessOutput:
        """Return output produced since the last read, plus current status.

        Never an error for a known process: reading after exit reports the
        exit code and drains what remains — poll it freely.
        """
        bp = self._known_process(process_id)
        if bp.proc.returncode is not None and not bp.reader.done():
            # The child exited but the reader may still be flushing the last
            # chunk; wait briefly so the exit-reporting read carries the full
            # tail. shield(): on timeout (an inherited-pipe straggler still
            # holds the write end) the reader must keep draining, not die.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(bp.reader), timeout=1.0)
        return bp.snapshot()

    async def peek_process_output(
        self, process_id: str, *, after: int = 0, limit: int
    ) -> ProcessChunk:
        """Up to ``limit`` characters of output from offset ``after``.

        Consumes nothing: the model's reads and ``exit_seen`` are unaffected.
        """
        bp = self._known_process(process_id)
        text, next_ = bp.buffer.read(after, limit)
        return ProcessChunk(
            process_id=bp.id,
            text=text,
            base=bp.buffer.base,
            next=next_,
            eof=bp.drained and next_ == bp.buffer.end,
        )

    async def kill_process(self, process_id: str) -> ProcessOutput:
        """Kill a background process (its whole group) and report the tail.

        Idempotent: killing an already-exited process just drains and
        reports its final status.
        """
        return (await self._terminate(process_id)).snapshot()

    async def stop_process(self, process_id: str) -> ProcessStatus:
        """Kill a background process (its whole group) and consume nothing.

        For whoever stops a process without being its reader — a UI. The
        unread output and the exit stay for :meth:`read_process_output`, so
        the status reminder still announces the exit. Idempotent, like
        :meth:`kill_process`.
        """
        return (await self._terminate(process_id)).passive_status()

    async def _discard_process(self, process_id: str) -> None:
        """Kill a background process (its whole group) and forget it.

        For a server whose ``run`` moved a command to the background and
        could not hand the result on (``remote/serve.py``): nobody else knows
        the id, so not even the status reminder should name it.
        """
        bp = self._bg.pop(process_id, None)
        if bp is not None:
            _kill_process_group(bp.proc)
            bp.release()
            await _reap(bp.proc)

    async def _terminate(self, process_id: str) -> _BackgroundProcess:
        bp = self._known_process(process_id)
        if bp.proc.returncode is None:
            bp.killed = True
            _kill_process_group(bp.proc)
        elif not bp.reader.done():
            # The shell is gone, but something it started holds the output.
            _kill_process_group(bp.proc)
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(bp.reader), timeout=2.0)
        await _reap(bp.proc)
        return bp

    def background_processes(self) -> list[ProcessStatus]:
        """Passive status of every background process, in spawn order.

        Consumes no output and never raises: after ``close()`` the registry
        is empty and this returns ``[]``. This is what the per-turn status
        reminder reads; UI/API consumers can list live processes the same
        way.
        """
        return [bp.passive_status() for bp in self._bg.values()]

    def _known_process(self, process_id: str) -> _BackgroundProcess:
        self._check_open()
        bp = self._bg.get(process_id)
        if bp is None:
            raise self._unknown_process_error(process_id)
        return bp

    def _unknown_process_error(self, process_id: str) -> WorkspaceError:
        if not self._bg:
            return WorkspaceError(
                f"Unknown process id: {process_id!r} — no background "
                "processes exist in this session.",
                hint=(
                    "Background processes do not survive a session restart; "
                    "re-run the command with background=true to start it again."
                ),
            )
        known = ", ".join(
            f"{bp.id} ({bp.status}: {_brief(bp.command)})" for bp in self._bg.values()
        )
        return WorkspaceError(
            f"Unknown process id: {process_id!r}.",
            hint=f"Known processes: {known}.",
        )


def _brief(command: str, limit: int = 40) -> str:
    """One-line preview of a command for error/listing text."""
    line = " ".join(command.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


async def _drain_background(bp: _BackgroundProcess) -> None:
    """Wait for the process's output to end, then reap it."""
    # A pipe error just ends that stream.
    for error in await asyncio.gather(*bp.pumps, return_exceptions=True):
        if isinstance(error, Exception):
            logger.debug("background %s: output pipe closed (%s)", bp.id, error)
    bp.drained = True
    with contextlib.suppress(Exception):
        await bp.proc.wait()
    bp.note_end()
    bp.shrink_later()


# How long to keep waiting on a shell's pipes once the shell itself is gone.
# A descendant that outlives it (`cmd &`, setsid, a daemonizing tool) inherits
# the pipes and can hold them open indefinitely — and asyncio's wait()
# resolves only once the process has exited *and* every pipe has closed.
# Callers return regardless; our ends of those pipes are released later,
# normally once that descendant exits.
_REAP_GRACE = 2.0


async def _reap(proc: "asyncio.subprocess.Process") -> None:
    """Wait for a just-killed ``proc``, for at most ``_REAP_GRACE`` seconds."""
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.wait(), _REAP_GRACE)


async def _pump(stream: asyncio.StreamReader, sink: Callable[[str], None]) -> None:
    """Hand ``sink`` what one output pipe carries, as text, until it closes.

    Decodes incrementally, so a multi-byte UTF-8 sequence split across reads
    survives. Stopped early, it still hands over what it had begun to decode.
    """
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    try:
        while chunk := await stream.read(65536):
            sink(decoder.decode(chunk))
    finally:
        sink(decoder.decode(b"", True))


class _Capture:
    """A foreground command's output: one reader per pipe from its start to
    the end of the command — past a move to the background, where the same
    readers go on.

    ``stdout`` and ``stderr`` are what the command's own result reports.
    ``ring``, when the command may be moved, holds the two together from the
    start, in the order they were read. ``on_output`` sees them too, as they
    come, until the command ends or is moved.
    """

    def __init__(
        self,
        proc: "asyncio.subprocess.Process",
        ring: _OutputRing | None,
        on_output: Callable[[str], None] | None = None,
    ) -> None:
        assert proc.stdout is not None and proc.stderr is not None
        self.proc = proc
        self.ring = ring
        self.stdout: list[str] = []
        self.stderr: list[str] = []
        self._apart = True
        self._on_output = on_output
        self.pumps = [
            asyncio.create_task(_pump(proc.stdout, partial(self._keep, self.stdout))),
            asyncio.create_task(_pump(proc.stderr, partial(self._keep, self.stderr))),
        ]

    def _keep(self, parts: list[str], text: str) -> None:
        if self._apart:
            parts.append(text)
        if self._on_output is not None and text:
            # A display hook never breaks the capture. A CancelledError here is
            # the hook's own: a sync call takes no cancel.
            with contextlib.suppress(Exception, asyncio.CancelledError):
                self._on_output(text)
        if self.ring is not None:
            self.ring.append(text)

    def merge(self) -> None:
        """Keep only ``ring`` from now on: a process that runs on has no
        result for the two streams to go into, nor a call to show output to
        (the readers outlive the call: let go of its hook)."""
        self._apart = False
        self._on_output = None
        self.stdout.clear()
        self.stderr.clear()

    async def wait(self, timeout: float | None) -> bool | None:
        """Wait for the command, as ``proc.communicate()`` does, but only
        ``_REAP_GRACE`` past the shell's exit: whether the pipes were still
        held then. None when ``timeout`` ran out first: with the shell
        running, or (without a ``ring``) with its leftovers holding a pipe.

        A process the command left behind (``server &``, a daemon) inherits
        the pipes and may keep them open for good, so waiting for EOF alone
        could outlast the command by up to its whole timeout.

        The deadline is checked here rather than by ``asyncio.wait_for``
        around this: an exit and a timeout that arrive together must read as
        the exit, and ``wait_for`` can lose a cancellation to its timeout
        (Python 3.10).
        """
        proc, loop = self.proc, asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        # Poll for the exit: asyncio's own wait() also waits for the pipes.
        # EOF, the usual case, still wakes this at once.
        pending: set[asyncio.Task[None]] = set(self.pumps)
        while pending and proc.returncode is None:
            step = 0.1
            if deadline is not None:
                if deadline <= loop.time():
                    return None
                step = min(step, deadline - loop.time())
            _, pending = await asyncio.wait(pending, timeout=step)
        if pending:
            grace = _REAP_GRACE
            # Killed at the timeout, a command's leftovers get no more than
            # it does; one that may be moved is not, as its shell is gone.
            if self.ring is None and deadline is not None:
                grace = min(grace, max(0.0, deadline - loop.time()))
            _, pending = await asyncio.wait(pending, timeout=grace)
            if pending and grace < _REAP_GRACE:
                return None
        for task in self.pumps:
            if task.done():
                task.result()  # surface a read error
        if not pending and proc.returncode is None:
            # EOF can beat the exit status; with the pipes closed, wait() is
            # the plain exit wait communicate() ends with.
            exited = asyncio.ensure_future(proc.wait())
            left = None if deadline is None else max(0.0, deadline - loop.time())
            try:
                await asyncio.wait({exited}, timeout=left)
            finally:
                exited.cancel()
            if proc.returncode is None:
                return None
        return bool(pending)

    async def stop(self) -> None:
        """Stop reading, and wait until the readers have: ``stdout`` and
        ``stderr`` are whole only after."""
        for pump in self.pumps:
            pump.cancel()
        await asyncio.gather(*self.pumps, return_exceptions=True)


def _kill_process_group(proc: "asyncio.subprocess.Process") -> None:
    """Kill ``proc`` and its descendants: its POSIX process group (started
    with start_new_session), or its Windows process tree."""
    if os.name == "nt":
        # No process groups here, and cmd.exe /c runs the real program as its
        # child, holding the output pipes: killing only the shell would leave
        # proc.wait() blocked until that child exits. taskkill /T walks the
        # tree from the parent, so it must run before proc.kill().
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
    else:
        # start_new_session made the shell its group's leader, so the group id
        # is its pid — and the group outlives the shell while members remain,
        # where os.getpgid() on the dead shell would fail.
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


def _path_key(rp: ResolvedPath) -> str:
    """One key per file for the locks and baselines: resolved, so a symlink
    and its target agree, and case-folded where the volume ignores case."""
    key = os.path.normcase(rp.abs)  # Windows: case and separators
    return key.lower() if _ignores_case(rp.abs) else key


# macOS's _PC_CASE_SENSITIVE, which os.pathconf_names leaves out.
_PC_CASE_SENSITIVE = 11


def _ignores_case(p: Path) -> bool:
    """Whether the macOS volume holding ``p`` ignores case.

    Asked of the volume, not assumed like :data:`FOLD_CASE`: on a
    case-sensitive volume ``Foo`` and ``foo`` are two files, and a shared
    baseline would let a read of one clear the other's.
    """
    if not FOLD_CASE:
        return False
    for d in (p, *p.parents):  # the nearest part that exists
        try:
            return os.pathconf(d, _PC_CASE_SENSITIVE) == 0
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:  # a file system that can't say: keep spellings apart
            return False
    return False


def _stamp(st: os.stat_result) -> tuple[int, int]:
    return st.st_mtime_ns, st.st_size


def _atomic_write(p: Path, data: bytes) -> os.stat_result:
    """Write ``data`` to ``p`` via a same-directory temp file + rename.

    A crash mid-write can no longer truncate the target, and the original
    file mode survives the replacement. Returns the written file's stat,
    taken before the rename makes it visible, so no later change can be
    mistaken for this write.
    """
    mode: int | None = None
    with contextlib.suppress(OSError):
        mode = stat_module.S_IMODE(p.stat().st_mode)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=f".{p.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode if mode is not None else 0o644)
        st = os.stat(tmp)
        os.replace(tmp, p)
        return st
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


_T = TypeVar("_T")


async def _in_thread_to_end(fn: Callable[[], _T]) -> _T:
    """``fn`` in a thread; a cancelled caller waits for it to end, then the
    cancellation propagates.

    Callers hold the path's lock: letting go while the thread still writes
    would let the next write land first, then be overwritten by this one.
    The engine's copy of ``lovia.reliability.finish`` (it imports nothing
    from the rest of lovia).
    """
    task = asyncio.ensure_future(asyncio.to_thread(fn))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():  # a second cancellation is absorbed too
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait([task])
        if not task.cancelled():
            task.exception()  # retrieved: the cancellation is what propagates
        raise
