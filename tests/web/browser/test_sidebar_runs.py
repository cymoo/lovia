"""The chat sidebar while runs go on: the mark on a chat whose run is going,
stopping it from the row's menu, and the notice of a run that finished
somewhere else or while no page was open.

The model is a stub in this process whose streamed replies wait until a test
lets them go, so a run stays running exactly as long as a test needs.
Runs are started by another client (``POST /api/chat``), as another tab or a
schedule would. Skipped without ``playwright``.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator

import pytest

from ._harness import (
    AUTH,
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)
from .test_sidebar import (
    EVENTS_OPEN,
    Site,
    chat,
    events_open,
    group,
    open_app,
    row,
    row_menu,
    serving_site,
)

pytestmark = pytest.mark.browser
RUNNING = re.compile(r"\blv-running\b")


class Model:
    """An OpenAI-compatible endpoint: a streamed reply says "Done." once
    ``gate`` is set; anything else (a title) is answered now."""

    def __init__(self) -> None:
        self.gate = threading.Event()
        gate = self.gate

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                try:
                    if body.get("stream"):
                        gate.wait(30)
                        self._stream()
                    else:
                        self._json()
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the run was stopped meanwhile

            def _json(self) -> None:
                data = json.dumps(
                    {
                        "id": "stub",
                        "object": "chat.completion",
                        "model": "stub",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "Done."},
                                "finish_reason": "stop",
                            }
                        ],
                    }
                ).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _stream(self) -> None:
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()
                for delta, finish in (({"content": "Done."}, None), ({}, "stop")):
                    chunk = {
                        "id": "stub",
                        "object": "chat.completion.chunk",
                        "model": "stub",
                        "choices": [
                            {"index": 0, "delta": delta, "finish_reason": finish}
                        ],
                    }
                    self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture(scope="module")
def model() -> Iterator[Model]:
    m = Model()
    yield m
    m.gate.set()
    m.server.shutdown()


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:
    with serving_site(tmp_path_factory.mktemp("sidebar-runs"), model.url) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        yield fresh


@pytest.fixture(autouse=True)
def held_model(model: Model) -> Iterator[None]:
    model.gate.clear()
    yield
    model.gate.set()  # no run outlives its test


class Sent:
    """A message another client sent with ``POST /api/chat``, which answers
    once its run is over."""

    def __init__(self, site: Site, chat_id: str) -> None:
        self.status = 0
        self.body: Any = None
        body = json.dumps({"message": "Go on", "session_id": chat_id}).encode()
        self._req = urllib.request.Request(
            site.url + "api/chat",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json", **AUTH},
        )
        self._thread = threading.Thread(target=self._send, daemon=True)
        self._thread.start()

    def _send(self) -> None:
        try:
            with urllib.request.urlopen(self._req, timeout=30) as res:
                self.status, raw = res.status, res.read()
        except urllib.error.HTTPError as err:
            self.status, raw = err.code, err.read()
        self.body = json.loads(raw or b"null")

    def answer(self) -> tuple[int, Any]:
        """The answer, once the run is over (the model let go first)."""
        self._thread.join(20)
        assert not self._thread.is_alive(), "POST /api/chat did not answer"
        return self.status, self.body


def start_run(site: Site, chat_id: str) -> Sent:
    """Send a message to ``chat_id`` as another client does; the reply comes
    once the model is let go."""
    return Sent(site, chat_id)


def test_a_run_elsewhere_marks_its_row_until_it_finishes(
    page: Any, site: Site, model: Model
) -> None:
    ids = site.chats(chat("Working"), chat("Watching"))
    open_app(page, site, ids["Watching"])
    events_open(page)
    sent = start_run(site, ids["Working"])
    expect(row(page, "Working")).to_have_class(RUNNING)
    expect(row(page, "Watching")).not_to_have_class(RUNNING)
    model.gate.set()
    assert sent.answer()[0] == 200
    expect(row(page, "Working")).not_to_have_class(RUNNING)
    expect(page.locator(".lv-toast")).to_contain_text("Finished: Working")
    expect(page.locator("#chat-title")).to_have_text("Watching")


def test_a_folded_group_says_a_run_goes_on_inside(
    page: Any, site: Site, model: Model
) -> None:
    ids = site.chats(chat("Busy inside", where="other"), chat("Open", where="ws"))
    open_app(page, site, ids["Open"])
    events_open(page)
    group(page, "other").locator(".lv-ws-group-toggle").click()
    head = group(page, "other").locator(".lv-ws-group-head")
    expect(head).not_to_have_class(RUNNING)
    sent = start_run(site, ids["Busy inside"])
    expect(head).to_have_class(RUNNING)
    model.gate.set()
    assert sent.answer()[0] == 200
    expect(head).not_to_have_class(RUNNING)


def test_a_running_chat_can_be_stopped_from_its_row(
    page: Any, site: Site, model: Model
) -> None:
    ids = site.chats(chat("Runaway"), chat("Open"))
    open_app(page, site, ids["Open"])
    events_open(page)
    sent = start_run(site, ids["Runaway"])
    expect(row(page, "Runaway")).to_have_class(RUNNING)
    menu = row_menu(page, "Runaway")
    expect(menu.get_by_role("menuitem").first).to_have_text("Stop run")
    menu.get_by_role("menuitem", name="Stop run").click()
    expect(page.locator(".lv-toast")).to_contain_text("Run stopped")
    expect(row(page, "Runaway")).not_to_have_class(RUNNING)
    # A stop is cooperative: the model's reply in flight is let go to end.
    model.gate.set()
    status, body = sent.answer()
    assert (status, body["detail"]["code"]) == (409, "run_cancelled")
    row_menu(page, "Runaway")
    expect(page.get_by_role("menuitem", name="Stop run")).to_have_count(0)


def test_a_run_that_finished_while_no_page_was_open_is_told_on_return(
    page: Any, site: Site, model: Model
) -> None:
    ids = site.chats(chat("Ran overnight"))
    open_app(page, site)  # this browser has now seen every result so far
    page.goto("about:blank")
    model.gate.set()
    assert start_run(site, ids["Ran overnight"]).answer()[0] == 200
    open_app(page, site)
    toast = page.locator(".lv-toast")
    expect(toast).to_contain_text("While you were away — finished: Ran overnight")
