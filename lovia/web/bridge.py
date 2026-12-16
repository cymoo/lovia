"""A chat app's side of lovia web (beta): messages in, answers out.

A bridge lets a person talk to the assistant from a chat app. Receiving the
app's messages and drawing what goes back are the app's own; everything
between is the same for every app, and is here::

    bridge = Bridge(ctx.api, ctx.data, send)      # in an extension's entry point

    async def send(peer: str, out: object) -> object:
        match out:
            case Text():   ...                    # what the assistant said
            case Ask():    ...                    # an approval or a question
            case Notice(): ...                    # the bridge's own words

    async with bridge:                            # in its lifespan
        bridge.receive(peer, "hello", files)      # as the app's messages come

Each peer talks in one lovia chat at a time: a message starts a run or steers
the live one, ``/new`` opens another chat and ``/stop`` stops the run. Runs
lovia starts by itself in that chat (a schedule, a task's report) are relayed
too. The peer's chats and the open :class:`Ask`\\ s are kept in
``<data>/bridge.json``, so both outlive a restart.

It is a client of the HTTP API and nothing more: any ``httpx.AsyncClient``
signed in to a lovia server will do. (:meth:`Bridge.folders` reads the
page's own ``/api/workspaces``: keep the server's lovia and this one the same.)
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import mimetypes
import os
import secrets
import tempfile
import uuid
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, Literal

import httpx

from ..exceptions import UserError
from ..parts import sniff_image_mime
from ._events import _sse, follow

log = logging.getLogger(__name__)

NoticeCode = Literal[
    "new_chat",
    "stopped",
    "idle",
    "empty",
    "error",
    "file_unread",
    "file_too_large",
    "file_unsupported",
    "file_failed",
]
Outcome = Literal["approved", "denied", "answered", "stopped", "gone"]

_WORDS: dict[str, str] = {
    "new_chat": "Started a new chat.",
    "stopped": "Stopped.",
    "idle": "Nothing is running.",
    "empty": "There was nothing in that message I can read.",
    "error": "Something went wrong",
    "file_unread": "Could not fetch the file",
    "file_too_large": "The file is too large",
    "file_unsupported": "This kind of file is not accepted",
    "file_failed": "Could not save the file",
}


@dataclass(frozen=True)
class File:
    """Something the person sent, for :meth:`Bridge.receive`."""

    name: str
    """With no extension, an image's is added from its bytes."""
    read: Callable[[], Awaitable[bytes]]
    """Its bytes; called once, when the message's turn comes."""
    mime: str = ""
    """Guessed from ``name`` when empty."""
    voice: float | None = None
    """A voice note, and how many seconds long: its words join the message
    when the server transcribes; otherwise it is attached like any file."""


@dataclass(frozen=True)
class Text:
    """What the assistant said: one turn of it."""

    text: str
    """Empty only on a ``final`` one with a ``ref``: the turn was taken back."""
    markdown: bool = True
    """``False``: a tool's own output, to show as it is."""
    final: bool = True
    """``False`` while the turn is still being written (``partials=True``)."""
    ref: Any = None
    """What ``send`` returned for this turn's previous :class:`Text`."""


@dataclass(frozen=True)
class Ask:
    """An approval request or an ``ask_human`` question. Sent when it opens
    (``outcome`` is ``None``) and again when it closes."""

    id: str
    """Eight hex characters: short enough for a button's payload."""
    kind: Literal["approval", "question"]
    title: str
    """The tool's name, or the question; empty for a question that has no
    words of its own (:attr:`text` then says one in English)."""
    detail: str = ""
    """An approval's arguments, summarized."""
    reason: str = ""
    """Why an approval asks, when the server says."""
    options: tuple[str, ...] = ()
    """A question's choices."""
    typed: bool = False
    """The bridge's ``typed``: a typed number answers it (see :attr:`hint`)."""
    outcome: Outcome | None = None
    answer: str | None = None
    """What the person answered, on a question closed from this bridge."""
    ref: Any = None
    """What ``send`` returned when it opened."""

    @property
    def hint(self) -> str:
        """How to reply, in English; exactly what :meth:`Bridge.receive`
        reads. With ``typed``: ``1`` approves and ``2`` denies, and a number
        picks a question's option (counted from 1, in order)."""
        if self.kind == "approval":
            return "Reply 1 to approve, 2 to deny." if self.typed else ""
        if not self.options:
            return "Reply with your answer."
        if self.typed:
            return "Reply with a number, or with your own answer."
        return "Pick one, or reply with your own answer."

    @property
    def text(self) -> str:
        """The open request as plain text: enough for an app with no cards."""
        approval = self.kind == "approval"
        question = self.title or "The assistant has a question."
        lines = [f"Needs your approval: {self.title}" if approval else question]
        lines += [line for line in (self.detail, self.reason) if line]
        if self.typed:
            lines += [f"{n}. {option}" for n, option in enumerate(self.options, 1)]
        if self.hint:
            lines.append(self.hint)
        return "\n".join(lines)


