"""Browser pairing (lovia/web/pairing.py): a lovia app on loopback without a
token answers a paired browser and ``ctx.api``'s token — not any process that
can reach the port. ``ctx.api`` streaming in this mode is
test_extensions.py's ``test_ctx_api_streams_from_the_listening_server``."""

from __future__ import annotations

import asyncio
import json
import re
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any, Callable

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent  # noqa: E402
from lovia.web import ChatStore, create_app, serve  # noqa: E402
from lovia.web import __main__ as cli  # noqa: E402
from lovia.web import _uvicorn  # noqa: E402
from lovia.web import pairing as pairing_module  # noqa: E402
from lovia.web.pairing import (  # noqa: E402
    CODE_TTL,
    OPEN_TTL,
    Pairing,
    may_open_browser,
    pairings_path,
)

from ..scripted_provider import ScriptedProvider  # noqa: E402

HOST, PORT = "127.0.0.1", 5683
BASE = f"http://127.0.0.1:{PORT}"
ORIGIN = {"Origin": BASE}
COOKIE = f"lovia_session_{PORT}"
# A file of the workspace, as a download link reads it: one of
# the reads a cookie alone may make.
RAW = "/api/workspace/raw?path=probe.txt&download=1"


@pytest.fixture
def launch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, write_config: Callable[..., Path]
) -> Callable[..., Any]:
    """The app ``lovia web --home <tmp>/home ARGS`` would listen with, its
    banner as ``app.state.banner`` and what it runs once bound as
    ``app.state.opener``; ``tty``: whether stdout is a terminal."""
    home = tmp_path / "home"
    write_config(home=home)
    (tmp_path / "probe.txt").write_text("probe")  # what RAW reads
    monkeypatch.chdir(tmp_path)

    def _launch(*argv: str, tty: bool = True) -> Any:
        served: dict[str, Any] = {}
        monkeypatch.setattr(
            cli, "_listen", lambda app, **kw: served.update(app=app, **kw)
        )
        monkeypatch.setattr(sys.stdout, "isatty", lambda: tty)
        monkeypatch.setattr(cli, "supports_color", lambda stream: False)
        home_args = [] if "--app" in argv else ["--home", str(home)]
        assert cli.main([*home_args, *argv]) == 0
        app = served["app"]
        app.state.banner = served["banner"]
        app.state.opener = served.get("opener")
        return app

    _launch.home = home  # type: ignore[attr-defined]
    return _launch


def _client(app: Any, base: str = BASE, **kwargs: Any) -> TestClient:
    return TestClient(app, base_url=base, **kwargs)


def _code(app: Any) -> str:
    found = re.search(r"/#pair=(\S+)", app.state.banner)
    assert found, app.state.banner
    return found.group(1)


def _pair(client: TestClient, code: str, origin: str = BASE) -> Any:
    return client.post("/auth/pair", json={"code": code}, headers={"Origin": origin})


def _paired(app: Any, code: str | None = None, base: str = BASE) -> TestClient:
    """A browser that opened a pairing link: the cookie in its jar, the
    secret in the header its page sends with every request."""
    client = _client(app, base)
    res = _pair(client, code or _code(app), base)
    assert res.status_code == 200, res.text
    client.headers["Authorization"] = f"Bearer {res.json()['secret']}"
    return client


def _cookie_only(client: TestClient, app: Any) -> TestClient:
    """The same browser's cookie, as a page of another port gets it sent."""
    return _client(app, cookies={COOKIE: client.cookies[COOKIE]})


def _reopened(client: TestClient, app: Any) -> TestClient:
    """The same browser, its cookie and secret both, on ``app``."""
    return _client(app, headers=dict(client.headers), cookies=client.cookies)


def _pairing(app: Any) -> Pairing:
    pairing = app.state.lovia_serving.pairing
    assert isinstance(pairing, Pairing)
    return pairing


def _scope(method: str, path: str, headers: dict[str, str]) -> dict[str, Any]:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", PORT),
    }


async def _status_unread(
    app: Any, method: str, path: str, headers: dict[str, str]
) -> int:
    """The answer to a request whose body must not be read."""

    async def receive() -> dict[str, object]:
        raise AssertionError("the body was read")

    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(_scope(method, path, headers), receive, send)
    return sent[0]["status"]


