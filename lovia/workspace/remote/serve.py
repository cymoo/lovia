"""The far side of a remote workspace: real sessions behind a pipe.

Started by the bootstrap (:mod:`.bundle`) from source it was sent, this loop
owns the :class:`~lovia.workspace.local.LocalWorkspaceSession` objects and
answers the near side's requests (:mod:`.wire`). Policy is judged here, next
to the files — it has to be: listing and search consult it per entry.

Lifetime is the pipe's. End of input, or silence longer than
:data:`IDLE_SECONDS` (a connection that died without closing), closes every
session — which kills what they started — and exits.

Part of the stdlib-only engine: this runs where lovia is not installed.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import platform
import re
import sys
import tempfile
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable

from ...exceptions import UserError
from ..errors import WorkspaceClosedError
from ..local import LocalWorkspaceSession, root_facts
from ..paths import complete_dirs, private_temp_base, private_temp_dir
from ..types import CommandResult
from .wire import PROTOCOL, decode, encode, encode_error, frame, read_lines, unframe

__all__ = ["main"]

# Without a byte from the near side for this long, it is gone. It pings well
# inside this; see ``host._PING_SECONDS``.
IDLE_SECONDS = 120.0

# A streamed run's output frames: at most one per interval, each at most the
# newest this many characters — what the near side's progress report keeps
# and sends anyway (``lovia.tools.progress``), so the link carries no more.
_OUTPUT_INTERVAL = 0.25
_OUTPUT_CAP = 16_384

# What a request may call on a session — the WorkspaceSession protocol.
_SESSION_METHODS = frozenset(
    {
        "background_processes",
        "decide_command",
        "decide_path",
        "edit_text",
        "grep",
        "kill_process",
        "list_files",
        "peek_process_output",
        "read_bytes",
        "read_instructions",
        "read_process_output",
        "read_text",
        "run",
        "spawn",
        "stat",
        "stop_process",
        "write_bytes",
        "write_text",
    }
)


def _take_stdio() -> tuple[int, int]:
    """Move the protocol off fds 0 and 1, so nothing a command inherits and
    nothing that prints can reach it: 0 becomes /dev/null, 1 becomes stderr."""
    rpc_in, rpc_out = os.dup(0), os.dup(1)
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    os.dup2(2, 1)
    os.set_inheritable(rpc_in, False)
    os.set_inheritable(rpc_out, False)
    return rpc_in, rpc_out


class _Server:
    def __init__(self, rpc_in: int, rpc_out: int) -> None:
        self._in, self._out = rpc_in, rpc_out
        self._sessions: dict[str, LocalWorkspaceSession] = {}
        self._tasks: dict[int, asyncio.Task[None]] = {}
        # Commands a ``run`` request moved to the background, by request:
        # (session id, process id). The near side cancels a request whose
        # reply its caller did not take — one that may be on its way, or
        # there already — and then nobody there knows the process. It cancels
        # no request whose reply was taken, so an entry is kept for as long
        # as its session.
        self._moved: dict[int, tuple[str, str]] = {}
        self._closing: set[asyncio.Future[None]] = set()  # kept from the GC
        self._outgoing: set[asyncio.Future[None]] = set()  # output frames, likewise
        self._write_lock = asyncio.Lock()

    async def _send(self, message: dict[str, Any]) -> None:
        data = frame(json.dumps(message, ensure_ascii=False).encode("utf-8"))
        # Shielded: a request cancelled while its reply is going out must not
        # release the lock under the writing thread — the next message would
        # be written into the middle of this one.
        await asyncio.shield(self._send_whole(data))

    async def _send_whole(self, data: bytes) -> None:
        async with self._write_lock:
            await asyncio.to_thread(self._write_all, data)

    def _write_all(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            view = view[os.write(self._out, view) :]

    async def serve(self) -> None:
        reader = asyncio.StreamReader()
        await asyncio.get_running_loop().connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(self._in, "rb", 0)
        )
        await self._send(
            {
                "ready": PROTOCOL,
                "python": platform.python_version(),
                "platform": sys.platform,
                "pid": os.getpid(),
                "cwd": os.getcwd(),
                "home": os.path.expanduser("~"),
            }
        )
        try:
            async for line in read_lines(reader, IDLE_SECONDS):
                message = unframe(line)
                if "id" not in message:
                    self._notified(message)
                    continue
                request_id: int = message["id"]
                task = asyncio.create_task(self._answer(message))
                self._tasks[request_id] = task
                task.add_done_callback(partial(self._forget, request_id))
        except asyncio.TimeoutError:
            pass  # the near side is gone without saying so
        finally:
            for task in list(self._tasks.values()):
                task.cancel()
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)
            for session in list(self._sessions.values()):
                await session.close()

    def _forget(self, request_id: int, _task: "asyncio.Task[None]") -> None:
        self._tasks.pop(request_id, None)

    def _notified(self, message: dict[str, Any]) -> None:
        """Handled inline, in arrival order — so a policy change is in force
        for every request that was sent after it."""
        method = message.get("method")
        session = self._sessions.get(message.get("sid") or "")
        try:
            params = decode(message.get("params")) or {}
            if method == "cancel":
                task = self._tasks.get(int(params["id"]))
                if task is not None:
                    task.cancel()
                sid, process_id = self._moved.pop(int(params["id"]), ("", ""))
                if sid in self._sessions:
                    discard = asyncio.ensure_future(
                        self._sessions[sid]._discard_process(process_id)
                    )
                    self._closing.add(discard)
                    discard.add_done_callback(self._closing.discard)
            elif method == "set_policy" and session is not None:
                session.set_policy(params["policy"])
        except Exception as exc:  # noqa: BLE001 — one bad message must not end them all
            print(f"lovia: bad {method} notification: {exc!r}", file=sys.stderr)
            if method == "set_policy" and session is not None:
                # The near side now believes in a policy this session does
                # not have. Better no session than one judging by the old.
                del self._sessions[session.id]
                self._closing.add(asyncio.ensure_future(session.close()))

    async def _answer(self, message: dict[str, Any]) -> None:
        stream: _OutputStream | None = None
        try:
            params = decode(message.get("params"))
            if message["method"] == "run" and params and params.pop("stream", False):
                stream = _OutputStream(partial(self._push, message["id"]))
                params["on_output"] = stream
            try:
                result = await self._call(message["method"], message.get("sid"), params)
            except Exception as exc:  # noqa: BLE001 — every failure goes back over the wire
                reply: dict[str, Any] = {
                    "id": message["id"],
                    "error": encode_error(exc),
                }
            else:
                # Noted before anything is awaited: a cancel can land from the
                # first await on.
                if isinstance(result, CommandResult) and result.process_id:
                    self._moved[message["id"]] = (message["sid"], result.process_id)
                reply = {"id": message["id"], "result": encode(result)}
            finally:
                if stream is not None:
                    stream.close()
            if stream is not None:
                await stream.drained()  # no output after the reply
        except asyncio.CancelledError:
            # The reply to a cancelled request still goes out (_send shields).
            cancelled = {"type": "Cancelled", "message": "cancelled", "hint": None}
            await self._send({"id": message["id"], "error": cancelled})
            raise
        except Exception as exc:  # noqa: BLE001 — every failure goes back over the wire
            reply = {"id": message["id"], "error": encode_error(exc)}
        await self._send(reply)

    def _push(self, request_id: int, text: str) -> "asyncio.Future[None]":
        """Send a streamed run's output, without waiting for it to go."""

        async def send() -> None:
            with contextlib.suppress(Exception):  # display only: a lost frame is fine
                await self._send({"id": request_id, "output": text})

        sending = asyncio.ensure_future(send())
        self._outgoing.add(sending)
        sending.add_done_callback(self._outgoing.discard)
        return sending

    async def _call(self, method: str, sid: str | None, params: Any) -> Any:
        params = params or {}
        if method == "ping":
            return None
        if method == "resolve_root":
            return _resolve_root(params["path"])
        if method == "complete_dirs":
            return await asyncio.to_thread(complete_dirs, params["path"])
        if method == "attachments_list":
            return await asyncio.to_thread(attachments_list, params["id"])
        if method == "attachments_put":
            return await asyncio.to_thread(
                attachments_put,
                params["id"],
                params["name"],
                params["data"],
                params["mtime"],
                temp=params["temp"],
                last=params["last"],
            )
        if method == "open":
            opened = LocalWorkspaceSession(**params)
            self._sessions[opened.id] = opened
            root = Path(opened.root).expanduser().resolve()
            return {
                "sid": opened.id,
                "root": root.as_posix(),
                # The near side keeps facts by root, for every session at it:
                # a read-only view must not take the scratch folder from a
                # writable chat's prompt (the prompt names it only to writers).
                "facts": root_facts(root),
            }
        session = self._sessions.get(sid or "")
        if session is None:
            raise WorkspaceClosedError(f"Workspace session {sid} is closed.")
        if method == "close":
            del self._sessions[session.id]
            self._moved = {k: v for k, v in self._moved.items() if v[0] != session.id}
            await session.close()
            return None
        if method not in _SESSION_METHODS:
            raise ValueError(f"unknown method {method!r}")
        result = getattr(session, method)(**params)
        return await result if asyncio.iscoroutine(result) else result


