"""What the Files panel's browser tests share (``test_files_panel.py``,
``test_files_tree.py``): a workspace with chats that wrote into it, a server
on it, a stub model, and the helpers that read the panel.

The workspace ``ws`` is a git repository: at HEAD a chain of lone folders
(``src/app/core``), a folder of two (``docs``), one past a page (``many``);
uncommitted, the files CHAT and OTHER wrote and a few nobody did. ``alt`` is a
plain folder with a ``report.md`` and a ``docs/`` of its own.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

# 32 hex, as the page mints them. CHAT, OTHER and QUIET work in ``ws``; ALT,
# EMPTY and LIVE (the one a message is sent in) in ``alt``.
CHAT, OTHER, QUIET = "a" * 32, "b" * 32, "d" * 32
ALT, EMPTY, LIVE = "e" * 32, "f" * 32, "c" * 32
WROTE = {
    CHAT: ["report.md", "notes/summary.md"],
    OTHER: ["docs/guide.md"],
    ALT: ["report.md"],
}
REPORT = "a\nB\nc\nd\n"  # against "a\nb\nc\n" at HEAD: +2 −1


def seed(home: str, ws: str, alt: str) -> None:
    """The chats, each with the writes of ``WROTE`` in its history. Runs
    under the server's interpreter."""
    import asyncio

    from lovia.transcript import (
        AssistantTextEntry,
        InputEntry,
        ToolCallEntry,
        ToolResultEntry,
    )
    from lovia.web.store import ChatStore

    async def write() -> None:
        store = ChatStore.sqlite(str(Path(home) / "lovia.db"))
        roots = {CHAT: ws, OTHER: ws, QUIET: ws, ALT: alt, EMPTY: alt, LIVE: alt}
        for sid, root in roots.items():
            entries: list[Any] = [InputEntry(role="user", content=f"Write ({sid})")]
            for i, path in enumerate(WROTE.get(sid, [])):
                args = json.dumps({"path": path, "content": "x"})
                entries.append(
                    ToolCallEntry(call_id=f"c{i}", name="write_file", arguments=args)
                )
                done = f"updated {path} (1 bytes)"  # what write_file says
                entries.append(ToolResultEntry(call_id=f"c{i}", output=done))
            entries.append(AssistantTextEntry(content="Done."))
            await store.session.append(sid, entries, run_id=f"run-{sid}")
            await store.upsert(sid, agent="lovia", title=sid, workspace_root=root)

    asyncio.run(write())


if __name__ == "__main__":  # the seeding half, under the server's interpreter
    seed(*sys.argv[2:5])
    sys.exit(0)


import pytest  # noqa: E402  (not needed by the seeding half)

from ._harness import expect, load, new_page, server_python, serving  # noqa: E402


def _git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(repo), *ident, *args], check=True)


def write(root: Path, rel: str, text: str, mtime: float | None = None) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


class Site:
    def __init__(self, url: str, ws: Path, alt: Path) -> None:
        self.url, self.ws, self.alt = url, ws, alt

    def reset(self) -> None:
        """What a test may change on disk, put back."""
        write(self.ws, "report.md", REPORT, 1_700_000_000)
        for extra in (self.ws / "fresh.txt", self.alt / "live.txt"):
            extra.unlink(missing_ok=True)


