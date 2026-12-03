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
    with log.open("wb") as out:
        proc = subprocess.Popen(
            [server_python(), *command(port)],
            cwd=cwd,
            env={**os.environ, "BROWSER": "true", "PYTHONUNBUFFERED": "1"},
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
        chromium = pw.chromium.launch()
        yield chromium
        chromium.close()


@contextlib.contextmanager
def new_page(browser: Any) -> Iterator[Any]:
    """A page of its own context (nothing kept from another test), wide
    enough for the Files panel's list beside an open file."""
    context = browser.new_context(viewport={"width": 1500, "height": 900})
    context.set_default_timeout(5000)
    try:
        yield context.new_page()
    finally:
        context.close()


def load(page: Any, url: str) -> None:
    """Open ``url`` and wait for the app's start to be over."""
    page.goto(url, wait_until="domcontentloaded")  # never networkidle: SSE stays open
    page.evaluate("() => window.lovia.ready")


def held(page: Any, pattern: str) -> Callable[[], None]:
    """Hold every request matching ``pattern`` until the returned function is
    called: an answer made to arrive late, with no sleeping."""
    waiting: list[Any] = []
    page.route(pattern, lambda route: waiting.append(route))

    def release() -> None:
        assert waiting, f"nothing asked for {pattern}: the test proves nothing"
        for route in waiting:
            url = route.request.url
            with page.expect_response(lambda r, url=url: r.url == url):
                route.continue_()
        waiting.clear()
        page.unroute(pattern)
        # The answers are in; give the page's handlers their turn to draw.
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => setTimeout(r, 50)))"
        )

    return release