@dataclass(frozen=True)
class Notice:
    """The bridge's own words to the person."""

    code: NoticeCode
    text: str
    """An English sentence, ``detail`` included."""
    detail: str = ""
    """What it is about: a file's name, an error's message."""


@dataclass(frozen=True)
class Typing:
    """The assistant is working (repeated every few seconds) or no longer is.
    Sent outside the peer's order: it may arrive during another ``send``."""

    on: bool


@dataclass(frozen=True)
class Folder:
    """A directory the peers' chats may work in, as the page lists it."""

    root: str
    """What :meth:`Bridge.set_folder` takes: a path, or a remote location's key."""
    name: str
    kind: Literal["default", "general", "added"] = "added"
    """``default``: the server's own, where chats work when no folder is set;
    ``general``: the page's catch-all for chats of no project; ``added``: a
    project someone added on the page."""


Send = Callable[[str, Any], Awaitable[Any]]
"""``send(peer, out)``: ``out`` is a :class:`Text`, an :class:`Ask`, a
:class:`Notice`, a :class:`Typing`, or whatever was given to
:meth:`Bridge.post`. More kinds may come: ignore what you do not draw."""


# What waits in a peer's outbox, in the order it is to be sent.


@dataclass
class _Turn:
    text: str = ""
    markdown: bool = True
    sealed: bool = False
    ref: Any = None
    shown: str | None = None  # the text of the last partial sent


@dataclass
class _Card:
    id: str
    record: dict[str, Any]  # the ask as kept on disk; its "ref" is set once sent
    outcome: Outcome | None = None
    answer: str | None = None


@dataclass
class _Post:
    out: Any
    done: asyncio.Future[Any] | None = None


@dataclass
class _Run:
    """One followed stream of a chat's run."""

    session_id: str
    done: bool = False
    suspended: bool = False
    error: dict[str, Any] | None = None
    turn: _Turn | None = None  # the turn being streamed (partials)
    #: After a reconnect the turn in flight is replayed from its start: it is
    #: rebuilt here until it has caught up with what was already shown.
    replay: str | None = None
    #: The turn the stream is in, and the last one whose message was told.
    now: int | None = None
    last: int | None = None
    #: The tail a snapshot gave, shorter than what was told: either the turn
    #: in flight holds the rest (its replay is then left out, ``skip``), or a
    #: user message came unseen. The replay's first ``turn_started`` says which.
    undecided: list[str] | None = None
    skip: bool = False


@dataclass
class _Peer:
    id: str
    inbox: asyncio.Queue[tuple[str, Sequence[File]]] = field(
        default_factory=asyncio.Queue
    )
    outbox: deque[_Turn | _Card | _Post] = field(default_factory=deque)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    tasks: list[asyncio.Task[None]] = field(default_factory=list)
    follower: asyncio.Task[None] | None = None
    following: str = ""  # the follower's chat
    #: The run last followed, and the assistant's turns since the chat's last
    #: user message that are accounted for (as :func:`_said`): a snapshot's
    #: tail is compared with them by position, so only what comes after is new.
    run_id: str = ""
    told: list[str] = field(default_factory=list)


def _said(text: str) -> str:
    """A told turn as kept: short, so a long run's list stays small on disk."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _summary(arguments: str, limit: int = 300) -> str:
    """A tool call's arguments, short enough to read in a chat."""
    try:
        args = json.loads(arguments)
    except ValueError:
        args = arguments
    if isinstance(args, dict):
        said = "\n".join(
            f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
            for k, v in args.items()
        )
    else:
        said = str(args)
    return said if len(said) <= limit else said[: limit - 1] + "…"


