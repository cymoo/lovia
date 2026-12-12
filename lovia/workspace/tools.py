"""Built-in workspace file & shell tools.

These tool definitions live in the workspace package because they are
intrinsically workspace-scoped: each resolves the active
:class:`~lovia.workspace.protocol.WorkspaceSession` from
``RunContext.workspace`` — the agent's workspace plugin sets it for the
run — and delegates to it. The session enforces the
workspace policy's path ACL and command rules on every operation (deny
raises there; the ``permission`` predicates here surface the same verdict
*before* the call, so ``ask`` reaches the human and ``deny`` reaches the
model with its reason), so there is no ungated variant of these tools.

The module depends only on :mod:`lovia.tools.base` (the ``@tool``
infrastructure), keeping the package dependency one-directional:
``workspace -> tools.base``.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
from pathlib import Path
from typing import Annotated, Any, Awaitable, Literal, cast

from pydantic import Field

from ..approvals import Verdict, merge_verdicts
from ..exceptions import ToolError, UserError
from ..parts import ContentPart, ImagePart, TextPart, image_mime, sniff_image_mime
from ..run_context import RunContext
from ..tools.base import PermissionFn, output_limit, tool
from ..tools.progress import PROGRESS_CAP, ProgressReporter, progress_reporter
from ..transcript import InputEntry, TranscriptEntry
from .errors import FileTooLargeError, WorkspaceError
from .protocol import WorkspaceSession
from .types import (
    CommandResult,
    DirEntry,
    EditResult,
    FileChange,
    FileContent,
    GrepMatch,
    ProcessOutput,
    ProcessStart,
    ProcessStatus,
)

__all__ = [
    "background_process_reminder",
    "edit_file",
    "grep_files",
    "kill_process",
    "list_files",
    "path_permission",
    "read_file",
    "read_process_output",
    "require_workspace",
    "shell",
    "view_image",
    "write_file",
]


def require_workspace(ctx: RunContext[Any]) -> WorkspaceSession:
    """Return the active workspace session or fail with a setup hint."""
    workspace = ctx.workspace
    if workspace is None:
        raise ToolError(
            "No workspace is configured for this run.",
            hint="Set Agent(plugins=[Workspace.local('path/to/root')]) to enable file tools.",
        )
    return workspace


_UNJUDGED = Verdict("ask", "the workspace policy could not judge this call")

# The mutating tools opt out of ``Agent.default_tool_retries``: a failure
# doesn't say the side effect didn't happen (a write that landed before the
# error, a command half-run), so a blind re-run can apply it twice.
_NO_RETRY = 0


def path_permission(*ops: Literal["read", "write"]) -> PermissionFn:
    """Permission predicate for a path-taking tool.

    The policy verdict for the tool's ``path`` argument, merged across the
    given ops (most restrictive wins): ``ask`` reaches the human with the
    policy's reason and grant scopes, ``deny`` reaches the model with its
    reason before anything runs (the session would refuse it anyway — this
    just says why up front). With no workspace the tool cannot touch anything
    — let it run so ``require_workspace`` surfaces its setup hint instead of
    a confusing denial. With a live workspace but malformed args or a broken
    policy, fail closed: ask rather than run unjudged.
    """
    if not ops or not set(ops) <= {"read", "write"}:
        # No op would allow every call: refuse it where the tool is defined.
        raise UserError(
            f"path_permission() takes 'read' and/or 'write', got {ops!r}",
            hint='e.g. path_permission("read") for a tool that reads its path',
        )

    def _permission(
        args: dict[str, Any], ctx: RunContext[Any]
    ) -> "Verdict | Awaitable[Verdict]":
        workspace = ctx.workspace
        if workspace is None:
            return Verdict("allow")
        path = args.get("path", ".")
        if not isinstance(path, str):
            return _UNJUDGED
        try:
            return _judged(
                *(workspace.decide_path(path, write=op == "write") for op in ops)
            )
        except Exception:  # noqa: BLE001 — never run unjudged on a bad policy
            return _UNJUDGED

    return _permission


def _judged(
    *verdicts: "Verdict | Awaitable[Verdict]",
) -> "Verdict | Awaitable[Verdict]":
    """The session's verdicts merged, most restrictive wins — at once when it
    answered at once, else as an awaitable (a session that had to ask
    elsewhere). Either way a failure asks rather than running unjudged."""
    if not any(inspect.isawaitable(v) for v in verdicts):
        return merge_verdicts(*cast("tuple[Verdict, ...]", verdicts))

    async def _settle() -> Verdict:
        async def one(v: "Verdict | Awaitable[Verdict]") -> Verdict:
            return await v if inspect.isawaitable(v) else v

        try:
            return merge_verdicts(*await asyncio.gather(*(one(v) for v in verdicts)))
        except Exception:  # noqa: BLE001 — same fail-closed rule as the sync path
            return _UNJUDGED

    return _settle()


# ---------------------------------------------------------------------------
# Renderers — the strings the model actually sees
# ---------------------------------------------------------------------------


def _render_file_content(result: Any, ctx: RunContext[Any]) -> Any:
    if not isinstance(result, FileContent):
        return result
    if result.total_lines == 0:
        return f"{result.path} (empty file)"
    if not result.content:
        # The requested start is past the last line — don't print a backwards
        # range like "lines 1000-10 of 10".
        return (
            f"{result.path}: start line {result.start} is past the last line "
            f"({result.total_lines})."
        )
    # Truncation is already visible: end < total_lines (more to page), the clip
    # notice inside content, or the oversized note appended by read_text.
    header = (
        f"{result.path} (lines {result.start}-{result.end} of {result.total_lines})"
    )
    return f"{header}\n{result.content}"


def _render_entries(result: Any, ctx: RunContext[Any]) -> Any:
    if not isinstance(result, list) or not all(
        isinstance(item, DirEntry) for item in result
    ):
        return result
    if not result:
        return "(no entries)"
    lines = []
    for entry in result:
        suffix = ""
        if entry.symlink_target is not None:
            suffix = f"  -> {entry.symlink_target}"
        if entry.is_dir:
            lines.append(f"{entry.path}/{suffix}")
        elif entry.size is not None:
            lines.append(f"{entry.path}  ({entry.size} bytes){suffix}")
        else:
            lines.append(f"{entry.path}{suffix}")
    if getattr(result, "truncated", False):
        lines.append(
            f"… (truncated at {len(result)} entries; narrow the path/pattern "
            "or raise max_results)"
        )
    return "\n".join(lines)


def _render_matches(result: Any, ctx: RunContext[Any]) -> Any:
    if not isinstance(result, list) or not all(
        isinstance(item, GrepMatch) for item in result
    ):
        return result
    if not result:
        return "(no matches)"
    lines = [f"{m.path}:{m.line}: {m.text}" for m in result]
    if getattr(result, "truncated", False):
        lines.append(
            f"… (truncated at {len(result)} matches; narrow the search "
            "or raise max_matches)"
        )
    return "\n".join(lines)


# The web UI's files-changed card reads these two renderings to tell a call
# that changed its file from one that didn't, and which file (changedFile in
# web/static/js/chat/changed-files.js): keep the success forms in step with it.
def _render_file_change(result: Any, ctx: RunContext[Any]) -> Any:
    if not isinstance(result, FileChange):
        return result
    if not result.ok:
        return result.message or "no change"
    if result.action == "unchanged":
        return result.message or f"{result.path} unchanged"
    return f"{result.action} {result.path} ({result.bytes_written} bytes)"


def _render_edit_result(result: Any, ctx: RunContext[Any]) -> Any:
    if not isinstance(result, EditResult):
        return result
    if not result.ok:
        return result.message or "edit failed"
    if not result.changed:
        return f"{result.path}: no change (old text == new text)"
    plural = "" if result.replacements == 1 else "s"
    return f"edited {result.path} ({result.replacements} replacement{plural})"


# ---------------------------------------------------------------------------
# File tools
# ---------------------------------------------------------------------------


@tool(
    name="read_file",
    idempotent=True,
    description=(
        "Read a UTF-8 text file.\n"
        "- path is workspace-relative (e.g. 'src/app.py') or absolute.\n"
        "- Large files are truncated; use start/end (1-based line numbers, inclusive) "
        "to read in pages.\n"
        "- Binary and non-UTF-8 files are refused; where there is a shell, "
        "inspect those with it instead (file, xxd, iconv, ...)."
    ),
    permission=path_permission("read"),
    result_renderer=_render_file_content,
)
async def read_file(
    ctx: RunContext[Any],
    path: Annotated[str, "Workspace-relative or absolute file path."],
    start: Annotated[
        int | None, Field(default=None, ge=1, description="1-based start line.")
    ] = None,
    end: Annotated[
        int | None,
        Field(default=None, ge=1, description="1-based inclusive end line."),
    ] = None,
) -> FileContent:
    return await require_workspace(ctx).read_text(path, start=start, end=end)


# Anthropic's documented per-image limit — the strictest current provider —
# is 5 MB of base64, which is 3.75 MB of image. Deliberately not a
# policy/config knob: the cap is UX (fewer wire 400s), not a safety valve.
VIEW_IMAGE_MAX_BYTES = 5 * 1024 * 1024 * 3 // 4
# What to do about an image over the cap. Names no path (the error already
# does) and writes a copy: the original may be the user's own file.
DOWNSCALE_HINT = (
    "Where there is a shell, make a smaller copy and view that, e.g. "
    "`sips -Z 1568 in.jpg --out small.jpg` (macOS) or "
    "`magick in.jpg -resize 1568x1568 small.jpg`."
)


@tool(
    name="view_image",
    idempotent=True,
    description=(
        "Look at an image file: the image itself is returned for you to see.\n"
        "- path is workspace-relative (e.g. 'shots/app.png') or absolute.\n"
        "- Supported: jpg, jpeg, png, gif, webp.\n"
        "- Images over 3.75 MB are refused; view a smaller copy instead."
    ),
    permission=path_permission("read"),
    returns_images=True,
)
async def view_image(
    ctx: RunContext[Any],
    path: Annotated[str, "Workspace-relative or absolute image path."],
) -> list[ContentPart]:
    session = require_workspace(ctx)
    mime = image_mime(path)
    if mime is None:
        raise ToolError(
            f"Not a supported image type: {path!r}",
            hint="view_image reads jpg, jpeg, png, gif, or webp files.",
        )
    try:
        file = await session.read_bytes(path, max_bytes=VIEW_IMAGE_MAX_BYTES)
    except FileTooLargeError as exc:
        raise ToolError(str(exc), hint=DOWNSCALE_HINT) from exc
    # Sent as the type its bytes are: a provider refuses a mismatch.
    mime = sniff_image_mime(file.data)
    if mime is None:
        raise ToolError(
            f"Not a supported image: {path!r} is not PNG, JPEG, GIF or WebP inside",
            hint="Convert it first where there is a shell, e.g. `magick in out.png`.",
        )
    data = base64.b64encode(file.data).decode("ascii")
    return [TextPart(file.path), ImagePart(data=data, mime_type=mime)]


@tool(
    name="write_file",
    description=(
        "Create or overwrite a UTF-8 text file.\n"
        "- path is workspace-relative or absolute.\n"
        "- Writes the full content; parent directories are created automatically.\n"
        "- Prefer edit_file for targeted changes to an existing file — write_file "
        "replaces the whole file and loses anything you did not include.\n"
        "- Generating very large content in one call is slow and may be cut off "
        "mid-stream; split large output into multiple files, or write the file's "
        "skeleton first and extend it with edit_file.\n"
        "- Set create_only=true to fail instead of overwriting an existing file."
    ),
    permission=path_permission("write"),
    result_renderer=_render_file_change,
    # Mutates the shared workspace: run as an execution barrier so two writes
    # (or a write racing a shell command) cannot interleave within one turn.
    parallel=False,
    retries=_NO_RETRY,
)
async def write_file(
    ctx: RunContext[Any],
    path: Annotated[str, "Workspace-relative or absolute file path."],
    content: Annotated[str, "Full file content to write."],
    create_only: Annotated[
        bool,
        Field(default=False, description="If true, never overwrite an existing file."),
    ] = False,
) -> FileChange:
    return await require_workspace(ctx).write_text(
        path, content, create_only=create_only
    )


@tool(
    name="edit_file",
    description=(
        "Replace exact text in a workspace file.\n"
        "- old must match the file content exactly, including whitespace and "
        "indentation — read_file first and copy the span verbatim.\n"
        "- Fails if old matches zero times, or multiple times without "
        "replace_all; on a multi-match failure, include more surrounding "
        "context to make the span unique.\n"
        "- Set replace_all=true to replace every occurrence (e.g. renaming a "
        "symbol across one file)."
    ),
    permission=path_permission("read", "write"),
    result_renderer=_render_edit_result,
    # Mutates the shared workspace — barrier, same as write_file.
    parallel=False,
    retries=_NO_RETRY,
)
async def edit_file(
    ctx: RunContext[Any],
    path: Annotated[str, "Workspace-relative or absolute file path."],
    old: Annotated[str, "Exact existing text to replace."],
    new: Annotated[str, "Replacement text."],
    replace_all: Annotated[
        bool,
        Field(default=False, description="Replace every occurrence of old."),
    ] = False,
) -> EditResult:
    return await require_workspace(ctx).edit_text(
        path, old, new, replace_all=replace_all
    )


@tool(
    name="list_files",
    idempotent=True,
    description=(
        "List files and directories in the workspace.\n"
        "- Without pattern: lists the direct children of path (directories "
        "end with '/').\n"
        "- With pattern: returns paths matching a glob relative to path, e.g. "
        "'**/*.py' for all Python files recursively. In a git repository, "
        "git-ignored paths are left out unless path is itself ignored.\n"
        "- Hidden files (dotfiles) are skipped unless include_hidden=true.\n"
        "- Symlinks are shown with their resolved target ('link -> /target')."
    ),
    permission=path_permission("read"),
    result_renderer=_render_entries,
)
async def list_files(
    ctx: RunContext[Any],
    path: Annotated[
        str,
        "Directory to list, workspace-relative or absolute ('.' is the workspace root).",
    ] = ".",
    pattern: Annotated[
        str | None,
        Field(default=None, description="Optional glob pattern, e.g. '**/*.py'."),
    ] = None,
    include_hidden: Annotated[
        bool, Field(default=False, description="Include dotfiles/directories.")
    ] = False,
    max_results: Annotated[
        int | None,
        Field(
            default=None,
            ge=1,
            le=1000,
            description="Maximum results returned (defaults to the workspace limit, 500).",
        ),
    ] = None,
) -> list[DirEntry]:
    session = require_workspace(ctx)
    try:
        return await session.list_files(
            path,
            pattern=pattern,
            include_hidden=include_hidden,
            max_results=max_results,
        )
    except WorkspaceError as exc:
        # Models sometimes address the root by the workspace's *name*. The
        # miss round-trips anyway, so make the retry a certainty: put the
        # actual root path in the error.
        root = getattr(session, "root", None)
        root_name = Path(root).expanduser().resolve().name if root else None
        if exc.hint is None and root_name and path.strip().strip("/") == root_name:
            exc.hint = (
                f"{root_name!r} is the workspace's name, not a path inside it "
                "— the root itself is '.'; try list_files('.')."
            )
        raise


@tool(
    name="grep_files",
    idempotent=True,
    description=(
        "Search file contents in the workspace with a regular expression "
        "(Python re syntax).\n"
        "- Returns matching lines as 'path:line: text', capped at max_matches.\n"
        "- Scope the search with path (a directory, searched recursively, or "
        "a single file) and/or glob (filename pattern, e.g. '*.py').\n"
        "- Dotfiles are skipped unless include_hidden=true; binary files and "
        "policy-denied paths are always skipped.\n"
        "- In a git repository, git-ignored files are skipped unless path "
        "is itself ignored (e.g. path='node_modules' searches it)."
    ),
    permission=path_permission("read"),
    result_renderer=_render_matches,
)
async def grep_files(
    ctx: RunContext[Any],
    pattern: Annotated[str, "Regular expression to search for."],
    path: Annotated[str, "Directory (or single file) to search."] = ".",
    glob: Annotated[
        str | None,
        Field(
            default=None,
            description="Only search files matching this glob, e.g. '*.py'.",
        ),
    ] = None,
    ignore_case: Annotated[
        bool, Field(default=False, description="Case-insensitive matching.")
    ] = False,
    include_hidden: Annotated[
        bool, Field(default=False, description="Also search dotfiles/dirs.")
    ] = False,
    max_matches: Annotated[
        int | None,
        Field(
            default=None,
            ge=1,
            le=1000,
            description="Maximum matches returned (defaults to the workspace limit, 100).",
        ),
    ] = None,
) -> list[GrepMatch]:
    return await require_workspace(ctx).grep(
        pattern,
        path=path,
        glob=glob,
        ignore_case=ignore_case,
        include_hidden=include_hidden,
        max_matches=max_matches,
    )


# ---------------------------------------------------------------------------
# Shell tool
# ---------------------------------------------------------------------------


def _shell_permission(
    args: dict[str, Any], ctx: RunContext[Any]
) -> "Verdict | Awaitable[Verdict]":
    # With no workspace nothing can run — require_workspace raises its setup
    # hint, so don't hide it behind an approval prompt. With a workspace but
    # malformed args or a broken policy, fail closed: ask rather than run
    # unjudged (validation then fails after approval; nothing runs unasked).
    workspace = ctx.workspace
    if workspace is None:
        return Verdict("allow")
    command = args.get("command")
    cwd = args.get("cwd", ".")
    if not isinstance(command, str) or not isinstance(cwd, str):
        return _UNJUDGED
    try:
        # The session's combined verdict: static command rules merged with
        # the path ACL over the command's path claims and working directory.
        return _judged(workspace.decide_command(command, cwd))
    except Exception:  # noqa: BLE001 — never run unjudged on a bad policy
        return _UNJUDGED


def _render_command_result(result: Any, ctx: RunContext[Any]) -> Any:
    if isinstance(result, ProcessStart):
        return (
            f"started background process {result.process_id} "
            f"(pid {result.pid}). read_process_output"
            f"('{result.process_id}') reads its output; "
            f"kill_process('{result.process_id}') stops it."
        )
    if not isinstance(result, CommandResult):
        return result
    if result.process_id:
        return _render_moved(result)
    if result.timed_out:
        return f"command timed out\n{result.stderr}".strip()
    parts = [f"exit code: {result.exit_code}"]
    if result.stdout.strip():
        parts.append(result.stdout.rstrip("\n"))
    if result.stderr.strip():
        # Hoisted to a local: a backslash inside an f-string expression is a
        # SyntaxError on Python 3.10/3.11 (allowed only from 3.12 / PEP 701).
        stderr_body = result.stderr.rstrip("\n")
        parts.append(f"--- stderr ---\n{stderr_body}")
    if len(parts) == 1:
        parts.append("(no output)")
    return "\n".join(parts)


_EARLIER_DROPPED = "[... earlier output dropped: only the newest output is kept ...]"


def _render_moved(result: CommandResult) -> str:
    """A command moved to the background at its timeout.

    The process id comes first, where no clipping of the result reaches it:
    the web UI reads it there (``web/api/sessions.py``, ``render/tools.js``),
    as it does the id of a started one. The output is cut to what the call
    may return, newest kept, like a read.
    """
    pid = result.process_id
    head = f"moved to background as process {pid} (pid {result.pid})"
    if result.timeout is not None:
        seconds = float(result.timeout)
        head += f" after {int(seconds) if seconds.is_integer() else seconds}s"
    if result.exit_code is None:
        head += (
            f": still running. read_process_output('{pid}') reads what it "
            f"writes from here on; kill_process('{pid}') stops it."
        )
    else:
        head += f": it has since exited with code {result.exit_code}."
    body = result.stdout.rstrip("\n")
    if not body.strip():
        return f"{head}\n(no output so far)"
    label = "--- output so far ---"
    dropped = result.truncated
    limit = output_limit()
    if limit is not None:
        # Room for the notice only where there is one: the cursor has moved
        # past whatever is cut, so cutting more than needed loses it.
        room = limit - len(head) - len(label) - 2
        if dropped or len(body) > room:
            room = max(0, room - len(_EARLIER_DROPPED) - 1)
            body, dropped = body[max(0, len(body) - room) :], True
    return "\n".join([head, label, *([_EARLIER_DROPPED] if dropped else []), body])


@tool(
    name="shell",
    description=(
        "Run a non-interactive shell command in the workspace.\n"
        "- cwd is workspace-relative; the command starts there.\n"
        "- Each call is a fresh process: nothing persists between calls (a cd "
        "or an exported variable does not carry over). Chain steps in one "
        "command with && (or set cwd=).\n"
        "- No TTY and no interactive input: never run editors, REPLs, or "
        "anything that prompts (use non-interactive flags like --yes "
        "instead). A process a foreground command leaves running (cmd &) "
        "that keeps its output open is killed once the command exits.\n"
        "- A command still running at its timeout is moved to the background "
        "rather than killed, where the workspace supports that: the result "
        "gives its process id and its output so far, and from then on it is "
        "a background process like one started with background=true.\n"
        "- background=true starts the command as a background process and "
        "returns its process id immediately — the way to run dev servers, "
        "watchers, and long builds or test runs. Check it with "
        "read_process_output (soon after starting, to catch startup errors), "
        "stop it with kill_process. No timeout applies; the process dies "
        "with the session.\n"
        "- stdout/stderr are captured and truncated when large; pipe through "
        "filters (grep, head, tail) to keep output focused.\n"
        "- Paths a command names (arguments, redirect targets, cwd) are "
        "checked against the same rules as the file tools: the shell is not "
        "a way around them.\n"
        "- The command runs as the host user and is NOT OS-sandboxed. Never "
        "run destructive commands (rm -rf, git reset --hard, force-push, ...) "
        "unless the user explicitly asked.\n"
        "- Prefer the dedicated tools over shell equivalents: read_file over "
        "cat, grep_files over grep/rg, list_files over ls/find, edit_file "
        "over sed."
    ),
    permission=_shell_permission,
    result_renderer=_render_command_result,
    # A command can mutate anything in the workspace — barrier, so it never
    # races file tools or another command within one turn. background=true
    # keeps the barrier: the *start* is still an ordered side effect.
    parallel=False,
    retries=_NO_RETRY,
)
async def shell(
    ctx: RunContext[Any],
    command: Annotated[str, "Shell command line to run."],
    cwd: Annotated[str, "Workspace-relative working directory."] = ".",
    timeout: Annotated[
        float | None,
        Field(
            default=None,
            ge=1,
            description=(
                "Seconds to wait for the command, in place of the "
                "workspace's default (ignored with background=true)."
            ),
        ),
    ] = None,
    background: Annotated[
        bool,
        Field(
            default=False,
            description=(
                "Start the command as a background process (see the tool description)."
            ),
        ),
    ] = False,
    description: Annotated[
        str | None,
        Field(
            default=None,
            description=(
                "One short sentence, in the conversation's language, saying "
                "what the command does — shown to the user as the command's "
                "title. Omit only for a single short, self-explanatory "
                "command; always give one for chained, piped or long commands."
            ),
        ),
    ] = None,
) -> CommandResult | ProcessStart:
    # description is display chrome for UI consumers; execution and the
    # approval policy ignore it deliberately — model-authored prose must
    # never soften how a command is judged or reviewed. background goes
    # through the same _shell_permission verdict (it only reads
    # command/cwd), so backgrounding cannot soften the judgment either.
    session = require_workspace(ctx)
    if background:
        return await session.spawn(command, cwd=cwd)
    # Returned as awaited, with nothing in between: a command moved to the
    # background is known by this result alone.
    return await session.run(
        command,
        cwd=cwd,
        timeout=timeout,
        on_timeout="background",
        on_output=_OutputTail(progress_reporter()),
    )


class _OutputTail:
    """A running command's output as its call's progress: the newest
    :data:`PROGRESS_CAP` characters, reported on every chunk — the reporter
    keeps only the latest and sends a few a second."""

    def __init__(self, report: ProgressReporter) -> None:
        self._report = report
        self._text = ""

    def __call__(self, text: str) -> None:
        self._text = (self._text + text)[-PROGRESS_CAP:]
        self._report(self._text)


# ---------------------------------------------------------------------------
# Background process tools
# ---------------------------------------------------------------------------


def _render_process_output(result: Any, ctx: RunContext[Any]) -> Any:
    if not isinstance(result, ProcessOutput):
        return result
    if result.status == "running":
        status = f"process {result.process_id}: running"
    elif result.status == "killed":
        status = f"process {result.process_id}: killed"
    else:
        status = f"process {result.process_id}: exited with code {result.exit_code}"
    parts = [status]
    if result.truncated:
        parts.append(
            "[... earlier output dropped: only the newest output is kept "
            "between reads ...]"
        )
    body = result.output.rstrip("\n")
    parts.append(body if body.strip() else "(no new output)")
    return "\n".join(parts)


@tool(
    name="read_process_output",
    description=(
        "Read new output from a background process: one started with "
        "shell(background=true), or a shell command moved to the background "
        "at its timeout.\n"
        "- Returns everything the process wrote since the last read (stdout "
        "and stderr merged), plus its status: running, or exited with its "
        "exit code.\n"
        "- Returns immediately — it reports what is there now, never waits "
        "for more. If a just-started process shows no output yet, do other "
        "work before reading again rather than polling in a tight loop.\n"
        "- Reading an exited process is fine: it reports the exit code and "
        "whatever output remains.\n"
        "- Between reads only the newest output is buffered (older text is "
        "dropped and noted), so poll before output you care about scrolls "
        "away."
    ),
    result_renderer=_render_process_output,
)
async def read_process_output(
    ctx: RunContext[Any],
    process_id: Annotated[str, "Process id a shell call returned."],
) -> ProcessOutput:
    return await require_workspace(ctx).read_process_output(process_id)


def _preview(command: str, limit: int = 60) -> str:
    """One-line command preview for the status reminder.

    The literal closing tag is neutralized so a crafted command cannot break
    out of the reminder wrapper. Wrapper integrity only, not secrecy — the
    command already appears verbatim in the transcript as the shell call's
    arguments.
    """
    line = " ".join(command.split()).replace("</system-reminder>", "[/system-reminder]")
    return line if len(line) <= limit else line[: limit - 1] + "…"


def background_process_reminder(
    ctx: RunContext[Any],
) -> "list[TranscriptEntry] | None | Awaitable[list[TranscriptEntry] | None]":
    """Per-turn view injector: one transient status line per background process.

    Running processes are re-shown every turn, so the model keeps the id and
    the fact that the process exists in view without polling; an exited
    process is announced until a ``read_process_output``/``kill_process``
    delivers its exit (``exit_seen``), then disappears. Announce-until-seen
    beats notify-exactly-once here because injected entries are never
    persisted — a one-shot notice would be lost to a retry or resume.

    Contributed by the workspace plugin (``WorkspaceLike.view_injectors()``); the same
    transient-view mechanism as the todo reminder, so the lines neither
    accumulate in the transcript nor bust the cached prompt prefix.
    """
    lister = getattr(ctx.workspace, "background_processes", None)
    if lister is None:  # no workspace, or a backend without background support
        return None
    listed = lister()
    if inspect.isawaitable(listed):  # a session that has to ask elsewhere

        async def _later() -> list[TranscriptEntry] | None:
            return _process_reminder(await listed)

        return _later()
    return _process_reminder(listed)


def _process_reminder(statuses: list[ProcessStatus]) -> list[TranscriptEntry] | None:
    procs = [p for p in statuses if p.status == "running" or not p.exit_seen]
    if not procs:
        return None
    lines = []
    for p in procs:
        if p.status == "running":
            lines.append(f"- {p.process_id} running: {_preview(p.command)}")
        else:
            code = "unknown" if p.exit_code is None else p.exit_code
            lines.append(
                f"- {p.process_id} {p.status} (exit code {code}): "
                f"{_preview(p.command)} — call "
                f"read_process_output('{p.process_id}') for its final output"
            )
    body = "\n".join(lines)
    return [
        InputEntry(
            role="user",
            content=f"<system-reminder>\nBackground processes:\n{body}\n</system-reminder>",
        )
    ]


@tool(
    name="kill_process",
    description=(
        "Kill a background process: one started with shell(background=true), "
        "or a shell command moved to the background at its timeout.\n"
        "- Kills the whole process group (children included) and returns its "
        "final status plus any unread output.\n"
        "- Killing an already-exited process is not an error: it reports how "
        "the process ended.\n"
        "- Background processes also die automatically when the session "
        "ends, but kill promptly what you no longer need (a dev server "
        "holding a port, a watcher holding files)."
    ),
    result_renderer=_render_process_output,
    # Killing changes what every later command observes (ports freed, files
    # no longer being written) — barrier, same as shell.
    parallel=False,
    # Not idempotent: killing twice is harmless, but the first kill takes the
    # unread output, so a second returns none of it.
    retries=_NO_RETRY,
)
async def kill_process(
    ctx: RunContext[Any],
    process_id: Annotated[str, "Process id a shell call returned."],
) -> ProcessOutput:
    return await require_workspace(ctx).kill_process(process_id)