class _Stream:
    """``GET path`` held open, as the page's EventSource holds it."""

    def __init__(self, app: Any, path: str, headers: dict[str, str]) -> None:
        headers = {"host": f"127.0.0.1:{PORT}", **headers}
        self.sent: list[dict[str, Any]] = []
        self.left = asyncio.Event()

        async def receive() -> dict[str, object]:
            await self.left.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            self.sent.append(message)

        self.task = asyncio.create_task(
            app(_scope("GET", path, headers), receive, send)
        )

    async def started(self) -> dict[str, Any]:
        for _ in range(250):
            if self.sent:
                return self.sent[0]
            await asyncio.sleep(0.02)
        raise AssertionError("the stream never started")

    async def close(self) -> None:
        self.left.set()
        await asyncio.wait_for(self.task, 5)


# ------------------------------------------------------- anonymous callers -


def _mutations(app: Any) -> list[tuple[str, str]]:
    """Every API route that changes something, with a made-up id."""
    routes = [
        (method.upper(), re.sub(r"{[^}]+}", "x", path))
        for path, operations in app.openapi()["paths"].items()
        for method in operations
        if path.startswith("/api/") and method != "get"
    ]
    assert len(routes) > 20
    return routes


async def test_an_anonymous_local_request_is_refused_before_its_body(
    launch: Callable[..., Any],
) -> None:
    app = launch()
    # What a shell command would send: this machine's own Host and Origin.
    forged = {
        "host": f"127.0.0.1:{PORT}",
        "origin": BASE,
        "content-type": "application/json",
    }
    escalations = [
        ("POST", "/api/extensions"),  # install an extension
        ("POST", "/api/chat/approve"),  # answer its own approval
        ("PATCH", "/api/sessions/x"),  # switch its chat to full access
        ("POST", "/api/chat"),  # a new chat with workspace_mode
        ("POST", "/api/chat/stream"),
        ("PUT", "/api/config/assistant"),
        ("POST", "/api/pairing/code"),
    ]
    for method, path in [*escalations, *_mutations(app)]:
        assert await _status_unread(app, method, path, forged) == 401, path
    # The pairing route is public, but for this server's own page alone.
    elsewhere = {**forged, "origin": "http://127.0.0.1:3000"}
    assert await _status_unread(app, "POST", "/auth/pair", elsewhere) == 403


def test_an_anonymous_read_is_refused_and_the_shell_is_public(
    launch: Callable[..., Any],
) -> None:
    c = _client(launch())
    for path in ("/api/info", "/api/sessions", "/api/agents", "/api/events"):
        res = c.get(path, headers=ORIGIN)
        assert res.status_code == 401, path
        assert res.json()["detail"]["code"] == "pairing_required"
    for path in ("/", "/healthz", "/health"):
        assert c.get(path).status_code == 200, path
    # The shell carries no code.
    assert "pair" not in c.get("/").text.split("<body", 1)[0].lower()
    # A foreign Host is still told apart first.
    res = c.get("/api/info", headers={"Host": "evil.example"})
    assert res.json()["detail"]["code"] == "local_origin_required"


# ----------------------------------------------------------------- pairing -


def test_pairing_gives_a_secret_and_a_strict_http_only_cookie(
    launch: Callable[..., Any],
) -> None:
    app = launch()
    c = _client(app)
    res = _pair(c, _code(app))
    assert res.status_code == 200
    secret = res.json()["secret"]
    cookie = res.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE}=")
    attributes = {part.strip().lower() for part in cookie.split(";")[1:]}
    assert {"httponly", "samesite=strict", "path=/"} <= attributes
    assert f"max-age={400 * 86400}" in attributes  # the most a browser keeps
    assert "secure" not in attributes  # plain http on loopback
    # Two secrets: the cookie a page of another port can make the browser
    # send is not the one that changes anything.
    assert secret not in cookie and _code(app) not in cookie
    info = c.get("/api/info", headers={"Authorization": f"Bearer {secret}"})
    assert info.status_code == 200
    assert info.json()["features"]["pairing"] is True
    # Still the local app, not a guarded one: the desktop actions stay.
    assert info.json()["desktop"] is not None


def test_pairing_needs_this_servers_page(launch: Callable[..., Any]) -> None:
    app = launch()
    c = _client(app)
    for headers in ({}, {"Origin": "http://127.0.0.1:3000"}, {"Origin": "null"}):
        res = c.post("/auth/pair", json={"code": _code(app)}, headers=headers)
        assert res.status_code == 403, headers
    # This machine under another of its names, on this port.
    assert _pair(c, _code(app), f"http://localhost:{PORT}").status_code == 200


