"""A message sent while the chat's model pick is still on its way runs on the
model picked, not on the one before: the run reads the chat's saved model as
it starts, so the send waits for the pick's answer. A pick that fails leaves
the model the chip shows, and the message runs on that.

Both models answer from a stub in this process, saying which model was
asked. Skipped without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
    new_page,
    serving,
)
from .test_model_picker import CHIP, _model, pick

pytestmark = pytest.mark.browser
REPLY = "#transcript .lv-turn.lv-assistant .lv-body"


class _Stub(BaseHTTPRequestHandler):
    """An OpenAI-compatible model that answers "ran on <model>"."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args: Any) -> None:
        pass

    def _write(self, kind: str, data: bytes) -> None:
        self.send_response(200)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._write("application/json", b'{"data": []}')

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        text = f"ran on {body.get('model')}"
        if not body.get("stream"):
            message = {"role": "assistant", "content": text}
            choice = {"index": 0, "message": message, "finish_reason": "stop"}
            self._write("application/json", json.dumps({"choices": [choice]}).encode())
            return
        steps = [({"content": text}, None), ({}, "stop")]
        chunks = [
            {"choices": [{"index": 0, "delta": delta, "finish_reason": end}]}
            for delta, end in steps
        ]
        sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        self._write("text/event-stream", sse.encode())


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    stub = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{stub.server_address[1]}/v1"
    root = tmp_path_factory.mktemp("send-waits-for-pick")
    home, ws = root / "home", root / "ws"
    home.mkdir()
    ws.mkdir()
    config = {
        "version": 3,
        "models": [{**_model(name), "base_url": base} for name in ("alpha", "beta")],
        "roles": {"chat": "alpha", "aux": "alpha"},
        "skills": {"dirs": []},
    }
    (home / "config.json").write_text(json.dumps(config))

    def command(port: int) -> list[str]:
        return ["-m", "lovia.web", "--port", str(port), "--home", str(home), str(ws)]

    try:
        with serving(command, root) as served:
            yield served
    finally:
        stub.shutdown()


@pytest.fixture
def page(browser: Any, url: str) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        yield fresh


def send(page: Any, text: str) -> None:
    page.fill("#prompt", text)
    page.keyboard.press("Enter")


def answered(page: Any, reply: str) -> None:
    expect(page.locator(REPLY).last).to_have_text(reply)
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "false")


def open_chat(page: Any, url: str) -> str:
    """A chat of its own on the server, on the default model; its id."""
    load(page, url)
    send(page, "hello")
    answered(page, "ran on alpha-1")
    return str(page.evaluate("() => window.lovia.state.sessionId"))


def test_a_send_waits_for_the_pick_before_it(page: Any, url: str) -> None:
    chat = open_chat(page, url)
    streams: list[str] = []
    page.on(
        "request",
        lambda r: streams.append(r.url) if "/api/chat/stream" in r.url else None,
    )
    release = held(page, f"**/api/sessions/{chat}")
    pick(page, "Beta")
    send(page, "which model?")
    # A round trip to the server: a stream request sent at Enter is out by now.
    page.evaluate("() => fetch('api/info').then(r => r.text())")
    assert streams == []  # it would run on the model from before
    release()
    answered(page, "ran on beta-1")
    expect(page.locator(CHIP)).to_have_text("Beta")
    assert len(streams) == 1


def test_a_send_left_during_the_wait_still_runs_in_its_chat(
    page: Any, url: str
) -> None:
    chat = open_chat(page, url)
    release = held(page, f"**/api/sessions/{chat}")
    pick(page, "Beta")
    send(page, "sent, then left")
    page.evaluate("() => window.lovia.newChat()")
    release()
    # Its run over first: one that ends while the chat opens is another race.
    for _ in range(50):
        runs = page.request.get(f"{url}api/runs/history?session_id={chat}").json()
        if [r["status"] for r in runs] == ["completed", "completed"]:
            break
        page.wait_for_timeout(100)
    else:
        pytest.fail(f"the message sent while leaving did not run: {runs}")
    page.evaluate("id => window.lovia.openSession(id)", chat)
    expect(page.locator("#transcript .lv-turn.lv-user .lv-body").last).to_have_text(
        "sent, then left"
    )
    answered(page, "ran on beta-1")


def test_a_failed_pick_sends_on_the_model_the_chip_shows(page: Any, url: str) -> None:
    chat = open_chat(page, url)
    patches: list[Any] = []
    page.route(
        f"**/api/sessions/{chat}",
        lambda route: (
            patches.append(route)
            if route.request.method == "PATCH"
            else route.continue_()
        ),
    )
    pick(page, "Beta")
    send(page, "and now?")
    expect(page.locator(CHIP)).to_have_text("Alpha")
    assert len(patches) == 1
    patches[0].abort()
    expect(page.locator(".lv-toast.lv-toast-error")).to_be_visible()
    answered(page, "ran on alpha-1")
    expect(page.locator(CHIP)).to_have_text("Alpha")