class _Model(BaseHTTPRequestHandler):
    """An OpenAI-compatible model: asked to write ``live.txt`` it calls
    ``write_file`` once; anything else (the answer after it, a title) is
    "Done."."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:  # the context-window probe
        self._send("application/json", b'{"data": []}')

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        said = json.dumps(body.get("messages", []))
        call = None
        if (
            body.get("tools")
            and "write live.txt" in said
            and '"role": "tool"' not in said
        ):
            args = json.dumps({"path": "live.txt", "content": "live\n"})
            call = {"id": "call_1", "type": "function"}
            call["function"] = {"name": "write_file", "arguments": args}
        if not body.get("stream"):
            message = {"role": "assistant", "content": "Done."}
            choice = {"index": 0, "message": message, "finish_reason": "stop"}
            self._send("application/json", json.dumps({"choices": [choice]}).encode())
            return
        delta = {"tool_calls": [{"index": 0, **call}]} if call else {"content": "Done."}
        finish = "tool_calls" if call else "stop"
        chunks = [
            {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
        ]
        sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        self._send("text/event-stream", sse.encode())

    def _send(self, kind: str, data: bytes) -> None:
        self.send_response(200)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextlib.contextmanager
def _model() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()


@contextlib.contextmanager
def serving_site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    """The workspace, the chats and a server on them (a module's ``site``)."""
    with _model() as model, _site(tmp_path_factory, model) as site:
        yield site


@contextlib.contextmanager
def _site(tmp_path_factory: pytest.TempPathFactory, model: str) -> Iterator[Site]:
    root = tmp_path_factory.mktemp("files-panel")
    home, ws, alt = root / "home", root / "ws", root / "alt"
    for d in (home, ws, alt):
        d.mkdir()
    write(ws, "README.md", "# Project\n")
    write(ws, "report.md", "a\nb\nc\n")
    write(ws, "docs/guide.md", "guide\n")
    write(ws, "docs/api.md", "api\n")
    write(ws, "src/app/core/main.py", "print(1)\n")
    write(ws, "gone.txt", "gone\n")
    for i in range(205):
        write(ws, f"many/f{i:03}.txt", f"{i}\n")
    _git(ws, "init", "-q")
    _git(ws, "add", ".")
    _git(ws, "commit", "-q", "-m", "first")
    (ws / "empty").mkdir()
    (ws / "gone.txt").unlink()
    # CHAT's two files (the newer first), OTHER's one, and the rest.
    write(ws, "report.md", REPORT, 1_700_000_000)
    write(ws, "notes/summary.md", "summary\n", 1_700_000_100)
    write(ws, "docs/guide.md", "guide\nmore\nmore\n")
    write(ws, "README.md", "# Project\nmore\n")
    write(ws, "scratch.txt", "scratch\n")
    write(ws, "drafts/one.txt", "one\n")
    write(ws, "drafts/two.txt", "two\n")
    write(alt, "report.md", "alt report\n")
    write(alt, "docs/only-alt.md", "alt\n")
    stub = {
        "id": "stub",
        "name": "stub",
        "model": "stub",
        "flavor": "openai",
        "base_url": model,
        "api_key": "x",
        "context_window": 128000,
        "vision": "off",
    }
    config = {
        "version": 3,
        "models": [stub],
        "roles": {"chat": "stub", "aux": "stub"},
        "skills": {"dirs": []},
    }
    (home / "config.json").write_text(json.dumps(config))
    subprocess.run(
        [server_python(), __file__, "--seed", str(home), str(ws), str(alt)],
        check=True,
    )

    def command(port: int) -> list[str]:
        return ["-m", "lovia.web", "--port", str(port), "--home", str(home), str(ws)]

    with serving(command, root) as url:
        yield Site(url, ws, alt)


@contextlib.contextmanager
def fresh_page(browser: Any, site: Site, wide: bool = False) -> Iterator[Any]:
    """A page of its own (a test's ``page``), with what the last test changed
    on disk put back. ``wide``: a window wide enough to drag the panel past
    720px, where the list stays beside an open file."""
    site.reset()
    if not wide:
        with new_page(browser) as page:
            yield page
        return
    context = browser.new_context(
        viewport={"width": 1900, "height": 900}, locale="en-US"
    )
    context.set_default_timeout(5000)
    try:
        yield context.new_page()
    finally:
        context.close()


LIST, STAT = "#files-list", "#files-changes-stat"
ROWS = "#files-list .lv-file-row"
CHANGES, BROWSE = "#files-tab-changes", "#files-tab-browse"
OTHERS = "#files-list .lv-files-group-toggle"  # "Other uncommitted changes · n"
# The root of ``ws`` in the tree: folders first.
ROOT = [
    "docs",
    "drafts",
    "empty",
    "many",
    "notes",
    "src",
    "README.md",
    "report.md",
    "scratch.txt",
]
DOCS_OPEN = ROOT[:1] + ["api.md", "guide.md"] + ROOT[1:]


def row(page: Any, path: str) -> Any:
    return page.locator(f'{ROWS}[data-path="{path}"]')


def names(page: Any) -> Any:
    """Each row's name, top to bottom."""
    return page.locator(f"{ROWS} .lv-file-row-name")


def open_panel(page: Any, site: Site, chat: str, tab: str = CHANGES) -> None:
    load(page, f"{site.url}?session={chat}")
    if page.get_attribute("#files-btn", "aria-expanded") != "true":
        page.click("#files-btn")
    if tab == BROWSE:
        page.click(BROWSE)
        # The Changes rows stay until the tree's listing lands: wait for the tree.
        expect(page.locator(f"{LIST} [role=treeitem]").first).to_be_visible()
        return
    expect(page.locator(LIST)).not_to_have_text(re.compile(r"^(Loading…)?$"))


def switch_chat(page: Any, chat: str) -> None:
    page.evaluate("id => window.lovia.openSession(id)", chat)


class LateAnswer:
    """The first request matching ``pattern`` is answered by the server at
    once, but its answer reaches the page only on ``release()``; later ones
    pass. Unlike ``held()``, the late answer is of the world as it was when
    asked: what changes on disk after ``answered()`` is not in it."""

    def __init__(self, page: Any, pattern: str) -> None:
        self.page, self.pattern = page, pattern
        self.route: Any = None  # the request, once intercepted
        self.answer: Any = None  # the server's answer to it, once in
        page.route(pattern, self._intercept, times=1)

    def _intercept(self, route: Any) -> None:
        self.route = route
        self.answer = route.fetch()

    def answered(self, timeout: float = 10.0) -> None:
        """Return once the server has answered. Each wait lets the route run."""
        deadline = time.monotonic() + timeout
        while self.answer is None:
            if time.monotonic() > deadline:
                if self.route is None:
                    raise AssertionError(
                        f"nothing asked for {self.pattern}: the test proves nothing"
                    )
                raise AssertionError(
                    f"{self.pattern} was asked, but the server did not answer"
                )
            self.page.evaluate("() => new Promise(r => setTimeout(r, 20))")

    def release(self) -> None:
        self.answered()
        route, answer = self.route, self.answer
        route.fulfill(response=answer)
        landed = route.request.response()
        assert landed is not None
        landed.finished()
        self.page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => setTimeout(r, 50)))"
        )


@contextlib.contextmanager
def nothing_newer(page: Any, pattern: str) -> Iterator[None]:
    """While inside, no request matching ``pattern`` is answered: a late answer
    drawn over the screen cannot be put right by a newer one before the test
    looks. On leaving, they are."""
    waiting: list[Any] = []

    def stall(route: Any) -> None:
        waiting.append(route)

    page.route(pattern, stall)
    try:
        yield
    finally:
        for route in waiting:
            route.continue_()
        # One that came in since is let go by the unroute itself.
        page.unroute(pattern, stall)
