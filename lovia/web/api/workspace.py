"""Workspace routes: the Files panel's read-only window into an agent's files.

lovia web is a personal assistant, so the panel's first job is "what did the
assistant change" — the chat's own files, plus what else git sees
uncommitted (:mod:`lovia.web.changes`), each with its diff — with breadcrumb
browsing, text content, and raw bytes (image preview / download) behind it.

Every read runs through a session forced to a **readonly** policy built from
the chat's workspace config, in the chat's mode
(:func:`~lovia.web.workspaces.open_view`). The agent's own mode may answer
``ask`` for approval-gated operations, but a web GET has no approval flow —
what would ask (and everything the agent's ``denied_paths`` hide, e.g.
``.env*``) is a plain ``deny``, which the session raises as
:class:`PermissionDeniedError`. Outside the root the view reads only where
the mode does unasked (coding, trusted), so a file the chat wrote there
(``~/.bashrc``, a scratch file) lists and opens like any other. The panel can
never see more than the agent itself could read without asking. That is the
only access rule: a path the panel doesn't surface — an inline image the
assistant wrote, a tool card's "open in Files" — still opens when asked for
by name.

The session is opened where the files are, so a chat working on a remote
host is served by the same routes: nothing here touches this machine's disk
except ``raw`` for a local file, which keeps ``FileResponse`` (ranges,
``sendfile``) instead of carrying bytes through the session.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import mimetypes
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

try:
    from fastapi import APIRouter, Query, Request
    from fastapi.responses import FileResponse, Response, StreamingResponse
    from starlette.background import BackgroundTask
except ImportError as exc:  # pragma: no cover - depends on optional env
    from .._deps import raise_missing_web_extra

    raise_missing_web_extra(exc)

from ...exceptions import UserError
from ...workspace import (
    LocalWorkspace,
    PermissionDeniedError,
    RemoteWorkspace,
    WorkspaceDisconnectedError,
    WorkspaceError,
    WorkspacePolicy,
)
from ...workspace.errors import FileTooLargeError
from ...workspace.paths import resolve_path
from ...workspace.protocol import WorkspaceSession
from .. import changes, desktop
from ..auth import is_local_name
from ..errors import WebError
from ..media import is_preview_image, preview_image_mime
from ..processes import OUTPUT_PAGE_CHARS
from ..schemas import (
    ChangesRequest,
    DesktopRequest,
    ProcessInfo,
    ProcessOutputPage,
    WorkspaceChanges,
    WorkspaceDiff,
    WorkspaceEntry,
    WorkspaceFile,
    WorkspaceInfo,
    WorkspaceListing,
    WorkspacePaths,
)
from ..workspaces import ChatBinding, WorkspaceRef, files_config, open_view
from .deps import RouterDeps
from .routing import GuardedRoute

FilesConfig = LocalWorkspace | RemoteWorkspace


def _io_error(exc: OSError) -> WebError:
    """What the system itself refused or could not do (no permission, a full
    disk) — raised here for a local workspace, sent back by the host for a
    remote one."""
    if isinstance(exc, PermissionError):
        return WebError.from_exc(403, "path_denied", exc)
    return WebError.from_exc(500, "workspace_io_error", exc)


@asynccontextmanager
async def _view(
    cfg: FilesConfig, *, git: bool = False, policy: WorkspacePolicy | None = None
) -> AsyncIterator[WorkspaceSession]:
    """A per-request :func:`~lovia.web.workspaces.open_view` session, with
    what goes wrong in it said as an HTTP error. Only the change list and
    diff pass ``git``; ``policy`` opens ``cfg`` under it instead of the
    view's (a restore's, :mod:`lovia.web.originals`).
    """
    session: WorkspaceSession
    try:
        if policy is not None:
            session = await replace(cfg, policy=policy).open()
        else:
            session = await open_view(cfg, git=git, outside=True)
    except UserError as exc:  # the root is gone (moved, deleted)
        raise WebError.from_exc(404, "file_not_found", exc) from exc
    except WorkspaceError as exc:  # no way through to the host
        raise WebError.from_exc(502, "workspace_unreachable", exc) from exc
    except OSError as exc:
        raise _io_error(exc) from exc
    try:
        yield session
    except PermissionDeniedError as exc:
        raise WebError.from_exc(403, "path_denied", exc) from exc
    except FileTooLargeError as exc:
        raise WebError.from_exc(413, "file_too_large", exc) from exc
    except WorkspaceDisconnectedError as exc:
        raise WebError.from_exc(502, "workspace_unreachable", exc) from exc
    except asyncio.TimeoutError as exc:
        raise WebError(
            502, "workspace_unreachable", "the workspace's host stopped answering"
        ) from exc
    # "Not a file: …", "Not a directory: …", a path that isn't there.
    except (
        FileNotFoundError,
        NotADirectoryError,
        IsADirectoryError,
        WorkspaceError,
        UserError,
    ) as exc:
        raise WebError.from_exc(404, "file_not_found", exc) from exc
    except OSError as exc:
        raise _io_error(exc) from exc
    finally:
        await session.close()


async def _must_read(session: WorkspaceSession, path: str) -> None:
    """403 unless ``path`` reads without asking — stricter than the session
    itself, which lets an ``ask`` through for the tool layer to settle."""
    verdict = session.decide_path(path)
    if inspect.isawaitable(verdict):  # a remote session asks its host
        verdict = await verdict
    if verdict.action != "allow":
        raise WebError(403, "path_denied", "path not readable")


def _root_name(cfg: FilesConfig) -> str:
    if isinstance(cfg, RemoteWorkspace):
        return PurePosixPath(cfg.root).name or cfg.host.name
    # Same normalization LocalWorkspaceSession applies to its root.
    return Path(cfg.root).expanduser().resolve().name or "workspace"


# Entries one /api/workspace/paths asks the session for. Directories count
# toward it (a glob lists the files' ancestors too), so it is a little more
# than that many files; past it the composer's `@` menu says the list is cut.
_PATHS_CAP = 20_000

# Lines per /api/workspace/file page — small enough that the session's char
# cap (50k) rarely clips within one page, so `truncated` ≈ "more lines exist".
_PAGE_LINES = 500

# How much of a file tells text from binary (the heuristic grep uses).
_SNIFF_BYTES = 1024

# One piece of a file read from a session for ``raw``. Each is a message of
# its own over a remote connection: small enough that a slow link shows
# progress (and keeps answering other requests in between), large enough that
# the round trip per piece doesn't matter.
_RAW_CHUNK = 256 * 1024


def _etag(size: int, mtime: float | None) -> str:
    """A validator for a file known only by its size and mtime — what
    ``FileResponse`` derives its own from."""
    return f'"{hashlib.md5(f"{mtime}-{size}".encode(), usedforsecurity=False).hexdigest()}"'


def _not_modified(request: Request, etag: str | None) -> bool:
    if_none_match = request.headers.get("if-none-match")
    if not etag or not if_none_match:
        return False
    candidates = {
        stripped.removeprefix("W/")
        for t in if_none_match.split(",")
        if (stripped := t.strip())
    }
    # "*" matches any current representation (RFC 9110 §13.1.2).
    return "*" in candidates or etag.removeprefix("W/") in candidates


def _attachment(name: str) -> str:
    """A ``Content-Disposition`` that downloads as ``name`` (RFC 6266)."""
    quoted = quote(name)
    if quoted == name:
        return f'attachment; filename="{name}"'
    return f"attachment; filename*=utf-8''{quoted}"


def raw_head(
    name: str, size: int, max_bytes: int, download: bool
) -> tuple[str, dict[str, str]]:
    """The media type and headers raw bytes answer with for a file called
    ``name`` — once it is one served at all. Shared by the workspace's
    ``raw`` and a chat's attachments (``api/attachments.py``)."""
    if size > max_bytes:
        raise WebError(413, "file_too_large", "file too large")
    # Prefer the explicit preview map so a nosniff'd inline image carries a
    # correct, OS-stable Content-Type; fall back to mimetypes for non-images
    # (only served via download=1 anyway).
    is_pdf = name.lower().endswith(".pdf")
    media_type = (
        "application/pdf"
        if is_pdf
        else preview_image_mime(name) or mimetypes.guess_type(name)[0]
    )
    # Inline only browser-renderable images (by extension) plus PDF, whose
    # in-browser viewer is sandboxed away from the page's origin (no DOM or
    # cookie access — the Files panel embeds it for preview). SVG is excluded
    # (it can carry scripts — a crafted upload would be a stored-XSS vector);
    # it stays reachable via download=1. See lovia/web/media.py.
    inline_ok = is_preview_image(name) or is_pdf
    if not download and not inline_ok:
        raise WebError(
            415, "unsupported_file_type", "inline preview is images and PDFs only"
        )
    # `no-cache` = cache but revalidate: the viewer re-opens the same URL
    # constantly, so unchanged files answer 304 from the ETag instead of
    # re-sending bytes. An <img> the page already shows is reused without
    # asking at all: the page's own `v=` is for that (core/util.js).
    # `nosniff` stops a browser from MIME-sniffing a mislabeled file (e.g. a
    # non-image named .png) and rendering it as HTML — defense in depth for
    # serving user-uploaded bytes inline, on top of the images-only gate.
    return media_type or "application/octet-stream", {
        "cache-control": "no-cache",
        "x-content-type-options": "nosniff",
    }