class _OutputStream:
    """A streamed run's ``on_output``: what the command writes, gathered and
    handed to ``send`` at most once per :data:`_OUTPUT_INTERVAL`, as the
    newest :data:`_OUTPUT_CAP` characters of what came since the last time,
    and never while the frame before is still on its way — a flood of output,
    or a slow link, queues no more than one frame ahead of the run's reply.
    """

    def __init__(self, send: Callable[[str], "asyncio.Future[None]"]) -> None:
        self._send = send
        self._loop = asyncio.get_running_loop()
        self._text = ""
        self._last = float("-inf")
        self._timer: asyncio.TimerHandle | None = None
        self._sending: asyncio.Future[None] | None = None
        self._closed = False

    def __call__(self, text: str) -> None:
        if self._closed:
            return
        self._text = (self._text + text)[-_OUTPUT_CAP:]
        self._schedule()

    def _schedule(self) -> None:
        if self._timer is None and self._sending is None and self._text:
            due = max(self._loop.time(), self._last + _OUTPUT_INTERVAL)
            self._timer = self._loop.call_at(due, self._flush)

    def _flush(self) -> None:
        self._timer = None
        if self._closed or not self._text:
            return
        text, self._text = self._text, ""
        self._last = self._loop.time()
        self._sending = self._send(text)
        self._sending.add_done_callback(self._sent)

    def _sent(self, _sending: "asyncio.Future[None]") -> None:
        self._sending = None
        if not self._closed:
            self._schedule()

    def close(self) -> None:
        """The run is over: what is still gathered is dropped — its result
        carries the output."""
        self._closed = True
        self._text = ""
        if self._timer is not None:
            self._timer.cancel()

    async def drained(self) -> None:
        """Wait for the frame on its way, if any: its task may not have
        reached the write lock yet, and the reply must not pass it. (Waited
        on, not awaited: a cancel of the caller must not cancel the frame.)"""
        if self._sending is not None:
            await asyncio.wait([self._sending])
            self._timer = None


