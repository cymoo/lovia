"""Browser pairing: what guards a lovia app's API on loopback without a token.

Every process on this machine can reach a loopback port — the agent's own
shell too — so the Host check alone (:mod:`lovia.web.auth`) can't tell the
person's browser from a ``curl``. A browser pairs once, through a one-time
link (``/#pair=<code>``, a fragment: it never reaches a request log) that the
first start opens in this machine's browser, or prints; the page posts the
code to ``/auth/pair`` and gets two secrets of its own:

* **the session secret**, in the response body. The page keeps it in
  ``localStorage`` — another port is another origin, and can't read it — and
  sends it as ``Authorization: Bearer`` on every request it makes.
* **an HttpOnly cookie**, for the requests a page can't add a header to (the
  event stream, images, downloads): those reads alone
  (:data:`_COOKIE_READS`). Cookies don't keep ports apart, so a page served
  from another port of this machine can make the browser send it. It is
  derived from the secret, so a request with the secret sets it again
  wherever the browser lost it.

The server keeps each browser's two SHA-256 digests in a file of its own
listener's (:func:`pairings_path`): bookmarks keep working across restarts,
and the file holds nothing that opens the API. A pairing doesn't expire;
deleting the file forgets every browser. ``ctx.api`` carries the process's
**extension token**: in memory only, new on every start, never printed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Collection
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

try:
    from fastapi import APIRouter, Depends, FastAPI, Request, Response
    from starlette.types import Scope
except ImportError as exc:  # pragma: no cover - depends on optional env
    from ._deps import raise_missing_web_extra

    raise_missing_web_extra(exc)

from pydantic import BaseModel, Field

from .api.routing import GuardedRoute
from .auth import generate_token, is_local_name
from .errors import WebError

log = logging.getLogger(__name__)

#: Every listener's file in lovia's home starts so (see :func:`pairings_path`).
PAIRINGS_PREFIX = "web-pairings"
CODE_TTL = 5 * 60.0  # a link printed, or made in Settings
OPEN_TTL = 60.0  # the link a start opens itself: the browser takes it at once
_COOKIE_AGE = 400 * 24 * 3600  # the most a browser keeps one (Chrome's cap)

# What a cookie alone may read: the requests a page makes without a header of
# its own. Everything else — every change, and every other read (chats,
# config, secrets) — needs the session secret.
_ID = "[^/]+"
_COOKIE_READS = tuple(
    re.compile(pattern)
    for pattern, _reason in (
        ("/api/events", "the page's EventSource"),
        ("/api/workspace/raw", "files in <img>, <iframe>, <video>, and download links"),
        ("/api/originals/content", "a file's earlier version, shown and downloaded so"),
        (f"/api/sessions/{_ID}/attachments/{_ID}", "attachment previews and downloads"),
        (f"/api/sessions/{_ID}/tool-images/{_ID}/\\d+", "a tool result's images"),
        (f"/api/sessions/{_ID}/processes/{_ID}/log", "a command's log, downloaded"),
    )
)


def _cookie_reads(request: Request) -> bool:
    """Whether the request is one a cookie alone may make: see
    :data:`_COOKIE_READS`."""
    if request.method not in ("GET", "HEAD"):
        return False
    path, root = request.scope.get("path", ""), request.scope.get("root_path", "")
    if root and path.startswith(root):
        path = path[len(root) :]
    return any(pattern.fullmatch(path) for pattern in _COOKIE_READS)


def pairings_path(home: Path, host: str, port: int, prefix: str = "") -> Path:
    """The paired browsers of the listener on ``host:port`` under ``prefix``:
    a file each, so two servers sharing a home (IPv4 and IPv6 on one port
    too) never write one file."""
    name = f"{PAIRINGS_PREFIX}-{re.sub(r'[^A-Za-z0-9.-]', '_', host)}-{port}"
    if prefix.strip("/"):
        name += "-" + hashlib.sha256(prefix.encode()).hexdigest()[:8]
    return Path(home) / f"{name}.json"


def may_open_browser() -> bool:
    """Whether a start may open this machine's browser: not when told not to
    (``LOVIA_WEB_NO_OPEN``), over SSH, or on a Linux without a display."""
    env = os.environ
    if env.get("LOVIA_WEB_NO_OPEN", "") not in ("", "0"):
        return False
    if env.get("SSH_CONNECTION") or env.get("SSH_TTY"):
        return False
    if sys.platform.startswith("linux"):
        return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))
    return True


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _cookie_of(secret: str) -> str:
    # One-way: the cookie a page leaks to another port opens no secret.
    return _digest(f"lovia-pairing-cookie\0{secret}")


def _bearer(request: Request) -> str | None:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip() or None


def pairing_required(message: str = "this browser isn't paired") -> WebError:
    return WebError(
        401,
        "pairing_required",
        message,
        hint="pair it from a browser that is (Settings → General → Pair another "
        "browser); scripts set LOVIA_WEB_TOKEN and send it as "
        "'Authorization: Bearer <token>'",
    )


class _PairIn(BaseModel):
    code: str = Field(max_length=200)


class Paired(BaseModel):
    """``secret``: the page's session secret; ``None`` when the browser
    asking is paired already."""

    secret: str | None


class PairingCode(BaseModel):
    """A fresh one-time code that pairs another browser: the page makes the
    link, under the address it was opened at."""

    code: str
    expires_in: int


class Pairing:
    """The paired browsers of one listener (an address and port, under a
    path prefix).

    A file that can't be read pairs no browser (it fails closed); the next
    pairing writes a sound one in its place.
    """

    def __init__(self, home: Path, *, host: str, port: int, prefix: str = "") -> None:
        self.path = pairings_path(home, host, port, prefix)
        self.port = port
        # Cookies don't keep ports apart: the name does, for two servers.
        self.cookie = f"lovia_session_{port}"
        self.extension_token = generate_token()
        self._codes: dict[str, float] = {}  # code → time.monotonic() deadline
        self._lock = threading.Lock()
        self._browsers = self._read()  # session digest → cookie digest

    # ------------------------------------------------------------ the file -

    def _read(self) -> dict[str, str]:
        try:
            records = json.loads(self.path.read_text(encoding="utf-8"))["browsers"]
            browsers = {}
            for record in records:
                session, cookie = record["session"], record["cookie"]
                if not isinstance(session, str) or not isinstance(cookie, str):
                    raise ValueError("a record's digests are strings")
                browsers[session] = cookie
            return browsers
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("%s can't be read (%s): no browser is paired", self.path, exc)
            return {}

    def _save(self, browsers: dict[str, str]) -> None:
        """Write ``browsers``, atomically. Under ``_lock``."""
        records = [{"session": s, "cookie": c} for s, c in browsers.items()]
        text = json.dumps({"version": 1, "browsers": records}, indent=2)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=self.path.parent, prefix=f"{self.path.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text + "\n")
            with suppress(OSError):  # best-effort; Windows ignores mode bits
                os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            with suppress(OSError):
                os.unlink(tmp)
            raise

    # --------------------------------------------------------- credentials -

    def new_code(self, ttl: float = CODE_TTL) -> str:
        """A one-time pairing code, good for ``ttl`` seconds."""
        code = generate_token()
        now = time.monotonic()
        with self._lock:
            self._codes = {c: d for c, d in self._codes.items() if d > now}
            self._codes[code] = now + ttl
        return code

    def redeem(self, code: str, *, replacing: str | None = None) -> str | None:
        """A new browser's session secret for ``code``, which is spent
        (``replacing``: the session it takes the place of); ``None`` for a
        code that is unknown, spent or expired. A failed save changes
        nothing, the code included."""
        with self._lock:
            deadline = self._codes.get(code)
            if deadline is None or deadline < time.monotonic():
                self._codes.pop(code, None)
                return None
            secret = generate_token()
            staged = {k: c for k, c in self._browsers.items() if k != replacing}
            staged[_digest(secret)] = _digest(_cookie_of(secret))
            self._save(staged)
            del self._codes[code]
            self._browsers = staged
        return secret

    def by_secret(self, secret: str | None) -> str | None:
        """The session digest of a paired browser's secret."""
        key = _digest(secret) if secret else None
        return key if key in self._browsers else None

    def by_cookie(self, cookie: str | None) -> str | None:
        """The session digest of a paired browser's cookie."""
        if not cookie:
            return None
        digest = _digest(cookie)
        return next((k for k, c in self._browsers.items() if c == digest), None)

    def _cookie_header(self, scope: Scope, secret: str) -> tuple[bytes, bytes]:
        response = Response()
        response.set_cookie(
            self.cookie,
            _cookie_of(secret),
            max_age=_COOKIE_AGE,
            path=scope.get("root_path", "").rstrip("/") + "/",
            secure=scope.get("scheme") == "https",
            httponly=True,
            samesite="strict",
        )
        return next(h for h in response.raw_headers if h[0] == b"set-cookie")

    async def authenticate(self, request: Request, response: Response) -> None:
        """Admit ctx.api's token, a paired browser's secret, or — to read
        what a page loads by URL — its cookie; else 401. A request with the
        secret but not its cookie gets the cookie on ``response`` (a route's
        value carries it; the page's first, ``/api/info``, is one)."""
        bearer = _bearer(request)
        if bearer is not None:
            if secrets.compare_digest(bearer, self.extension_token):
                return
            if self.by_secret(bearer) is None:
                raise pairing_required("this browser's pairing isn't known here")
            if request.cookies.get(self.cookie) != _cookie_of(bearer):
                response.raw_headers.append(self._cookie_header(request.scope, bearer))
            return
        if self.by_cookie(request.cookies.get(self.cookie)) is None:
            raise pairing_required()
        if not _cookie_reads(request):
            raise pairing_required("this needs this browser's pairing secret")

    # ------------------------------------------------------------ a start -

    def link(self, origin: str, code: str) -> str:
        """The page's address under ``origin``, with ``code`` to pair it."""
        return f"{origin.rstrip('/')}/#pair={code}"

    def greet(
        self, origin: str, notes: list[str], *, may_open: bool
    ) -> tuple[str | None, Callable[[], None] | None]:
        """How a start invites the first browser: the banner's address with a
        one-time code (``None``: the plain one), and what to run once the
        port is bound (open it in this machine's browser). A listener with a
        paired browser invites none: Settings pairs another."""
        if self._browsers:
            return None, None
        if may_open:
            notes.insert(0, "opening your browser to pair it")
            return None, lambda: self._open(origin)
        return self._invite(origin, notes), None

    def _invite(self, origin: str, notes: list[str]) -> str | None:
        """A printed link, on a terminal alone — never into a log a redirect
        keeps."""
        if not sys.stdout.isatty():
            notes.insert(0, "to pair a browser, start this in a terminal")
            return None
        notes.insert(
            0,
            "a one-time link (5 min) that pairs the browser opening it; "
            "after that the plain address works",
        )
        return self.link(origin, self.new_code())

    def _open(self, origin: str) -> None:
        import webbrowser

        try:
            opened = webbrowser.open(self.link(origin, self.new_code(OPEN_TTL)))
        except webbrowser.Error:
            opened = False
        if not opened:
            notes: list[str] = []
            link = self._invite(origin, notes)
            print(f"no browser opened — {link or notes[0]}", flush=True)

    # -------------------------------------------------------------- routes -

    def from_own_page(self, request: Request, names: Collection[str]) -> bool:
        """Whether the ``Origin`` is this server's page: the ``Host`` the
        request names, a name a proxy forwards under (``names``), or this
        machine on this port."""
        origin, host = request.headers.get("origin"), request.headers.get("host")
        try:
            parts = urlsplit(origin or "")
            port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
        except ValueError:
            return False
        if not parts.netloc:
            return False
        if host and parts.netloc.lower() == host.lower():
            return True
        if (parts.hostname or "") in names:
            return True
        return is_local_name(parts.netloc) and port == self.port

    def mount(self, app: FastAPI) -> None:
        """Guard ``app``'s API with this (an app ``create_app`` built and
        :func:`~lovia.web.app.serve`'s rules admitted unguarded), and serve
        ``/auth/pair`` and the route Settings pairs another browser with."""
        serving = app.state.lovia_serving
        serving.pairing = self
        app.state.deps.pairing = True

        async def own_page(request: Request) -> None:
            serving.check_host(request)
            if not self.from_own_page(request, serving.local_hosts or ()):
                raise WebError(
                    403,
                    "local_origin_required",
                    "pairing must come from this server's own page",
                    hint="behind a proxy, name its address: lovia web "
                    "--allowed-host NAME",
                )

        # Public, but this server's own page alone: checked before the body.
        public = APIRouter(route_class=GuardedRoute, dependencies=[Depends(own_page)])

        @public.post("/auth/pair", response_model=Paired, include_in_schema=False)
        async def pair(body: _PairIn, request: Request, response: Response) -> Paired:
            if self.by_secret(_bearer(request)) is not None:
                return Paired(secret=None)  # the code stays for another browser
            replacing = self.by_cookie(request.cookies.get(self.cookie))
            secret = self.redeem(body.code.strip(), replacing=replacing)
            if secret is None:
                raise pairing_required("this pairing link was used or has expired")
            response.raw_headers.append(self._cookie_header(request.scope, secret))
            return Paired(secret=secret)

        api = APIRouter(prefix="/api/pairing", route_class=GuardedRoute)

        @api.post("/code", response_model=PairingCode)
        async def new_code() -> PairingCode:
            return PairingCode(code=self.new_code(), expires_in=int(CODE_TTL))

        app.include_router(public)
        app.include_router(api, dependencies=[Depends(serving.guard)])