def test_behind_a_proxy_the_page_pairs_under_its_allowed_name(
    launch: Callable[..., Any],
) -> None:
    # nginx's default: Host is the upstream's, Origin the public page's.
    app = launch("--allowed-host", "chat.example.com", "--root-path", "/lovia")
    c = _client(app)
    public = "https://chat.example.com"
    assert _pair(c, _code(app), public).status_code == 200
    assert _pair(c, _code(app), "https://other.example.com").status_code == 403


def test_a_code_pairs_one_browser_once(launch: Callable[..., Any]) -> None:
    app = launch()
    _paired(app)
    res = _pair(_client(app), _code(app))
    assert res.status_code == 401
    assert res.json()["detail"]["code"] == "pairing_required"


def test_two_redemptions_at_once_pair_one_browser(launch: Callable[..., Any]) -> None:
    app = launch()
    pairing, code = _pairing(app), _code(app)
    start = threading.Barrier(8)
    won: list[str | None] = []

    def redeem() -> None:
        start.wait()
        won.append(pairing.redeem(code))

    threads = [threading.Thread(target=redeem) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len([w for w in won if w is not None]) == 1


def test_an_expired_code_pairs_nothing(
    launch: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = launch()
    code = _code(app)
    later = pairing_module.time.monotonic() + CODE_TTL + 1
    monkeypatch.setattr(pairing_module.time, "monotonic", lambda: later)
    assert _pair(_client(app), code).status_code == 401


def test_a_paired_browser_opening_a_link_leaves_its_code(
    launch: Callable[..., Any],
) -> None:
    app = launch()
    first = _paired(app)
    code = first.post("/api/pairing/code").json()["code"]
    res = _pair(first, code)
    assert res.status_code == 200 and res.json() == {"secret": None}
    _paired(app, code)  # still good for another


def test_a_browser_that_lost_its_secret_pairs_again_in_its_place(
    launch: Callable[..., Any],
) -> None:
    app = launch()
    first = _paired(app)
    code = first.post("/api/pairing/code").json()["code"]
    again = _cookie_only(first, app)
    assert again.post("/api/chat", json={"message": "hi"}).status_code == 401
    assert _pair(again, code).status_code == 200
    browsers = json.loads(pairings_path(launch.home, HOST, PORT).read_text())[
        "browsers"
    ]  # type: ignore[attr-defined]
    assert len(browsers) == 1  # the old pair replaced, not left behind
    assert first.get("/api/info").status_code == 401


def test_a_failed_save_changes_nothing(
    launch: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = launch()
    first = _paired(app)
    pairing = _pairing(app)
    code = pairing.new_code()
    save, full = pairing._save, True

    def save_unless_full(*args: Any) -> None:
        if full:
            raise OSError("disk full")
        save(*args)

    monkeypatch.setattr(pairing, "_save", save_unless_full)
    replacing = pairing.by_secret(first.headers["Authorization"].split()[1])
    with pytest.raises(OSError):
        pairing.redeem(code, replacing=replacing)
    # The browser still paired, and the code still good once a save works.
    assert first.get("/api/info").status_code == 200
    full = False
    assert pairing.redeem(code) is not None


def test_the_stored_digests_open_nothing(launch: Callable[..., Any]) -> None:
    app = launch()
    c = _paired(app)
    secret = c.headers["Authorization"].split()[1]
    text = pairings_path(launch.home, HOST, PORT).read_text()  # type: ignore[attr-defined]
    assert secret not in text and c.cookies[COOKIE] not in text
    (record,) = json.loads(text)["browsers"]
    stolen = _client(
        app,
        cookies={COOKIE: record["cookie"]},
        headers={"Authorization": f"Bearer {record['session']}"},
    )
    assert stolen.get("/api/info").status_code == 401
    assert _client(app, cookies={COOKIE: record["cookie"]}).get(RAW).status_code == 401


async def test_a_cookie_alone_reads_only_what_a_page_loads_without_a_header(
    launch: Callable[..., Any],
) -> None:
    app = launch()
    browser = _paired(app)
    cookie = _cookie_only(browser, app)
    # What a page puts in src, href or an EventSource: the cookie reads it.
    res = cookie.get(RAW)
    assert res.status_code == 200 and res.text == "probe"
    stream = _Stream(
        app, "/api/events", {"cookie": f"{COOKIE}={cookie.cookies[COOKIE]}"}
    )
    assert (await stream.started())["status"] == 200
    await stream.close()
    # The others' answers are past the guard (no such chat or command here).
    for path in (
        "/api/originals/content?session_id=x&key=y&version=1",
        "/api/sessions/x/attachments/a.png",
        "/api/sessions/x/tool-images/c/0",
        "/api/sessions/x/processes/p/log",
    ):
        assert cookie.get(path).status_code not in (401, 403), path
        assert browser.get(path).status_code == cookie.get(path).status_code, path
    # Any other read needs the secret: chats, config, secrets, files.
    for path in (
        "/api/info",
        "/api/sessions",
        "/api/sessions/x",
        "/api/config",
        "/api/config/mcp/x/secrets",
        "/api/workspace/files",
        "/api/sessions/x/export",
        "/api/sessions/x/ui-data/r",
    ):
        res = cookie.get(path)
        assert res.status_code == 401, path
        assert res.json()["detail"]["code"] == "pairing_required"
        assert browser.get(path).status_code != 401, path
    # What another port's page, or curl holding the cookie it leaked, sends.
    leaked = {
        "host": f"127.0.0.1:{PORT}",
        "origin": BASE,
        "content-type": "application/json",
        "cookie": f"{COOKIE}={browser.cookies[COOKIE]}",
    }
    for method, path in _mutations(app):
        assert await _status_unread(app, method, path, leaked) == 401, path
    res = cookie.post("/api/pairing/code")
    assert res.json()["detail"]["code"] == "pairing_required"
    # The secret changes things, with no Origin: no page can forge a header.
    assert browser.post("/api/pairing/code").status_code == 200


def test_another_ports_browser_is_not_this_ones(launch: Callable[..., Any]) -> None:
    here = _paired(launch())
    there_app = launch("--port", str(PORT + 1))
    there = _paired(there_app, base=f"http://127.0.0.1:{PORT + 1}")
    # Each listener keeps a file of its own: two servers on one home never
    # write the same one.
    home = launch.home  # type: ignore[attr-defined]
    for port in (PORT, PORT + 1):
        path = pairings_path(home, HOST, port)
        assert len(json.loads(path.read_text())["browsers"]) == 1
    # Nor do IPv4 and IPv6 listeners on one port.
    assert pairings_path(home, "::1", PORT) != pairings_path(home, HOST, PORT)
    assert pairings_path(home, "::1", PORT).name == f"web-pairings-__1-{PORT}.json"
    app = launch()
    foreign = there.cookies[f"lovia_session_{PORT + 1}"]
    assert _client(app, cookies={COOKIE: foreign}).get(RAW).status_code == 401
    secret = there.headers["Authorization"]
    assert (
        _client(app, headers={"Authorization": secret}).get("/api/info").status_code
        == 401
    )
    assert _reopened(here, app).get("/api/info").status_code == 200


def test_a_bookmark_works_after_a_cold_start(launch: Callable[..., Any]) -> None:
    c = _paired(launch())
    again = launch(tty=False)  # a new process: the records are read back
    assert _cookie_only(c, again).get(RAW).status_code == 200
    assert _reopened(c, again).post("/api/pairing/code").status_code == 200


def test_a_damaged_record_pairs_no_browser(
    launch: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    c = _paired(launch())
    path = pairings_path(launch.home, HOST, PORT)  # type: ignore[attr-defined]
    path.write_text('{"browsers": [{"session": "ab"')
    warned: list[str] = []
    monkeypatch.setattr(pairing_module.log, "warning", lambda m, *a: warned.append(m))
    again = launch()
    assert warned and "can't be read" in warned[0]
    assert _client(again, headers=dict(c.headers)).get("/api/info").status_code == 401
    # Pairing anew writes a sound file in its place.
    _paired(again)
    assert len(json.loads(path.read_text())["browsers"]) == 1


def test_a_browser_that_lost_its_cookie_gets_a_new_one(
    launch: Callable[..., Any],
) -> None:
    # A browser keeps a cookie 400 days at most; the secret stays.
    app = launch()
    c = _paired(app)
    before = pairings_path(launch.home, HOST, PORT).read_text()  # type: ignore[attr-defined]
    lost = _client(app, headers=dict(c.headers))  # the secret, no cookie
    res = lost.get("/api/info")
    assert res.status_code == 200 and res.headers["set-cookie"].startswith(f"{COOKIE}=")
    assert lost.cookies[COOKIE] == c.cookies[COOKIE]  # the same one, again
    assert "set-cookie" not in lost.get("/api/info").headers  # once it has it
    # Nothing is written for it.
    assert pairings_path(launch.home, HOST, PORT).read_text() == before  # type: ignore[attr-defined]


# ---------------------------------------------------------------- Settings -


def test_settings_pairs_another_browser(launch: Callable[..., Any]) -> None:
    app = launch()
    first = _paired(app)
    made = first.post("/api/pairing/code").json()
    assert made["expires_in"] == int(CODE_TTL)
    second = _paired(app, made["code"])
    assert second.get("/api/info").status_code == 200
    assert first.get("/api/info").status_code == 200
    # Both for good: a restart keeps them, and forgets no pairing.
    again = launch(tty=False)
    for browser in (first, second):
        assert _reopened(browser, again).get("/api/info").status_code == 200
    # Deleting the file forgets them all.
    pairings_path(launch.home, HOST, PORT).unlink()  # type: ignore[attr-defined]
    fresh = launch()
    assert _reopened(first, fresh).get("/api/info").status_code == 401
    assert "#pair=" in fresh.state.banner  # and the next start invites one


def test_an_unpaired_caller_gets_no_code(launch: Callable[..., Any]) -> None:
    c = _client(launch())
    assert c.post("/api/pairing/code", headers=ORIGIN).status_code == 401


def test_ctx_apis_token_opens_the_api(launch: Callable[..., Any]) -> None:
    app = launch()
    token = _pairing(app).extension_token
    c = _client(app, headers={"Authorization": f"Bearer {token}"})
    assert c.get("/api/info").status_code == 200
    assert c.post("/api/pairing/code").status_code == 200
    wrong = _client(app, headers={"Authorization": "Bearer guess"})
    assert wrong.get("/api/info").status_code == 401
    assert token not in app.state.banner


# ------------------------------------------------------------------ banner -


def test_a_terminal_gets_the_link_a_redirect_never_does(
    launch: Callable[..., Any],
) -> None:
    shown = launch().state.banner
    assert f"running at {BASE}/#pair=" in shown
    assert "one-time link (5 min)" in shown
    hidden = launch(tty=False).state.banner
    assert "#pair=" not in hidden
    assert "to pair a browser, start this in a terminal" in hidden
    proxied = launch("--root-path", "/lovia").state.banner
    assert "running at <your proxy>/lovia/#pair=" in proxied


def test_a_paired_listener_invites_no_one(launch: Callable[..., Any]) -> None:
    _paired(launch())
    banner = launch().state.banner
    assert f"running at {BASE}\n" in banner + "\n" and "#pair=" not in banner
    assert "pair" not in banner


@pytest.fixture
def opens(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What this machine's browser is asked to open: everything, as if a
    desktop session were running the test."""
    monkeypatch.delenv("LOVIA_WEB_NO_OPEN")
    for var in ("SSH_CONNECTION", "SSH_TTY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    return opened


def test_the_first_start_opens_the_browser_once(
    launch: Callable[..., Any], opens: list[str]
) -> None:
    app = launch()
    # Opened once the port is bound, under the plain address: no link printed.
    assert "#pair=" not in app.state.banner
    assert "opening your browser to pair it" in app.state.banner
    assert opens == []
    app.state.opener()
    (url,) = opens
    assert url.startswith(f"{BASE}/#pair=")
    _paired(app, url.split("#pair=")[1])
    # Every later start opens nothing.
    again = launch()
    assert again.state.opener is None and "pair" not in again.state.banner


def test_the_opened_link_lives_a_minute(
    launch: Callable[..., Any], opens: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = launch()
    app.state.opener()
    later = pairing_module.time.monotonic() + OPEN_TTL + 1
    monkeypatch.setattr(pairing_module.time, "monotonic", lambda: later)
    assert _pair(_client(app), opens[0].split("#pair=")[1]).status_code == 401


def test_no_open_prints_the_link(launch: Callable[..., Any], opens: list[str]) -> None:
    app = launch("--no-open")
    assert app.state.opener is None and f"{BASE}/#pair=" in app.state.banner
    behind = launch("--root-path", "/lovia")  # the proxy's address is unknown
    assert behind.state.opener is None and "#pair=" in behind.state.banner
    assert opens == []


@pytest.mark.parametrize(
    "env",
    [
        {"LOVIA_WEB_NO_OPEN": "1"},
        {"SSH_CONNECTION": "10.0.0.2 51000 10.0.0.1 22"},
        {"SSH_TTY": "/dev/ttys001"},
    ],
)
def test_where_no_browser_is_opened(
    opens: list[str], monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    assert may_open_browser()
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert not may_open_browser()


def test_linux_without_a_display_opens_none(
    opens: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pairing_module.sys, "platform", "linux")
    assert may_open_browser()
    monkeypatch.delenv("DISPLAY")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert not may_open_browser()
    monkeypatch.setenv("LOVIA_WEB_NO_OPEN", "0")  # 0 is no
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert may_open_browser()


def test_a_browser_that_wont_open_gets_the_link_printed(
    launch: Callable[..., Any],
    opens: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = launch()
    monkeypatch.setattr(webbrowser, "open", lambda url: False)
    capsys.readouterr()
    app.state.opener()
    printed = capsys.readouterr().out
    found = re.search(r"no browser opened — (\S+/#pair=(\S+))", printed)
    assert found, printed
    _paired(app, found.group(2))


# ------------------------------------------------------- other front doors -


def test_a_token_keeps_token_mode(
    launch: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOVIA_WEB_TOKEN", "s3cret")
    app = launch()
    assert app.state.lovia_serving.pairing is None
    assert "#pair=" not in app.state.banner
    c = _client(app)
    assert c.get("/api/info").json()["detail"]["code"] == "server_token"
    assert c.post("/auth/pair", json={"code": "x"}).status_code == 404
    auth = {"Authorization": "Bearer s3cret"}
    assert c.get("/api/info", headers=auth).json()["features"]["pairing"] is False


def test_off_loopback_keeps_its_generated_token(launch: Callable[..., Any]) -> None:
    app = launch("--host", "0.0.0.0", "--readonly")
    assert app.state.lovia_serving.pairing is None
    assert "/?token=" in app.state.banner


def _desktop_paired(app: Any, code: str) -> None:
    """``app`` answers its paired browser alone, and is still the local app
    for it: the desktop actions stay on."""
    assert _client(app).get("/api/info", headers=ORIGIN).status_code == 401
    info = _paired(app, code).get("/api/info").json()
    assert info["features"]["pairing"] is True and info["desktop"] is not None


@pytest.mark.parametrize("target", ["agent", "app"])
def test_an_app_lovia_web_serves_pairs_too(
    launch: Callable[..., Any], tmp_path: Path, fake_home: Path, target: str
) -> None:
    module = f"paired_app_mine_{target}"
    (tmp_path / f"{module}.py").write_text(
        "from lovia import Agent\nfrom lovia.web import create_app\n"
        "agent = Agent(name='s', model='m')\napp = create_app(agent)\n"
    )
    app = launch("--app", f"{module}:{target}")
    _desktop_paired(app, _code(app))
    # Kept in lovia's own home: such an app has none of its own.
    assert pairings_path(fake_home / ".lovia", HOST, PORT).exists()


def test_serve_pairs_on_loopback(
    monkeypatch: pytest.MonkeyPatch,
    fake_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ran: dict[str, Any] = {}
    monkeypatch.setattr(
        _uvicorn, "run", lambda config, on_start=None: ran.update(on_start=on_start)
    )
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    agent = Agent(name="bot", model=ScriptedProvider([]))
    app = create_app(agent, store=ChatStore.in_memory())
    serve(app, host="127.0.0.1", port=PORT)
    printed = capsys.readouterr().out
    found = re.search(r"lovia: \S+/#pair=(\S+)", printed)
    assert found and ran["on_start"] is None, printed  # LOVIA_WEB_NO_OPEN
    _desktop_paired(app, found.group(1))
    assert pairings_path(fake_home / ".lovia", HOST, PORT).exists()
    # A paired listener's next start prints no link.
    serve(create_app(agent, store=ChatStore.in_memory()), host="127.0.0.1", port=PORT)
    assert "#pair=" not in capsys.readouterr().out


def test_an_app_mounted_into_yours_brings_its_own_door(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_uvicorn, "run", lambda config, on_start=None: None)
    outer = FastAPI()
    outer.mount("/chat", create_app(Agent(name="bot", model=ScriptedProvider([]))))
    serve(outer, host="127.0.0.1", port=PORT)
    assert _client(outer).get("/chat/api/info").status_code == 200
