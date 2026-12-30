"""Settings → Extensions' "Restart now" on a real ``lovia web`` process:
it comes back on the same port with what waited loaded, is the same process
where the platform can replace one (POSIX), and still stops when told to."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

from .test_extensions import _free_port, _place  # noqa: E402

WINDOWS = sys.platform == "win32"
SLOW = 60.0  # seconds, for a start or a stop on a slow runner

PROBE = """
import os
from fastapi import APIRouter
from lovia.web.extensions import Extension

def extension(ctx):
    router = APIRouter()

    @router.get("/pid")
    async def pid() -> dict[str, int]:
        return {"pid": os.getpid()}

    return Extension(router=router)
"""


class Served:
    def __init__(self, proc: subprocess.Popen[bytes], port: int, log: Path) -> None:
        self.proc = proc
        self.port = port
        self.log = log
        self.base = f"http://127.0.0.1:{port}"

    def ask(self, path: str, method: str = "GET") -> Any:
        req = urllib.request.Request(self.base + path, method=method)
        with urllib.request.urlopen(req, timeout=5) as answer:
            return json.loads(answer.read() or b"null")

    def rows(self) -> dict[str, str]:
        rows = self.ask("/api/extensions")["extensions"]
        return {row["id"]: row["status"] for row in rows}

    def until(self, what: Callable[[], bool], why: str) -> None:
        """Wait for ``what``; an unreachable server is "not yet"."""
        deadline = time.monotonic() + SLOW
        while time.monotonic() < deadline:
            try:
                if what():
                    return
            except OSError:
                pass
            time.sleep(0.1)
        pytest.fail(f"{why}:\n{self.log.read_text('utf-8', 'replace')}")

    def listening(self) -> bool:
        with socket.socket() as sock:
            return sock.connect_ex(("127.0.0.1", self.port)) == 0

    def stop(self) -> None:
        """What a terminal or a supervisor sends."""
        if WINDOWS:
            self.proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            self.proc.terminate()


@pytest.fixture
def served(tmp_path: Path) -> Iterator[Served]:
    home, ws = tmp_path / "home", tmp_path / "ws"
    ws.mkdir()
    _place(home, "probe", PROBE)
    port = _free_port()
    log = tmp_path / "server.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith("LOVIA_")}
    # A script's `pytest &` ignores SIGINT, and a child inherits that: start
    # the server as a terminal would, where Ctrl+C counts.
    inherited = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with log.open("wb") as out:
            proc = subprocess.Popen(
                [sys.executable, "-m", "lovia.web", str(ws)]
                + ["--home", str(home), "--port", str(port)],
                cwd=tmp_path,
                env={**env, "BROWSER": "true", "PYTHONUNBUFFERED": "1"},
                stdout=out,
                stderr=subprocess.STDOUT,
                # Its own group: Ctrl+Break can be sent to it alone.
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0,
            )
    finally:
        signal.signal(signal.SIGINT, inherited)
    site = Served(proc, port, log)
    try:
        site.until(lambda: site.rows() == {"probe": "running"}, "it did not start")
        yield site
    finally:
        if proc.poll() is None:
            site.stop()
            try:
                proc.wait(SLOW)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(SLOW)


def test_restart_loads_what_waits_in_the_same_process(
    served: Served, tmp_path: Path
) -> None:
    first = served.ask("/ext/probe/pid")["pid"]
    boot = served.ask("/api/extensions")["boot"]
    _place(tmp_path / "home", "later", PROBE)
    assert served.rows() == {"later": "pending", "probe": "running"}

    # A stream an open page holds: the restart must not wait for it.
    connected, ended = threading.Event(), threading.Event()

    def follow() -> None:
        try:
            with urllib.request.urlopen(served.base + "/api/events") as stream:
                connected.set()  # its headers are in: the old process holds it
                while stream.read(1024):
                    pass
        # However it ends: a cut mid-chunk is http.client.IncompleteRead.
        except Exception:  # noqa: BLE001 (any end of the stream is the point)
            pass
        ended.set()

    threading.Thread(target=follow, daemon=True).start()
    # Connected to the old process before the restart, not to the new one,
    # whose stream would never end.
    assert connected.wait(SLOW)

    assert served.ask("/api/extensions/restart", "POST") is None
    served.until(
        lambda: served.rows() == {"later": "running", "probe": "running"},
        "the restarted server did not load what waited",
    )
    # How a page tells it from the old one, where nothing waited.
    assert served.ask("/api/extensions")["boot"] != boot
    assert served.ask("/ext/later/pid") == served.ask("/ext/probe/pid")
    assert served.proc.poll() is None
    if WINDOWS:  # the first process waits on the one that serves
        assert served.ask("/ext/probe/pid")["pid"] != first
    else:  # replaced in place: whatever watches the PID sees no change
        assert served.ask("/ext/probe/pid")["pid"] == first == served.proc.pid
    assert ended.wait(10)

    # A second restart, of a restarted server (on Windows: by its parent).
    _place(tmp_path / "home", "third", PROBE)
    assert served.rows()["third"] == "pending"
    served.ask("/api/extensions/restart", "POST")
    served.until(
        lambda: served.rows().get("third") == "running", "it did not restart again"
    )
    assert served.proc.poll() is None

    # And it still stops as one that never restarted.
    served.stop()
    served.proc.wait(SLOW)
    served.until(lambda: not served.listening(), "something still listens")


@pytest.mark.skipif(WINDOWS, reason="a console's Ctrl+C can't be sent to one process")
def test_a_stop_during_the_restart_wins(served: Served) -> None:
    served.ask("/api/extensions/restart", "POST")
    served.proc.send_signal(signal.SIGINT)
    # 130 from main(); the signal itself once the new process is importing.
    assert served.proc.wait(SLOW) in (130, -signal.SIGINT)
    time.sleep(1.0)  # long enough for a restart to have come back
    assert not served.listening()