def _resolve_root(path: str) -> str:
    """``path`` as a workspace root here: absolute (or ``~``), resolved, and
    an existing directory."""
    expanded = Path(path).expanduser()
    if not expanded.is_absolute():
        raise UserError(
            f"{path!r} is not an absolute path",
            hint="give the full path, e.g. /srv/project or ~/project",
        )
    resolved = expanded.resolve()
    if not resolved.is_dir():
        raise UserError(f"No such directory: {resolved}")
    return resolved.as_posix()


# A chat's attachment folder: the hex id the near side names it by.
_ATTACHMENTS_ID = re.compile(r"[0-9a-f]{32}")


def _attachments_root() -> Path:
    """Where this host keeps copies of chats' attachments: under its temp
    directory, in a folder this account alone owns (:func:`private_temp_dir`).
    The copies are a cache — the near side holds the originals and puts back
    what is missing — so the system's temp cleaning is all the deleting they
    get."""
    root = private_temp_dir() / "attachments"
    root.mkdir(mode=0o700, exist_ok=True)
    return root


def _attachments_folder(chat: str) -> Path:
    if not _ATTACHMENTS_ID.fullmatch(chat):
        raise ValueError(f"not an attachment folder id: {chat!r}")
    return _attachments_root() / chat


# A put in progress writes here first. No attachment name starts with a dot.
_PUTTING = ".put-"
# A put's temp file untouched this long was left by one that never finished:
# each piece of a put in progress writes to it.
_ABANDONED = 3600.0