def serve_local(
    target: Path, request: Request, download: bool, max_bytes: int
) -> Response:
    """Raw bytes of a file on this machine, straight off the disk."""
    if not target.is_file():
        raise WebError(404, "file_not_found", "no such file")
    try:
        stat_result = target.stat()
    except OSError as exc:  # vanished between the is_file check and here
        raise WebError(404, "file_not_found", "no such file") from exc
    media_type, headers = raw_head(
        target.name, stat_result.st_size, max_bytes, download
    )
    response = FileResponse(
        target,
        media_type=media_type,
        stat_result=stat_result,
        filename=target.name if download else None,
        content_disposition_type="attachment" if download else "inline",
        headers=headers,
    )
    etag = response.headers.get("etag")
    if etag and _not_modified(request, etag):
        return Response(status_code=304, headers={"etag": etag, **headers})
    return response


def build_workspace_router(
    deps: RouterDeps,
    counter: Callable[[str, FilesConfig], Awaitable[changes.CountFn | None]]
    | None = None,
) -> APIRouter:
    """``counter`` (the originals' :class:`~lovia.web.originals.Baselines`)
    gives a chat's change list its counts from the versions it kept."""
    router = APIRouter(route_class=GuardedRoute)

    async def require_cfg(
        agent_name: str | None, chat: str | None = None, root: str | None = None
    ) -> FilesConfig:
        """The workspace config to serve: the chat's with ``session_id`` —
        as its runs get it, in its mode, which decides what the view reads
        outside the root (:func:`~lovia.web.workspaces.open_view`) — else
        ``root`` (a draft's, checked like a new chat's), else the agent's own."""
        if chat is not None:
            meta = await deps.store.get(chat)
            if meta is None:
                raise WebError(404, "session_not_found", "session not found")
            agent = deps.pick(deps.agent_of(meta))
            binding = deps.chat_binding(agent, meta)
            cfg = files_config(deps.effective_agent(agent, binding, hooks=False))
            if cfg is None:
                raise WebError(404, "feature_unavailable", "agent has no workspace")
            return cfg
        agent = deps.pick(agent_name)
        cfg = files_config(agent)
        if cfg is None:
            raise WebError(404, "feature_unavailable", "agent has no workspace")
        # A chat only has a place of its own under an agent whose workspace
        # is local (see RouterDeps.chat_binding).
        if root is None or not isinstance(cfg, LocalWorkspace):
            return cfg
        if not WorkspaceRef.parse(root).remote:
            return replace(cfg, root=deps.admit_root(agent, root).as_posix())
        # Checked as a run there is, then built as one's workspace is: the
        # host its chats are connected to, the agent's limits and denials.
        there = ChatBinding(deps.admit(agent, root), None)
        remote = files_config(deps.at_root(agent, there))
        assert remote is not None
        return remote

    def entry_out(e: Any) -> WorkspaceEntry:
        return WorkspaceEntry(
            path=e.path,
            is_dir=e.is_dir,
            size=e.size,
            mtime=e.mtime,
            symlink_target=e.symlink_target,
        )

    @router.get("/api/workspace", response_model=WorkspaceInfo)
    async def workspace_info(
        agent: str | None = Query(None),
        chat: str | None = Query(None, alias="session_id"),
        root: str | None = Query(None, max_length=4096),
    ) -> WorkspaceInfo:
        cfg = await require_cfg(agent, chat, root)
        return WorkspaceInfo(name=_root_name(cfg))

    @router.get("/api/workspace/files", response_model=WorkspaceListing)
    async def list_dir(
        agent: str | None = Query(None),
        chat: str | None = Query(None, alias="session_id"),
        root: str | None = Query(None, max_length=4096),
        path: str = Query(".", max_length=4096),
    ) -> WorkspaceListing:
        """One directory level, dirs first; ``truncated`` when the workspace's
        listing cap (``max_list_results``) left entries out.

        Dotfiles included: the change list (git) names them, and a click there
        reveals the path in this tree. What the read rules don't allow (a
        ``.env``, a credential store) stays out as ever, and ``.git`` too."""
        cfg = await require_cfg(agent, chat, root)
        async with _view(cfg) as session:
            entries = await session.list_files(path, include_hidden=True)
        return WorkspaceListing(
            files=[
                entry_out(e) for e in entries if PurePosixPath(e.path).name != ".git"
            ],
            truncated=getattr(entries, "truncated", False),
        )

    @router.get("/api/workspace/paths", response_model=WorkspacePaths)
    async def list_paths(
        agent: str | None = Query(None),
        chat: str | None = Query(None, alias="session_id"),
        root: str | None = Query(None, max_length=4096),
        hidden: bool = Query(False),
    ) -> WorkspacePaths:
        """Every file under the root, for the composer's ``@`` menu to match
        against. The same listing the agent's ``list_files`` glob makes — git's
        ignore rules in a work tree, no dotfiles, nothing ``denied_paths``
        hide — run on the host for a remote chat. ``hidden``: dotfiles too,
        as the Files panel's tree shows them (its search), never ``.git``."""
        cfg = await require_cfg(agent, chat, root)
        async with _view(cfg) as session:
            entries = await session.list_files(
                ".", pattern="**/*", include_hidden=hidden, max_results=_PATHS_CAP
            )
        return WorkspacePaths(
            paths=[
                e.path
                for e in entries
                if not e.is_dir and ".git" not in PurePosixPath(e.path).parts
            ],
            truncated=getattr(entries, "truncated", False),
        )

    @router.post("/api/workspace/changes", response_model=WorkspaceChanges)
    async def list_changes(
        body: ChangesRequest,
        agent: str | None = Query(None),
        chat: str | None = Query(None, alias="session_id"),
        root: str | None = Query(None, max_length=4096),
    ) -> WorkspaceChanges:
        """The chat's own files (``paths``, as its tool calls spelled them),
        then the work tree's other uncommitted changes when the root is in
        git. Costs one ``stat`` per path and at most three git commands —
        never a walk of the tree — plus, for the chat's files that kept a
        version, a read of each within a byte budget."""
        cfg = await require_cfg(agent, chat, root)
        count = await counter(chat, cfg) if counter and chat else None
        async with _view(cfg, git=True) as session:
            return await changes.list_changes(session, body.paths, count)

    @router.get("/api/workspace/diff", response_model=WorkspaceDiff)
    async def file_diff(
        agent: str | None = Query(None),
        chat: str | None = Query(None, alias="session_id"),
        root: str | None = Query(None, max_length=4096),
        path: str = Query(..., min_length=1, max_length=4096),
        old: str | None = Query(None, max_length=4096),
    ) -> WorkspaceDiff:
        """One file against ``HEAD``, unified, cut to the workspace's shell
        output limit. ``old`` names a rename's former path."""
        cfg = await require_cfg(agent, chat, root)
        async with _view(cfg, git=True) as session:
            await _must_read(session, path)
            if old:
                await _must_read(session, old)
            diff = await changes.file_diff(
                session,
                path,
                old=old,
                limit=cfg.limits.max_shell_output_chars,
                # A local workspace's commands run in this machine's shell.
                windows=isinstance(cfg, LocalWorkspace) and os.name == "nt",
            )
        if diff is None:
            raise WebError(404, "feature_unavailable", "no git history to diff against")
        return diff

    @router.get("/api/workspace/file", response_model=WorkspaceFile)
    async def read_file(
        agent: str | None = Query(None),
        chat: str | None = Query(None, alias="session_id"),
        root: str | None = Query(None, max_length=4096),
        path: str = Query(..., max_length=4096),
        start: int = Query(1, ge=1),
    ) -> WorkspaceFile:
        """Text content in fixed line pages; flags binaries instead of decoding.

        The endpoint owns the page size: ``read_text`` treats ``end`` as the
        *requested* range (its char clipping doesn't move ``end``), so an
        explicit window keeps ``end``/``truncated`` an honest has-more signal
        for the viewer's Load-more.
        """
        cfg = await require_cfg(agent, chat, root)
        async with _view(cfg) as session:
            await _must_read(session, path)
            head = await session.read_bytes(path, length=_SNIFF_BYTES)
            if b"\0" in head.data:
                return WorkspaceFile(path=head.path, content="", binary=True)
            content = await session.read_text(
                path, start=start, end=start + _PAGE_LINES - 1
            )
        return WorkspaceFile(
            path=content.path,
            content=content.content,
            start=content.start,
            end=content.end,
            total_lines=content.total_lines,
            truncated=content.truncated,
        )

    @router.get("/api/workspace/raw")
    async def raw_file(
        request: Request,
        agent: str | None = Query(None),
        chat: str | None = Query(None, alias="session_id"),
        root: str | None = Query(None, max_length=4096),
        path: str = Query(..., max_length=4096),
        download: bool = Query(False),
    ) -> Response:
        """Raw bytes: inline for images and PDFs (viewer preview), attachment
        for any file when ``download=1`` — "take the file the assistant made"
        is a first-class action for an assistant UI."""
        cfg = await require_cfg(agent, chat, root)
        async with AsyncExitStack() as stack:
            session = await stack.enter_async_context(_view(cfg))
            await _must_read(session, path)
            max_bytes = cfg.limits.max_file_read_bytes
            if isinstance(cfg, LocalWorkspace):
                # Same normalization LocalWorkspaceSession applies to its root.
                root_path = Path(cfg.root).expanduser().resolve()
                target = resolve_path(root_path, path).abs
                return serve_local(target, request, download, max_bytes)
            entry = await session.stat(path)
            if entry.is_dir or entry.size is None:
                raise WebError(404, "file_not_found", "no such file")
            name, size = PurePosixPath(entry.path).name, entry.size
            media_type, headers = raw_head(name, size, max_bytes, download)
            headers["etag"] = _etag(size, entry.mtime)
            if _not_modified(request, headers["etag"]):
                return Response(status_code=304, headers=headers)
            headers["content-length"] = str(size)
            if download:
                headers["content-disposition"] = _attachment(name)
            # The session outlives this function: the body is read through it
            # a piece at a time, as the client takes it.
            held = stack.pop_all()

        async def pieces() -> AsyncIterator[bytes]:
            async with held:
                sent = 0
                while sent < size:
                    piece = await session.read_bytes(
                        path, offset=sent, length=min(_RAW_CHUNK, size - sent)
                    )
                    if not piece.data:
                        return  # it shrank under us: the client sees it cut short
                    sent += len(piece.data)
                    yield piece.data

        return StreamingResponse(
            pieces(),
            media_type=media_type,
            headers=headers,
            # For a body that is never started (the client already gone).
            background=BackgroundTask(held.aclose),
        )

    # ---- desktop: show in Finder, open in an editor ---------------------------
    # Mounted on an unguarded (loopback) server alone; see desktop.py.

    async def _desktop_target(
        request: Request,
        agent_name: str | None,
        chat: str | None,
        root: str | None,
        path: str,
    ) -> Path:
        """The entry on this disk, by the same read rule as ``raw``."""
        origin = request.headers.get("origin")
        if not is_local_name(request.headers.get("host")) or (
            origin is not None and not is_local_name(origin)
        ):
            raise WebError(
                403,
                "local_origin_required",
                "desktop actions need a browser on this machine",
            )
        cfg = await require_cfg(agent_name, chat, root)
        if not isinstance(cfg, LocalWorkspace):
            raise WebError(
                404, "feature_unavailable", "the files are on another machine"
            )
        async with _view(cfg) as session:
            await _must_read(session, path)
        target = resolve_path(Path(cfg.root).expanduser().resolve(), path).abs
        if not target.exists():
            raise WebError(404, "file_not_found", "no such file")
        return target

    async def _launch(action: Callable[[Path], None], target: Path) -> Response:
        try:
            await asyncio.to_thread(action, target)
        except (desktop.LaunchError, OSError) as exc:
            raise WebError(
                502, "launch_failed", str(exc) or type(exc).__name__
            ) from exc
        return Response(status_code=204)

    if deps.desktop:

        @router.post("/api/workspace/reveal", status_code=204)
        async def reveal_entry(
            request: Request,
            body: DesktopRequest,
            agent: str | None = Query(None),
            chat: str | None = Query(None, alias="session_id"),
            root: str | None = Query(None, max_length=4096),
        ) -> Response:
            """Select the entry in the system file manager (Linux: open its
            folder)."""
            target = await _desktop_target(request, agent, chat, root, body.path)
            return await _launch(desktop.reveal, target)

        @router.post("/api/workspace/edit", status_code=204)
        async def edit_entry(
            request: Request,
            body: DesktopRequest,
            agent: str | None = Query(None),
            chat: str | None = Query(None, alias="session_id"),
            root: str | None = Query(None, max_length=4096),
        ) -> Response:
            """Open the file in an editor — its type's app when that is one,
            else the plain-text editor (never a program that runs it)."""
            if not desktop.can_edit():
                raise WebError(
                    404, "feature_unavailable", "no editor launcher on this platform"
                )
            target = await _desktop_target(request, agent, chat, root, body.path)
            if not target.is_file():
                raise WebError(400, "invalid_request", "not a file")
            return await _launch(desktop.edit, target)

    # ---- background processes (chat-scoped) --------------------------------
    # Keyed by web session id, not agent: processes belong to the chat's live
    # workspace session (lovia/web/workspaces.py), and the records of those
    # that are over to the chat (lovia/web/processes.py). Reading is passive;
    # kill is the one user-side control — "stop the dev server without asking
    # the model". The model's next status reminder announces the process as
    # killed, and its tail is left for the model to read: stop_process, not
    # kill_process.

    @router.get(
        "/api/sessions/{session_id}/processes", response_model=list[ProcessInfo]
    )
    async def list_processes(session_id: str) -> list[ProcessInfo]:
        """The chat's background processes, oldest first: those of its live
        workspace session and the records of those that are over."""
        return await deps.processes.infos(session_id)

    @router.get(
        "/api/sessions/{session_id}/processes/{process_id}/output",
        response_model=ProcessOutputPage,
    )
    async def process_output(
        session_id: str,
        process_id: str,
        after: int = Query(0, ge=0),
        limit: int = Query(OUTPUT_PAGE_CHARS, ge=1, le=OUTPUT_PAGE_CHARS),
    ) -> ProcessOutputPage:
        """One page of a process's output, from offset ``after``. Follow a
        running one by asking again from ``next`` until ``eof``."""
        try:
            chunk = await deps.processes.page(
                session_id, process_id, after=after, limit=limit
            )
        except WorkspaceError as exc:
            raise WebError.from_exc(404, "process_not_found", exc) from exc
        return ProcessOutputPage(
            text=chunk.text, base=chunk.base, next=chunk.next, eof=chunk.eof
        )

    @router.get("/api/sessions/{session_id}/processes/{process_id}/log")
    async def process_log(session_id: str, process_id: str) -> Response:
        """Everything kept of a process's output, as a text file."""
        try:
            text = await deps.processes.whole_log(session_id, process_id)
        except WorkspaceError as exc:
            raise WebError.from_exc(404, "process_not_found", exc) from exc
        return Response(
            text.encode("utf-8"),
            media_type="text/plain; charset=utf-8",
            # Percent-encoded, since the id is the client's own text.
            headers={
                "content-disposition": "attachment; filename*=utf-8''"
                + quote(f"{process_id}.log", safe=""),
                "x-content-type-options": "nosniff",
            },
        )

    @router.post(
        "/api/sessions/{session_id}/processes/{process_id}/kill",
        response_model=list[ProcessInfo],
    )
    async def kill_process(session_id: str, process_id: str) -> list[ProcessInfo]:
        """Kill one background process; returns the refreshed process list."""
        try:
            await deps.processes.stop(session_id, process_id)
        except WorkspaceError as exc:  # unknown id (or no live session)
            raise WebError.from_exc(404, "process_not_found", exc) from exc
        return await deps.processes.infos(session_id)

    return router