def _api_error(response: httpx.Response) -> tuple[str, str]:
    """An API error's ``(code, message)``, whatever shape it came in."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, dict):
        return str(detail.get("code") or ""), str(detail.get("message") or "")
    return "", f"HTTP {response.status_code}"


def _read(path: Path) -> dict[str, Any]:
    try:
        found = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _write(path: Path, doc: dict[str, Any]) -> None:
    """Replace ``path`` whole, owner-only: a crash leaves the old or the new."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)  # 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class Bridge:
    """One chat app's peers on one side, lovia's HTTP API on the other.

    ``api`` is a client of the server (an extension's ``ctx.api``) and
    ``data`` a directory of the bridge's own (``ctx.data``). ``send`` is
    called with everything that goes to a peer, one call at a time per peer
    and in order, from the bridge's own task: a slow app never holds a run's
    stream up. What it returns for an opening :class:`Ask` or a partial
    :class:`Text` comes back as the ``ref`` of the next one about the same
    thing (an ask's must be JSON: it is kept on disk). An error it raises is
    logged and the chat goes on.

    * ``partials`` — also send a turn while it is being written, as a
      growing :class:`Text` with ``final=False``, for an app that edits its
      messages. While a ``send`` is in flight, newer text replaces what
      waits: pace the app's rate limit by sleeping in ``send``.
    * ``interim`` — send the turns that go on to call tools; ``False`` sends
      only answers.
    * ``typed`` — the app has no buttons: a typed ``1``/``2`` approves or
      denies the oldest open approval, and a number picks an option of the
      oldest open question (:attr:`Ask.hint` says so in words).

    The bridge serves every peer it is given: decide who may talk before
    :meth:`receive`.
    """

    # Seconds; tests shorten them.
    typing_interval = 4.0
    retry_delay = 2.0

    def __init__(
        self,
        api: httpx.AsyncClient,
        data: Path,
        send: Send,
        *,
        partials: bool = False,
        interim: bool = True,
        typed: bool = False,
    ) -> None:
        if partials and not interim:
            raise UserError(
                "partials=True needs interim=True",
                hint="a turn is streamed before it is known to call a tool",
            )
        self._api = api
        self._send = send
        self._partials, self._interim, self._typed = partials, interim, typed
        self._path = Path(data) / "bridge.json"
        doc = _read(self._path)
        #: peer → the lovia chat it talks in.
        self._chats: dict[str, str] = dict(doc.get("chats") or {})
        #: peer → the ``workspace_mode`` its chat is made with: that of the
        #: chat before it, kept across ``/new``. (A folder carried by an
        #: older version is dropped: :attr:`folder` decides that now.)
        self._carried: dict[str, dict[str, str]] = {
            peer: {"workspace_mode": kept["workspace_mode"]}
            for peer, kept in (doc.get("carried") or {}).items()
            if kept.get("workspace_mode")
        }
        self._folder: str | None = doc.get("folder") or None
        self._asks: dict[str, dict[str, Any]] = dict(doc.get("asks") or {})
        #: peer → its ``run_id`` and ``told``: a run a restart cut off, then
        #: resumed, repeats none of what the app had.
        self._told: dict[str, dict[str, Any]] = dict(doc.get("told") or {})
        self._peers: dict[str, _Peer] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        #: Calls answered from here: a resumed run's replay asks none again.
        self._answered: deque[tuple[str, str]] = deque(maxlen=256)
        self.watching = False
        """Whether the server's lifecycle events are being read: not yet in
        the first moments after a start."""

    # ------------------------------------------------------------ lifecycle -

    async def __aenter__(self) -> Bridge:
        self._spawn(self._watch())
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for peer in self._peers.values():
            self._abandon(peer)
        self._peers.clear()
        self.watching = False

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _save(self) -> None:
        _write(
            self._path,
            {
                "chats": self._chats,
                "carried": self._carried,
                "asks": self._asks,
                "folder": self._folder,
                "told": self._told,
            },
        )

    def _account(self, peer: _Peer, told: list[str], run_id: str | None = None) -> None:
        if run_id is not None:
            peer.run_id = run_id
        peer.told = told
        self._told[peer.id] = {"run": peer.run_id, "told": told}
        self._save()

    async def _watch(self) -> None:
        """Follow the runs lovia starts in a peer's chat by itself, so their
        answers reach the app too. A run a person started from the page is
        the page's — unless it resumes a request this bridge still shows."""
        async for event, data in follow(self._api, self.retry_delay):
            if event == "open":
                self.watching = True
                # The events have no replay: what started while nobody
                # listened is in the list of runs.
                with suppress(httpx.HTTPError):
                    await self._reconcile()
            elif event == "close":
                self.watching = False
            elif event == "run_started":
                session_id = str(data.get("session_id") or "")
                if data.get("source") != "user" or self._waits(session_id):
                    self._heard(session_id, str(data.get("run_id") or ""))

    async def _reconcile(self) -> None:
        res = await self._api.get("/api/runs")
        if res.status_code >= 400:
            return
        runs = [run for run in res.json() if isinstance(run, dict)]
        going = {str(run.get("session_id")) for run in runs}
        for ask_id, record in list(self._asks.items()):
            if record["session_id"] not in going:
                self._close(ask_id, "gone")  # answered or stopped elsewhere
        for run in runs:
            if run.get("status") != "waiting" and run.get("source") != "user":
                self._heard(str(run.get("session_id")), str(run.get("run_id") or ""))

    def _heard(self, session_id: str, run_id: str) -> None:
        peer_id = self.peer_of(session_id)
        if peer_id is not None:
            self._reconnect(self._peer(peer_id), session_id, run_id)

    # ---------------------------------------------------------------- peers -

    def peer_of(self, session_id: str | None) -> str | None:
        """The peer whose current chat ``session_id`` is, if any."""
        if session_id is None:
            return None
        for peer_id, chat in self._chats.items():
            if chat == session_id:
                return peer_id
        return None

    def chat_of(self, peer: str) -> str | None:
        """The lovia chat ``peer`` talks in; ``None`` before its first message."""
        return self._chats.get(peer)

    # -------------------------------------------------------------- folder -

    @property
    def folder(self) -> str | None:
        """Where the peers' new chats work (a :attr:`Folder.root`); ``None``:
        the server's default. A chat keeps the folder it started in."""
        return self._folder

    async def folders(self) -> list[Folder]:
        """The folders :meth:`set_folder` takes: those the page offers a new
        chat. Empty on a server whose chats don't pick one."""
        res = await self._api.get("/api/workspaces")
        if res.status_code >= 400:
            return []
        return [
            Folder(str(item["root"]), str(item["name"]), item.get("kind") or "added")
            for item in res.json().get("workspaces") or []
        ]

    async def set_folder(self, root: str | None) -> None:
        """Make the peers' next chats (their first, or after ``/new``) work in
        ``root``, one of :meth:`folders`; ``None`` for the server's default."""
        if root is not None:
            found = next((f for f in await self.folders() if f.root == root), None)
            if found is None:
                raise UserError(
                    f"{root!r} is not a folder a chat may work in",
                    hint="pick one of Bridge.folders(); add others on the page",
                )
            if found.kind == "default":
                root = None
        self._folder = root
        self._save()

    def _peer(self, peer_id: str) -> _Peer:
        peer = self._peers.get(peer_id)
        if peer is None:
            peer = self._peers[peer_id] = _Peer(peer_id)
            kept = self._told.get(peer_id) or {}
            peer.run_id = str(kept.get("run") or "")
            peer.told = [str(said) for said in kept.get("told") or []]
            peer.tasks = [self._spawn(self._work(peer)), self._spawn(self._drain(peer))]
        return peer

    def _abandon(self, peer: _Peer) -> None:
        for task in (*peer.tasks, peer.follower):
            if task is not None:
                task.cancel()
        for item in peer.outbox:
            if isinstance(item, _Post) and item.done and not item.done.done():
                item.done.cancel()
        peer.outbox.clear()

    async def forget(self, peer: str | None = None) -> None:
        """Drop ``peer`` — its chat, its open asks, what was on its way — or,
        with none named, every peer: a logout. The chats stay in lovia."""
        ids = {peer} if peer is not None else {*self._peers, *self._chats}
        for peer_id in ids:
            found = self._peers.pop(peer_id, None)
            if found is not None:
                self._abandon(found)
                tasks = [*found.tasks, found.follower]
                await asyncio.gather(
                    *(t for t in tasks if t is not None), return_exceptions=True
                )
            self._chats.pop(peer_id, None)
            self._carried.pop(peer_id, None)
            self._told.pop(peer_id, None)
        self._asks = {k: v for k, v in self._asks.items() if v["peer"] not in ids}
        self._save()

    # -------------------------------------------------------------- inbound -

    def receive(self, peer: str, text: str = "", files: Sequence[File] = ()) -> None:
        """Take in one message from ``peer``; returns at once. A peer's
        messages are handled one at a time, in order.

        ``/new`` or ``/stop`` as the whole text is the command (strip the
        app's own ``@bot`` suffix first). Text with no file answers the
        chat's open question, if it has one; with ``typed``, it may answer
        an approval too. Anything else goes to the chat: it steers the live
        run, else starts one.
        """
        self._peer(peer).inbox.put_nowait((text, tuple(files)))

    async def _work(self, peer: _Peer) -> None:
        while True:
            text, files = await peer.inbox.get()
            try:
                await self._handle(peer, text.strip(), files)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("could not handle a message")
                self._notice(peer, "error", type(exc).__name__)

    async def _handle(self, peer: _Peer, text: str, files: Sequence[File]) -> None:
        if not files:
            command = text.lower()
            if command == "/new":
                return await self._new_chat(peer)
            if command == "/stop":
                return await self._stop_run(peer)
            if not text:
                return self._notice(peer, "empty")
            if await self._reply(peer, text):
                return
        session_id = self._session(peer)
        attachments: list[dict[str, Any]] = []
        for file in files:
            try:
                data = await file.read()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("could not fetch a file: %s", type(exc).__name__)
                self._notice(peer, "file_unread", file.name)
                continue
            if file.voice is not None and (heard := await self._hear(file, data)):
                text = f"{text}\n{heard}".strip()
            elif (
                found := await self._attach(peer, session_id, file, data)
            ) is not None:
                attachments.append(found)
        if text or attachments:
            await self._deliver(peer, session_id, text, attachments)

    async def _reply(self, peer: _Peer, text: str) -> bool:
        """Whether ``text`` answered an open ask of the peer's chat. One that
        no longer waits is closed, and the text is a message after all."""
        asks = [
            (ask_id, record)
            for ask_id, record in self._asks.items()
            if record["session_id"] == self._chats.get(peer.id)
        ]
        if not self._typed:
            asks = [found for found in asks if found[1]["kind"] == "question"]
        if not asks:
            return False
        ask_id, record = asks[0]
        number = int(text) if text.isascii() and text.isdigit() else 0
        if record["kind"] == "approval":
            return number in (1, 2) and await self.decide(ask_id, number == 1)
        options = record["options"]
        if self._typed and 0 < number <= len(options):
            text = options[number - 1]
        return await self.answer(ask_id, text)

    def _session(self, peer: _Peer) -> str:
        if peer.id not in self._chats:
            self._chats[peer.id] = uuid.uuid4().hex
            self._save()
        return self._chats[peer.id]

    async def _hear(self, file: File, data: bytes) -> str | None:
        """A voice note as text, when the server transcribes it; else ``None``."""
        res = await self._api.get("/api/info")
        info = res.json() if res.status_code < 400 else {}
        if not (info.get("features") or {}).get("transcription"):
            return None
        longest = info.get("take_seconds")
        if isinstance(longest, (int, float)) and (file.voice or 0) > longest:
            return None
        mime = file.mime or mimetypes.guess_type(file.name)[0] or "audio/ogg"
        res = await self._api.post(
            "/api/transcribe", content=data, headers={"Content-Type": mime}
        )
        if res.status_code >= 400:
            log.warning("transcription failed: %s", _api_error(res)[1])
            return None
        return str(res.json().get("text") or "").strip() or None

    async def _attach(
        self, peer: _Peer, session_id: str, file: File, data: bytes
    ) -> dict[str, Any] | None:
        name = file.name
        if not Path(name).suffix and (sniffed := sniff_image_mime(data)):
            # An app that can't tell an image's format before reading it.
            name += "." + sniffed.split("/")[1].replace("jpeg", "jpg")
        mime = file.mime or mimetypes.guess_type(name)[0] or "application/octet-stream"
        res = await self._api.post(
            f"/api/sessions/{session_id}/attachments",
            files={"file": (name, data, mime)},
        )
        if res.status_code >= 400:
            code: NoticeCode = "file_failed"
            if _api_error(res)[0] == "file_too_large":
                code = "file_too_large"
            elif _api_error(res)[0] == "unsupported_file_type":
                code = "file_unsupported"
            self._notice(peer, code, file.name)
            return None
        saved = res.json()
        return {"name": saved["name"], "mime": saved["mime"], "kind": saved["kind"]}

    # ---------------------------------------------------------------- chats -

    async def _deliver(
        self,
        peer: _Peer,
        session_id: str,
        text: str,
        attachments: list[dict[str, Any]],
    ) -> None:
        """Give the chat a message: steer its live run, else start one."""
        body: dict[str, Any] = {"session_id": session_id, "message": text}
        if attachments:
            body["attachments"] = attachments
        follower = peer.follower
        if (
            follower is not None
            and not follower.done()
            and peer.following == session_id
        ):
            res = await self._api.post("/api/chat/inject", json=body)
            if res.status_code >= 400:
                return self._notice(peer, "error", _api_error(res)[1])
            if res.json().get("accepted"):
                return
            # The run ended as the message came: let its answer out first.
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(follower), 10)
        # Read by lovia only when this message makes the chat; ignored after.
        body.update(self._carried.get(peer.id, {}))
        if self._folder is not None:
            body["workspace_root"] = self._folder
        # What was told stays until the stream names its run: the message may
        # continue a run cut off (a limit, a restart), whose snapshot has it.
        self._follow(peer, session_id, "/api/chat/stream", {"json": body})

    def _follow(
        self,
        peer: _Peer,
        session_id: str,
        path: str,
        request: dict[str, Any],
        run_id: str = "",
    ) -> None:
        peer.following = session_id
        peer.follower = self._spawn(
            self._stream(peer, session_id, path, request, run_id)
        )

    def _reconnect(self, peer: _Peer, session_id: str, run_id: str = "") -> None:
        # A run with no client attached: one an answer resumed, or one lovia
        # started. Whoever hears of it first follows it; nobody twice.
        if peer.follower is not None and not peer.follower.done():
            return
        self._follow(
            peer,
            session_id,
            "/api/chat/reconnect",
            {"params": {"session_id": session_id}},
            run_id,
        )

    async def _stream(
        self,
        peer: _Peer,
        session_id: str,
        path: str,
        request: dict[str, Any],
        run_id: str,
    ) -> None:
        """Follow one run of the chat to its end, relaying what it says."""
        run = _Run(session_id)
        self._run_is(peer, run_id)
        typing = self._spawn(self._typing(peer, session_id))
        try:
            drops = waits = 0
            while True:
                code = message = ""
                async with self._api.stream("POST", path, **request) as res:
                    if res.status_code < 400:
                        async for event, data in _sse(res):
                            self._on_event(peer, run, event, data)
                    else:
                        await res.aread()
                        code, message = _api_error(res)
                if not code:
                    if run.done or run.suspended or run.error is not None or drops >= 5:
                        break
                    # The server drops a reader that fell behind; the run goes
                    # on. Reconnecting replays what the turn has said so far.
                    drops += 1
                    path = "/api/chat/reconnect"
                    request = {"params": {"session_id": session_id}}
                elif code == "run_stopping" and waits < 20:
                    waits += 1  # a stop still winding down: soon
                    await asyncio.sleep(0.5)
                elif path == "/api/chat/reconnect":
                    # The run ended before this got back to it: its answer is
                    # in the chat.
                    run.done = True
                    found = await self._api.get(f"/api/sessions/{session_id}")
                    if found.status_code < 400:
                        self._catch_up(peer, run, found.json().get("entries") or [])
                    break
                else:
                    run.done = True
                    self._notice(peer, "error", message)
                    break
        except httpx.HTTPError as exc:
            log.warning("lost the chat's stream: %s", type(exc).__name__)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("could not follow the run")
        finally:
            typing.cancel()
            self._seal(peer, run)
            await self._out(peer, Typing(False))
        if run.suspended:
            return  # its asks still wait for an answer
        error = run.error
        if run.done or error is not None:
            for ask_id, record in list(self._asks.items()):
                if record["session_id"] == session_id:
                    self._close(ask_id, "gone")
        if not run.done and error is not None and error.get("code") != "cancelled":
            self._notice(
                peer, "error", str(error.get("message") or error.get("code") or "")
            )

    def _run_is(self, peer: _Peer, run_id: str) -> None:
        if run_id and run_id != peer.run_id:
            self._account(peer, [], run_id)  # another run: none of it told

    def _on_event(
        self, peer: _Peer, run: _Run, event: str, data: dict[str, Any]
    ) -> None:
        """One event of the run. Never waits on the app: the outbox does."""
        if event != "error":
            run.error = None  # the last one was a tool's: the run went on
        if event == "session":
            self._run_is(peer, str(data.get("run_id") or ""))
        elif event == "turn_started":
            run.now = data.get("turn")
            run.skip = run.undecided is not None and run.now == run.last
            if run.undecided is not None and not run.skip:
                self._account(peer, run.undecided)
            run.undecided = None
        elif event == "text_delta":
            if not self._partials or run.skip:
                return
            if run.turn is None:
                run.turn = _Turn()
                peer.outbox.append(run.turn)
            delta = str(data.get("delta") or "")
            if run.replay is None:
                run.turn.text += delta
            else:
                run.replay += delta
                if len(run.replay) < len(run.turn.text):
                    return
                run.turn.text, run.replay = run.replay, None
            peer.wake.set()
        elif event == "output_discarded":
            if run.turn is not None:
                run.turn.text, run.replay = "", None
        elif event == "message_completed":
            message = data.get("message") or {}
            content = message.get("content")
            if run.skip:
                run.skip = False  # told before the reconnect that replays it
            elif isinstance(content, str) and content.strip():
                run.last = run.now
                self._account(peer, [*peer.told, _said(content)])
                self._tell(peer, run, content, tools=bool(message.get("tool_calls")))
            else:
                self._seal(peer, run)
        elif event == "user_injected":
            if not run.skip:
                self._account(peer, [])
        elif event == "snapshot":
            self._catch_up(peer, run, data.get("entries") or [], live=True)
            if run.turn is not None:
                run.replay = ""
        elif event == "approval_required":
            if not data.get("granted"):
                self._open(
                    peer,
                    run.session_id,
                    "approval",
                    str(data.get("id") or ""),
                    title=str(data.get("name") or ""),
                    detail=_summary(str(data.get("arguments") or "")),
                    reason=str(data.get("reason") or "").strip(),
                )
        elif event == "approval_resolved":
            outcome: Outcome = "approved"
            if not data.get("approved"):
                outcome = "stopped" if data.get("cause") == "cancel" else "denied"
            self._close_call(run.session_id, str(data.get("id") or ""), outcome)
        elif event == "tool_call" and data.get("name") == "ask_human":
            try:
                args = json.loads(str(data.get("arguments") or "{}"))
            except ValueError:
                args = {}
            if not isinstance(args, dict):
                args = {}
            self._open(
                peer,
                run.session_id,
                "question",
                str(data.get("id") or ""),
                title=str(args.get("question") or ""),
                options=[
                    str(o.get("label") if isinstance(o, dict) else o)
                    for o in args.get("options") or []
                ],
            )
        elif event == "tool_result":
            self._close_call(
                run.session_id, str(data.get("id") or ""), "answered", "question"
            )
        elif event == "suspended":
            run.suspended = True
        elif event == "error":
            run.error = data
        elif event == "done":
            run.done = True
            output = data.get("output")
            direct = bool(data.get("direct"))
            if isinstance(output, str):
                # The answer is the last turn, told as it completed; a tool's
                # direct output is no turn at all.
                if output.strip() and (direct or peer.told[-1:] != [_said(output)]):
                    self._tell(peer, run, output, markdown=not direct)
            elif output is not None and (direct or not peer.told):
                shown = json.dumps(output, ensure_ascii=False, indent=2)
                if not direct:
                    shown = f"```json\n{shown}\n```"
                self._tell(peer, run, shown, markdown=not direct)

    def _catch_up(
        self,
        peer: _Peer,
        run: _Run,
        entries: list[dict[str, Any]],
        live: bool = False,
    ) -> None:
        """Tell what ``entries`` say that the app has not had: the assistant's
        turns after the last user message, past those already accounted for.
        ``live``: a snapshot's, which the turn in flight is not part of yet."""
        last = max(
            (i for i, entry in enumerate(entries) if entry.get("role") == "user"),
            default=-1,
        )
        said = [
            entry
            for entry in entries[last + 1 :]
            if entry.get("role") == "assistant"
            and isinstance(entry.get("content"), str)
            and entry["content"].strip()
        ]
        texts = [_said(entry["content"]) for entry in said]
        # By position, not by text: the same words twice are two answers. The
        # texts only check that the tail is still the one counted from; a
        # user message missed meanwhile starts another.
        if live and len(texts) < len(peer.told) and peer.told[: len(texts)] == texts:
            run.undecided = texts
            return
        known = len(peer.told) if texts[: len(peer.told)] == peer.told else 0
        for entry in said[known:]:
            self._tell(peer, run, entry["content"], tools=bool(entry.get("tool_calls")))
        self._account(peer, texts)

    # ------------------------------------------------------------- outbound -

    def _put(self, peer: _Peer, item: _Turn | _Card | _Post) -> None:
        peer.outbox.append(item)
        peer.wake.set()

    def _notice(self, peer: _Peer, code: NoticeCode, detail: str = "") -> None:
        text = f"{_WORDS[code]}: {detail}" if detail else _WORDS[code]
        if not detail and not text.endswith("."):
            text += "."
        self._put(peer, _Post(Notice(code, text, detail)))

    def _tell(
        self,
        peer: _Peer,
        run: _Run,
        text: str,
        *,
        tools: bool = False,
        markdown: bool = True,
    ) -> None:
        """A whole turn: into the one streaming it, else on its own."""
        if tools and not self._interim:
            return
        turn, run.turn, run.replay = run.turn, None, None
        if turn is None:
            self._put(peer, _Turn(text, markdown, sealed=True))
        else:
            turn.text, turn.markdown, turn.sealed = text, markdown, True
            peer.wake.set()

    def _seal(self, peer: _Peer, run: _Run) -> None:
        if run.turn is not None:
            run.turn.sealed = True
            peer.wake.set()
        run.turn, run.replay = None, None

    async def _out(self, peer: _Peer, out: Any, keep: Any = None) -> Any:
        """``send``, whose failure never stops the chat: ``keep`` then."""
        try:
            return await self._send(peer.id, out)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Its type only: an HTTP client's message may hold a token.
            log.warning("could not send to the chat app: %s", type(exc).__name__)
            log.debug("the send that failed", exc_info=True)
            return keep

    async def _drain(self, peer: _Peer) -> None:
        """Send what waits for the peer, in order, one at a time."""
        while True:
            await peer.wake.wait()
            peer.wake.clear()
            while peer.outbox:
                item = peer.outbox[0]
                if isinstance(item, _Turn):
                    if not item.sealed:
                        if not item.text or item.text == item.shown:
                            break  # nothing new yet: until the next wake
                        item.shown = item.text
                        partial = Text(item.text, item.markdown, False, item.ref)
                        item.ref = await self._out(peer, partial, item.ref)
                        continue
                    if item.text or item.ref is not None:
                        final = Text(item.text, item.markdown, True, item.ref)
                        await self._out(peer, final)
                elif isinstance(item, _Card):
                    ask = self._ask(item.id, item.record, item.outcome, item.answer)
                    ref = await self._out(peer, ask)
                    if item.outcome is None and ref is not None:
                        item.record["ref"] = ref
                        if item.id in self._asks:
                            self._save()
                else:
                    await self._posted(peer, item)
                peer.outbox.popleft()

    async def _posted(self, peer: _Peer, item: _Post) -> None:
        if item.done is None:
            await self._out(peer, item.out)
            return
        try:
            result = await self._send(peer.id, item.out)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not item.done.done():
                item.done.set_exception(exc)
        else:
            if not item.done.done():
                item.done.set_result(result)

    async def post(self, peer: str, out: Any) -> Any:
        """Send something of the app's own through ``send``, after what the
        peer was told before it: a file the assistant sends, a welcome.
        Returns what ``send`` returned, and raises what it raised."""
        done: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._put(self._peer(peer), _Post(out, done))
        return await done

    async def _typing(self, peer: _Peer, session_id: str) -> None:
        shown = False
        while True:
            if not self._waits(session_id):
                await self._out(peer, Typing(True))
                shown = True
            elif shown:  # on the person now
                await self._out(peer, Typing(False))
                shown = False
            await asyncio.sleep(self.typing_interval)

    # ----------------------------------------------------------------- asks -

    def _ask(
        self,
        ask_id: str,
        record: dict[str, Any],
        outcome: Outcome | None = None,
        answer: str | None = None,
    ) -> Ask:
        return Ask(
            id=ask_id,
            kind=record["kind"],
            title=record["title"],
            detail=record["detail"],
            reason=record["reason"],
            options=tuple(record["options"]),
            typed=self._typed,
            outcome=outcome,
            answer=answer,
            ref=record.get("ref"),
        )

    def asks(self, peer: str) -> list[Ask]:
        """The open asks of ``peer``, oldest first: a chat left by ``/new``
        may still wait on one."""
        return [
            self._ask(ask_id, record)
            for ask_id, record in self._asks.items()
            if record["peer"] == peer
        ]

    def _waits(self, session_id: str) -> bool:
        return any(r["session_id"] == session_id for r in self._asks.values())

    def _open(
        self,
        peer: _Peer,
        session_id: str,
        kind: str,
        call_id: str,
        *,
        title: str,
        detail: str = "",
        reason: str = "",
        options: Sequence[str] = (),
    ) -> None:
        """Ask the person, unless this call's ask is open or was answered
        here already: a reconnect replays the request."""
        if (session_id, call_id) in self._answered or any(
            (r["session_id"], r["call_id"]) == (session_id, call_id)
            for r in self._asks.values()
        ):
            return
        ask_id = secrets.token_hex(4)
        record = self._asks[ask_id] = {
            "peer": peer.id,
            "session_id": session_id,
            "call_id": call_id,
            "kind": kind,
            "title": title,
            "detail": detail,
            "reason": reason,
            "options": list(options),
            "ref": None,
        }
        self._save()
        self._put(peer, _Card(ask_id, record))

    def _close(self, ask_id: str, outcome: Outcome, answer: str | None = None) -> None:
        record = self._asks.pop(ask_id, None)
        if record is None:
            return
        self._save()
        self._put(self._peer(record["peer"]), _Card(ask_id, record, outcome, answer))

    def _close_call(
        self, session_id: str, call_id: str, outcome: Outcome, kind: str | None = None
    ) -> None:
        for ask_id, record in list(self._asks.items()):
            if (record["session_id"], record["call_id"]) == (session_id, call_id):
                if kind is None or record["kind"] == kind:
                    self._close(ask_id, outcome)

    async def decide(self, ask_id: str, approve: bool) -> bool:
        """Approve or deny an open approval — a button's tap. ``False`` when
        it no longer waits: decided elsewhere, or its run is over."""
        record = self._asks.get(ask_id)
        if record is None or record["kind"] != "approval":
            return False
        res = await self._api.post(
            "/api/chat/approve",
            json={
                "session_id": record["session_id"],
                "call_id": record["call_id"],
                "decision": "approve" if approve else "deny",
            },
        )
        return self._answered_with(
            ask_id, record, res, "approved" if approve else "denied"
        )

    async def answer(self, ask_id: str, text: str) -> bool:
        """Answer an open question — an option's button, or the app's own
        reading of a reply. ``False`` when it no longer waits."""
        record = self._asks.get(ask_id)
        if record is None or record["kind"] != "question":
            return False
        res = await self._api.post(
            "/api/chat/answer",
            json={"session_id": record["session_id"], "answer": text},
        )
        return self._answered_with(ask_id, record, res, "answered", text)

    def _answered_with(
        self,
        ask_id: str,
        record: dict[str, Any],
        res: httpx.Response,
        outcome: Outcome,
        answer: str | None = None,
    ) -> bool:
        if res.status_code >= 400:
            self._close(ask_id, "gone")
            return False
        self._answered.append((record["session_id"], record["call_id"]))
        self._close(ask_id, outcome, answer)
        if res.json().get("resumed"):
            # The answer restarted a suspended run, with nobody attached.
            self._reconnect(self._peer(record["peer"]), record["session_id"])
        return True

    # ------------------------------------------------------------- commands -

    async def _forget_follower(self, peer: _Peer) -> bool:
        """Stop hearing the chat's run (it goes on in lovia); whether one was live."""
        follower, peer.follower = peer.follower, None
        if follower is None or follower.done():
            return False
        follower.cancel()
        await asyncio.gather(follower, return_exceptions=True)
        return True

    async def _new_chat(self, peer: _Peer) -> None:
        await self._forget_follower(peer)
        old = self._chats.get(peer.id)
        # The new chat works as freely as the old one: a mode set on the page
        # once holds for every chat of the peer's after it. (Where is the
        # bridge's folder.)
        mode = ""
        if old is not None:
            with suppress(httpx.HTTPError, ValueError):
                res = await self._api.get(f"/api/sessions/{old}")
                if res.status_code < 400:
                    mode = str(res.json().get("workspace_mode") or "")
        self._chats[peer.id] = uuid.uuid4().hex
        if mode:
            self._carried[peer.id] = {"workspace_mode": mode}
        else:
            self._carried.pop(peer.id, None)
        self._account(peer, [], "")
        self._notice(peer, "new_chat")

    async def _stop_run(self, peer: _Peer) -> None:
        session_id = self._chats.get(peer.id)
        live = await self._forget_follower(peer)
        if session_id is not None:
            # A run suspended on an ask is stopped too.
            await self._api.post("/api/chat/cancel", params={"session_id": session_id})
            for ask_id, record in list(self._asks.items()):
                if record["session_id"] == session_id:
                    live = True
                    self._close(ask_id, "stopped")
        self._notice(peer, "stopped" if live else "idle")


__all__ = ["Ask", "Bridge", "File", "Folder", "Notice", "Send", "Text", "Typing"]
