"""Browser pairing in a real browser: ``lovia web`` on loopback without a
token. Its first start opens the pairing link in "this machine's browser" (a
``BROWSER`` command that hands the link to the test), a tab left on the
unpaired screen follows the one that paired, a bookmark works after a
restart that opens nothing, and Settings pairs another browser.

POSIX only: the start runs on a terminal (a pty here), and Windows has none.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import config
from ._harness import expect, load, server_python, sync_api

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(sys.platform == "win32", reason="needs a pty"),
]

UNPAIRED = ".lv-unpaired"
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class Server:
    """``lovia web`` on ``home``, its output on a terminal; the links it
    opens are written to ``opened``."""

    def __init__(self, root: Path, port: int) -> None:
        self.root, self.port = root, port
        self.url = f"http://127.0.0.1:{port}/"
        self.opened = root / "opened.txt"
        self.out = ""
        self.proc: subprocess.Popen[bytes] | None = None
        browser = root / "browser.sh"
        browser.write_text(f'#!/bin/sh\nprintf %s "$1" >> "{self.opened}"\n')
        browser.chmod(0o755)
        self.browser = browser

    def start(self) -> None:
        import pty

        self.out = ""
        main, side = pty.openpty()
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("LOVIA_") and k not in ("SSH_CONNECTION", "SSH_TTY")
        }
        self.proc = subprocess.Popen(
            [server_python(), "-m", "lovia.web", "--port", str(self.port)]
            + ["--home", str(self.root / "home"), str(self.root / "ws")],
            cwd=self.root,
            env={
                **env,
                "BROWSER": str(self.browser),
                "DISPLAY": env.get("DISPLAY", ":0"),  # a desktop, on Linux too
                "PYTHONUNBUFFERED": "1",
            },
            stdin=subprocess.DEVNULL,
            stdout=side,
            stderr=side,
        )
        os.close(side)

        def drain() -> None:  # a full pty would block the server's writes
            with contextlib.suppress(OSError):
                while chunk := os.read(main, 4096):
                    self.out += chunk.decode("utf-8", "replace")
            os.close(main)

        threading.Thread(target=drain, daemon=True).start()
        deadline = time.monotonic() + 30
        while "running at" not in self.out:
            if self.proc.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"no banner:\n{self.out}")
            time.sleep(0.05)
        while True:  # the banner is printed once bound; the shell answers
            try:
                urllib.request.urlopen(self.url, timeout=1)
                return
            except OSError:
                time.sleep(0.05)

    @property
    def banner(self) -> str:
        return _ANSI.sub("", self.out)

    def opened_link(self) -> str:
        deadline = time.monotonic() + 10
        while not self.opened.exists() or not self.opened.read_text():
            assert time.monotonic() < deadline, f"no browser opened:\n{self.out}"
            time.sleep(0.05)
        return self.opened.read_text()

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(10)


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    root = tmp_path_factory.mktemp("pairing")
    (root / "home").mkdir()
    (root / "ws").mkdir()
    # A model on a closed port: nothing here asks it anything.
    (root / "home" / "config.json").write_text(
        json.dumps(config("http://127.0.0.1:9/v1"))
    )
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    site = Server(root, port)
    site.start()
    try:
        yield site
    finally:
        site.stop()


@pytest.fixture(scope="module")
def chromium() -> Iterator[Any]:
    """Chromium without the harness's token: these browsers pair."""
    with sync_api.sync_playwright() as pw:
        try:
            launched = pw.chromium.launch()
        except sync_api.Error as exc:
            if os.environ.get("CI"):
                raise
            pytest.skip(f"Chromium is not installed for playwright: {exc}")
        yield launched
        launched.close()


@contextlib.contextmanager
def fresh_browser(chromium: Any) -> Iterator[Any]:
    """A browser of its own: no cookie yet."""
    context = chromium.new_context(
        viewport={"width": 1200, "height": 800}, locale="en-US"
    )
    context.set_default_timeout(10000)
    try:
        yield context.new_page()
    finally:
        context.close()


def test_first_start_opens_one_tab_and_others_follow(
    chromium: Any, server: Server
) -> None:
    # The first start opens the link itself, and prints none.
    link = server.opened_link()
    assert f"{server.url}#pair=" in link
    assert "opening your browser to pair it" in server.banner
    assert "#pair=" not in server.banner

    with fresh_browser(chromium) as first, fresh_browser(chromium) as second:
        # A tab opened before: not paired, the short screen.
        early = first
        early.goto(server.url, wait_until="domcontentloaded")
        expect(early.locator(UNPAIRED)).to_contain_text("isn't paired yet")
        expect(early.locator(UNPAIRED)).to_contain_text("Pair another browser")

        # The opened tab pairs this browser and leaves the address bar bare…
        first = early.context.new_page()
        load(first, link)
        expect(first.locator(UNPAIRED)).to_have_count(0)
        assert first.evaluate("location.hash") == ""
        # … and the early tab follows, with no click.
        expect(early.locator(UNPAIRED)).to_have_count(0)
        early.wait_for_function("() => window.lovia?.state !== undefined")
        early.close()

        cookies = {c["name"]: c for c in first.context.cookies()}
        cookie = cookies[f"lovia_session_{server.port}"]
        assert cookie["httpOnly"] and cookie["sameSite"] == "Strict"
        assert first.evaluate("document.cookie") == ""  # HttpOnly
        # The secret every change needs: where another port can't read it.
        assert first.evaluate("localStorage.getItem('lovia.pairing:')")

        # The bookmark: the bare address, and again after a restart, which
        # opens nothing and prints no link.
        load(first, server.url)
        expect(first.locator(UNPAIRED)).to_have_count(0)
        server.stop()
        server.opened.unlink()
        server.start()
        assert "pair" not in server.banner
        load(first, server.url)
        expect(first.locator(UNPAIRED)).to_have_count(0)
        assert not server.opened.exists()
        # A browser that never paired still isn't.
        second.goto(server.url, wait_until="domcontentloaded")
        expect(second.locator(UNPAIRED)).to_be_visible()

        # Settings → General: a link for another browser.
        first.click("#settings-btn")
        first.get_by_role("button", name="Get link").click()
        made = first.locator(".lv-pair-link code")
        expect(made).to_contain_text("#pair=")
        # Pasted into the open, unpaired page: only the fragment changes,
        # and the page pairs and loads again.
        second.evaluate("url => { location.href = url }", made.inner_text())
        expect(second.locator(UNPAIRED)).to_have_count(0)
        second.wait_for_function("() => window.lovia?.state !== undefined")
        load(second, server.url)
        expect(second.locator(UNPAIRED)).to_have_count(0)

        # A link shown is gone when its code expires.
        clocked = first.context.new_page()
        clocked.clock.install()
        load(clocked, server.url)
        clocked.click("#settings-btn")
        clocked.get_by_role("button", name="Get link").click()
        expect(clocked.locator(".lv-pair-link code")).to_contain_text("#pair=")
        clocked.clock.fast_forward(301_000)
        expect(clocked.locator(".lv-pair-link")).to_have_count(0)
        clocked.close()

        # A token link (a token server now on this origin) drops the secret
        # before any request could send it. Here the server still pairs: the
        # cookie without the secret reads, but would change nothing, so the
        # page says it isn't paired.
        with first.expect_request(lambda r: "/api/info" in r.url) as asked:
            first.goto(f"{server.url}?token=t", wait_until="domcontentloaded")
        assert "authorization" not in asked.value.headers
        assert first.evaluate("localStorage.getItem('lovia.pairing:')") is None
        expect(first.locator(UNPAIRED)).to_be_visible()
