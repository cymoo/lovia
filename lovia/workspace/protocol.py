"""Protocols for workspace backends and sessions."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Literal, Mapping, Protocol

from .policy import Verdict, WorkspacePolicy
from .types import (
    CommandResult,
    DirEntry,
    EditResult,
    FileBytes,
    FileChange,
    FileContent,
    GrepMatch,
    ProcessChunk,
    ProcessOutput,
    ProcessStart,
    ProcessStatus,
)

if TYPE_CHECKING:
    from ..plugins.base import PluginInstance, ViewInjector
    from ..run_context import RunContext
    from ..tools import Tool

__all__ = ["ShellExecutor", "WorkspaceLike", "WorkspaceSession"]


class WorkspaceSession(Protocol):
    """Filesystem + process execution surface rooted at a workspace.

    Paths may be workspace-relative, absolute, or ``~``-prefixed; they are
    resolved (symlinks followed) and judged against the session's
    :class:`WorkspacePolicy` ACL on every operation, so custom tools that use
    the session directly are gated the same way the built-in tools are —
    ``deny`` raises, ``ask`` is the tool layer's job (``Tool.permission``).
    """

    policy: WorkspacePolicy

    def set_policy(self, policy: WorkspacePolicy) -> None:
        """Judge every later operation by ``policy``.

        The session keeps its processes and root, so a serving layer can
        change a conversation's permissions without killing what it started.
        Safe mid-run: every later gate judges by ``policy``; an operation
        already past its gate is not re-judged.
        """
        ...

    def decide_path(
        self, path: str, *, write: bool = False
    ) -> "Verdict | Awaitable[Verdict]":
        """Policy verdict for one path (for the tools' permission predicates).

        A session that has to ask elsewhere where the path leads (a backend
        whose files are not on this machine) returns an awaitable; the local
        session answers at once.
        """
        ...

    def decide_command(
        self, command: str, cwd: str = "."
    ) -> "Verdict | Awaitable[Verdict]":
        """Combined verdict for a shell command: static rules ⊕ path guard.
        Awaitable on the same terms as :meth:`decide_path`."""
        ...

    async def read_text(
        self, path: str, *, start: int | None = None, end: int | None = None
    ) -> FileContent:
        """Return UTF-8 text from ``path`` (optionally a 1-based line range)."""
        ...

    async def stat(self, path: str) -> DirEntry:
        """What ``path`` is — file or directory, size, modification time —
        without reading it. Raises ``FileNotFoundError`` when nothing is
        there."""
        ...

    async def read_bytes(
        self,
        path: str,
        *,
        max_bytes: int | None = None,
        offset: int = 0,
        length: int | None = None,
    ) -> FileBytes:
        """Return the raw bytes of ``path`` (binary payloads, e.g. images).

        Raises :class:`~lovia.workspace.errors.FileTooLargeError` when the
        file exceeds ``max_bytes`` — sized *before* reading, so a caller's
        cap also bounds memory.

        ``offset`` and ``length`` read one piece of it — at most ``length``
        bytes from ``offset``, fewer (or none) at the end of the file — so a
        large file can be taken a piece at a time, or only its head looked
        at.
        """
        ...

    async def write_text(
        self, path: str, content: str, *, create_only: bool = False
    ) -> FileChange:
        """Write UTF-8 text to ``path``, creating parent directories."""
        ...

    async def write_bytes(
        self, path: str, data: bytes, *, create_only: bool = False
    ) -> FileChange:
        """Write raw bytes to ``path`` — :meth:`write_text` without the
        encoding (binary payloads, e.g. an upload or a generated image).

        With ``create_only`` an existing file is left alone and the result
        says so (``ok=False``, ``action="unchanged"``); the check and the
        creation are one atomic step, so concurrent writers can't clobber
        each other.
        """
        ...

    async def edit_text(
        self, path: str, old: str, new: str, *, replace_all: bool = False
    ) -> EditResult:
        """Atomically replace exact text in ``path``.

        Without ``replace_all`` the edit fails when ``old`` matches zero or
        multiple times; with it, every occurrence is replaced.
        """
        ...

    async def list_files(
        self,
        path: str = ".",
        *,
        pattern: str | None = None,
        include_hidden: bool = False,
        max_results: int | None = None,
    ) -> list[DirEntry]:
        """List entries under ``path``.

        Without ``pattern``, returns the direct children of ``path``. With a
        glob ``pattern`` (relative to ``path``), returns matching paths
        recursively per the pattern — in a git work tree, only those git
        doesn't ignore, unless ``path`` itself is ignored. ``max_results``
        defaults to the session's configured limit; results past the cap are
        dropped (not an error).
        """
        ...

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
        """Search file contents under ``path`` with a regular expression.

        ``path`` may also be a single file. In a git work tree, git-ignored
        files are skipped unless ``path`` itself is ignored. ``max_matches``
        defaults to the session's configured limit; matches past the cap are
        dropped (not an error).
        """
        ...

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
        """Run a one-shot, non-interactive shell command.

        With ``on_timeout="background"``, a command still running at the
        timeout goes on as a background process, as if ``spawn`` had started
        it, and the result names it (``process_id``) with its output so far,
        counted as read.

        ``on_output``, for display only, is handed the command's output while
        it runs: stdout and stderr together, in the order they were read, on
        the event loop's thread, and never once ``run`` has returned or the
        command was moved to the background. Best effort: a backend may
        batch it, hand over only the newest 16,384 characters of a burst,
        or drop what came last. It is no record of the output; the result
        is, clipped as usual. It must not raise (an exception is dropped). A
        custom executor doesn't stream.
        """
        ...

    async def spawn(
        self,
        command: str,
        *,
        cwd: str = ".",
        env: Mapping[str, str] | None = None,
    ) -> ProcessStart:
        """Start a session-owned background process (same gate as ``run``).

        Returns immediately; output spools to a bounded buffer consumed via
        :meth:`read_process_output`. Background processes are ephemeral: they
        die with the session and are not restored by a checkpoint resume.
        """
        ...

    async def read_process_output(self, process_id: str) -> ProcessOutput:
        """Output since the last read plus running/exited status.

        Reading a known-but-exited process reports its outcome (never an
        error); an unknown id raises with the live ids in the message.
        """
        ...

    async def peek_process_output(
        self, process_id: str, *, after: int = 0, limit: int
    ) -> ProcessChunk:
        """Up to ``limit`` characters of output from offset ``after``,
        consuming nothing: a UI can follow a process next to the model.

        The whole output is there while the process runs, up to the session's
        buffer, and for a minute after it has ended and closed its output;
        then what the model has not read.
        """
        ...

    async def kill_process(self, process_id: str) -> ProcessOutput:
        """Kill a background process's whole group; report its final tail."""
        ...

    async def stop_process(self, process_id: str) -> ProcessStatus:
        """Kill a background process's whole group, consuming nothing.

        Unlike :meth:`kill_process`, the unread output and the exit stay for
        :meth:`read_process_output`: a UI can stop a process without hiding
        its end from the model.
        """
        ...

    def background_processes(
        self,
    ) -> "list[ProcessStatus] | Awaitable[list[ProcessStatus]]":
        """Passive status of every background process (consumes no output).

        Feeds the per-turn status reminder and any UI listing; returns
        ``[]`` when there are none (including after ``close()``). Awaitable
        from a session that has to ask elsewhere, like the ``decide_*`` pair.
        """
        ...

    async def close(self) -> None:
        """Release held resources (including live subprocesses). Idempotent."""
        ...


class ShellExecutor(Protocol):
    """Strategy for actually executing an approved shell command.

    The extension seam for OS-level enforcement: by default the session
    spawns commands as the host user; a sandboxing executor (macOS Seatbelt,
    Linux bubblewrap/Landlock, ...) can derive mount/permission scopes from
    the policy and make the path ACL *mandatory* for shell commands instead
    of advisory. Executors run *after* the policy/approval gates — they
    decide *how* a command runs, never *whether*. Output may be returned
    unclipped; the session applies its limits afterwards. An executor owns
    the processes it spawns, including killing them on cancellation.

    Executors cover one-shot ``run`` only: ``spawn`` (background processes)
    refuses to start under a custom executor rather than silently bypassing
    its sandbox.
    """

    async def run(
        self,
        command: str,
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout: float | None,
        policy: WorkspacePolicy,
        root: Path,
    ) -> CommandResult:
        """Execute ``command`` and return its captured result."""
        ...


class WorkspaceLike(Protocol):
    """A workspace backend's configuration: a :class:`~lovia.plugins.Plugin`
    (``Agent(plugins=[workspace, ...])``, listed first) that also says how
    its session opens and what it contributes.

    ``name`` is ``"workspace"`` for every backend: an agent has at most one,
    and it is how the workspace is found among an agent's plugins
    (:func:`~lovia.workspace.workspace_of`).
    """

    @property
    def name(self) -> str: ...

    # Read-only so frozen-dataclass configs (e.g. ``Workspace``) satisfy the
    # protocol. A plain ``close_after_run: bool`` would demand a *settable*
    # attribute, which a ``@dataclass(frozen=True)`` field is not.
    @property
    def close_after_run(self) -> bool:
        """Whether the run closes the session ``setup`` opened for it."""
        ...

    async def setup(self, ctx: "RunContext[Any]") -> "PluginInstance":
        """Open the run's session, set ``ctx.workspace`` to it, and return
        the tools, instructions and view injectors below, with an ``aclose``
        that closes the session when ``close_after_run``. A custom backend
        returns ``await setup_workspace(self, ctx)``
        (:func:`~lovia.workspace.setup_workspace`)."""
        ...

    async def open(self) -> WorkspaceSession:
        """Open a workspace session."""
        ...

    def tools(self) -> list["Tool"]:
        """Return the built-in tool bundle permitted by this workspace."""
        ...

    def instructions(self) -> str:
        """Return the workspace prompt fragment for the system prompt."""
        ...

    def view_injectors(self) -> list["ViewInjector"]:
        """Per-turn view injectors contributed by this workspace.

        The local backend contributes the
        background-process status reminder; return ``[]`` for none.
        """
        ...
