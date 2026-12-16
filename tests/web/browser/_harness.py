"""What the browser tests share: a server process on a free port, Chromium,
and a way to make an answer arrive late.

The server runs under ``LOVIA_SERVER_PYTHON`` (default: the repo's ``.venv``,
else this interpreter), which needs ``lovia[web]``; the test process needs
only ``pytest`` and ``playwright``.
"""

from __future__ import annotations

import contextlib
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect

REPO = Path(__file__).resolve().parents[3]


def server_python() -> str:
    if os.environ.get("LOVIA_SERVER_PYTHON"):
        return os.environ["LOVIA_SERVER_PYTHON"]
    for rel in (".venv/bin/python", ".venv/Scripts/python.exe"):
        if (REPO / rel).exists():
            return str(REPO / rel)
    return sys.executable


@contextlib.contextmanager
def serving(command: Callable[[int], list[str]], cwd: Path) -> Iterator[str]:
    """Run ``command(port)`` under the server's interpreter until the block
    ends; yields the URL once it answers."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    log = cwd / "server.log"
    # None of the developer's own setup (LOVIA_DB, LOVIA_APP, a token…): the
    # server must open the seeded files and nothing else.
    env = {k: v for k, v in os.environ.items() if not k.startswith("LOVIA_")}
    with log.open("wb") as out:
        proc = subprocess.Popen(
            [server_python(), *command(port)],
            cwd=cwd,
            env={**env, "BROWSER": "true", "PYTHONUNBUFFERED": "1"},
            stdout=out,
            stderr=subprocess.STDOUT,
        )
    url = f"http://127.0.0.1:{port}/"
    try:
        deadline = time.monotonic() + 30
        while True:
            if proc.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"the server did not come up:\n{log.read_text()}")
            try:
                urllib.request.urlopen(url, timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    with sync_api.sync_playwright() as pw:
        try:
            chromium = pw.chromium.launch()
        except sync_api.Error as exc:
            if os.environ.get("CI"):
                raise  # the job that installs Chromium must find it
            pytest.skip(f"Chromium is not installed for playwright: {exc}")
        yield chromium
        chromium.close()


@contextlib.contextmanager
def new_page(browser: Any) -> Iterator[Any]:
    """A page of its own context (nothing kept from another test), wide
    enough for the Files panel's list beside an open file."""
    # en-US: the page follows the browser's language, the tests read English.
    context = browser.new_context(
        viewport={"width": 1500, "height": 900}, locale="en-US"
    )
    context.set_default_timeout(5000)
    try:
        yield context.new_page()
    finally:
        context.close()


def more_action(page: Any, item: str) -> None:
    """Pick ``item`` in the open file's "⋯" menu: where the viewer keeps the
    change / whole file switch, line wrap, attach, copy and download."""
    page.click("#files-more")
    page.locator(".lv-popup-menu [role^=menuitem]").filter(has_text=item).click()


def load(page: Any, url: str) -> None:
    """Open ``url`` and wait for the app's start to be over."""
    page.goto(url, wait_until="domcontentloaded")  # never networkidle: SSE stays open
    # Under heavy machine load `window.lovia` (set by main.js) has been seen
    # missing when this first runs, so wait for it too; `ready` stays pending
    # when the start fails: bound both waits ourselves.
    page.evaluate(
        """() => new Promise((ok, no) => {
            const end = Date.now() + 10000;
            const poll = () => {
                if (window.lovia) return window.lovia.ready.then(ok, no);
                if (Date.now() > end) return no(new Error('no window.lovia in 10s'));
                setTimeout(poll, 20);
            };
            poll();
            setTimeout(() => no(new Error('not ready in 10s')), 10000);
        })"""
    )


def held(page: Any, pattern: str, *, stub: bool = False) -> Callable[[], None]:
    """Hold every request matching ``pattern`` until the returned function is
    called: an answer made to arrive late, with no sleeping.

    Let go, a request goes to the server, past any stub of the test's own;
    ``stub=True`` hands it to that stub instead — for an endpoint whose server
    would ask a live service."""
    waiting: list[Any] = []
    page.route(pattern, lambda route: waiting.append(route))

    def release() -> None:
        # A route's handler runs on a task of its own, after the request
        # event: a request `page.expect_request` has seen may not be held
        # yet. Let the handler have its turn before asking.
        deadline = time.monotonic() + 5
        while not waiting and time.monotonic() < deadline:
            page.wait_for_timeout(10)
        assert waiting, f"nothing asked for {pattern}: the test proves nothing"

        def let_go() -> None:
            while waiting:
                route = waiting.pop(0)
                url = route.request.url
                with page.expect_response(lambda r, url=url: r.url == url) as answer:
                    route.fallback() if stub else route.continue_()
                answer.value.finished()  # the body too, not only the headers

        let_go()
        page.unroute(pattern)
        let_go()  # one the page sent on hearing an answer, before the unroute
        # The answers are in; give the page's handlers their turn to draw.
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => setTimeout(r, 50)))"
        )

    return release