def attachments_list(chat: str) -> dict[str, Any]:
    """The folder ``chat``'s attachments are copied to here, as a POSIX path
    (Windows takes ``/`` too), and each copy already in it by name, with its
    size and whole-second mtime — a put stamps the original's, so a copy
    changed here no longer matches. A put's temp file is no copy: skipped,
    and removed once it is old enough to be one a dropped host left.

    A folder this host won't vouch for (:func:`_attachments_root`) is still
    named, with why as ``refused``: whatever copies sit there must stay
    read-only to the chat's runs, and the near side needs the path for that.
    """
    if not _ATTACHMENTS_ID.fullmatch(chat):
        raise ValueError(f"not an attachment folder id: {chat!r}")
    named = private_temp_base() / "attachments" / chat
    try:
        folder = _attachments_root() / chat
    except PermissionError as exc:
        return {"folder": _real(named), "files": {}, "refused": str(exc)}
    files: dict[str, list[int]] = {}
    if folder.is_dir():
        now = time.time()
        for entry in os.scandir(folder):
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                st = entry.stat(follow_symlinks=False)
            except FileNotFoundError:  # a put renamed it into place meanwhile
                continue
            if not entry.name.startswith(_PUTTING):
                files[entry.name] = [st.st_size, int(st.st_mtime)]
            elif now - st.st_mtime > _ABANDONED:
                with contextlib.suppress(OSError):
                    os.unlink(entry.path)
    return {"folder": _real(folder), "files": files, "refused": None}


def _real(folder: Path) -> str:
    """``folder`` as policy sees it: links resolved, since a path is judged
    by where it really leads — a rule naming the link would miss."""
    return folder.resolve().as_posix()


def _plain_name(name: str) -> str:
    if name in ("", ".", "..") or "/" in name or "\\" in name or "\0" in name:
        raise ValueError(f"not a file name: {name!r}")
    return name


def attachments_put(
    chat: str,
    name: str,
    data: bytes,
    mtime: float,
    *,
    temp: str | None = None,
    last: bool = True,
) -> str | None:
    """Write one copy into ``chat``'s folder here, replacing a stale one
    whole (a temp file renamed over it — a reader never sees half), stamped
    with the original's ``mtime``.

    A large copy comes in pieces, so that other requests on the connection
    go through between them: each piece but the ``last`` returns the temp
    file's name, which the next passes as ``temp`` to append to. A put that
    never finishes leaves its temp file to :func:`attachments_list`."""
    _plain_name(name)
    folder = _attachments_folder(chat)
    if temp is None:
        folder.mkdir(mode=0o700, exist_ok=True)
        fd, path = tempfile.mkstemp(dir=folder, prefix=_PUTTING)
    else:
        if not _plain_name(temp).startswith(_PUTTING):
            raise ValueError(f"not a put in progress: {temp!r}")
        path = str(folder / temp)
        # No O_CREAT: a temp file cleaned away meanwhile must fail the put,
        # not restart it from this piece and land a copy missing its head.
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0))
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        if last:
            os.replace(path, folder / name)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise
    if not last:
        return os.path.basename(path)
    # Stamped once in place: a temp file dated back to the original's mtime
    # would look abandoned to a listing that runs meanwhile, which removes it.
    os.utime(folder / name, (mtime, mtime))
    return None


def main() -> None:
    asyncio.run(_Server(*_take_stdio()).serve())
