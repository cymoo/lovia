"""A message sent right after a model pick runs on the model picked, not on
the one before: the chip shows a pick at once, and while the pick's save is
on its way the stream request names it, which the server runs on (saving
nothing). Whatever happens to the save, the chip ends up on the model the
chat is saved on. Leaving, stopping or deleting the chat meanwhile goes as
it does with no pick out.

Both models answer from a stub in this process, saying which model was
asked. Skipped without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterator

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
    """An OpenAI-compatible model that answers "ran on <model>" — slowly to
    a message that says "slow"."""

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
        users = [m for m in body["messages"] if m.get("role") == "user"]
        if users and "slow" in json.dumps(users[-1].get("content")):
            time.sleep(3)
        steps = [({"content": text}, None), ({}, "stop")]
        chunks = [
            {"choices": [{"index": 0, "delta": delta, "finish_reason": end}]}
            for delta, end in steps
        ]
        sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        try:
            self._write("text/event-stream", sse.encode())
        except (BrokenPipeError, ConnectionResetError):
            pass  # a stopped run hung up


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


def hold_saves(page: Any, chat: str) -> list[Any]:
    """Hold the chat's PATCHes (its pick's save) and nothing else."""
    saves: list[Any] = []
    page.route(
        f"**/api/sessions/{chat}",
        lambda route: (
            saves.append(route)
            if route.request.method == "PATCH"
            else route.continue_()
        ),
    )
    return saves


def runs(page: Any, url: str, chat: str) -> list[str]:
    """The chat's runs' statuses, newest first."""
    got = page.request.get(f"{url}api/runs/history?session_id={chat}").json()
    return [r["status"] for r in got]


def eventually(check: Callable[[], bool], what: str) -> None:
    for _ in range(50):
        if check():
            return
        time.sleep(0.1)
    pytest.fail(what)


def test_a_message_sent_right_after_a_pick_runs_on_it(page: Any, url: str) -> None:
    chat = open_chat(page, url)
    release = held(page, f"**/api/sessions/{chat}")
    pick(page, "Beta")
    expect(page.locator(CHIP)).to_have_text("Beta")  # at once
    send(page, "which model?")
    answered(page, "ran on beta-1")  # its save still held
    release()
    expect(page.locator(CHIP)).to_have_text("Beta")
    toast = page.locator(".lv-toast", has_text="Beta")
    expect(toast).to_contain_text("Switched to Beta")
    expect(toast).not_to_contain_text("old model")  # the reply ran on Beta
    load(page, f"{url}?session={chat}")  # from the server, not from the page
    expect(page.locator(CHIP)).to_have_text("Beta")


def test_quick_picks_then_a_message_end_on_the_last_pick(page: Any, url: str) -> None:
    chat = open_chat(page, url)
    sent: list[Any] = []
    page.on(
        "request",
        lambda r: sent.append(r.post_data_json) if r.method == "PATCH" else None,
    )
    release = held(page, f"**/api/sessions/{chat}")
    for name in ("Beta", "Alpha", "Beta"):
        pick(page, name)
    send(page, "which model?")
    answered(page, "ran on beta-1")
    with page.expect_response(lambda r: r.request.method == "PATCH" and len(sent) == 3):
        release()
    assert [body["model"] for body in sent] == ["beta", None, "beta"]
    expect(page.locator(CHIP)).to_have_text("Beta")
    load(page, f"{url}?session={chat}")
    expect(page.locator(CHIP)).to_have_text("Beta")


def test_a_tab_that_did_not_hear_of_a_pick_sends_on_it(
    page: Any,
    browser: Any,  # noqa: F811  (the fixture)
    url: str,
) -> None:
    chat = open_chat(page, url)
    with new_page(browser) as other:
        load(other, f"{url}?session={chat}")
        expect(other.locator(CHIP)).to_have_text("Alpha")
        pick(page, "Beta")
        expect(page.locator(".lv-toast", has_text="Switched to Beta")).to_be_visible()
        expect(other.locator(CHIP)).to_have_text("Alpha")  # not told
        send(other, "from the other tab")
        answered(other, "ran on beta-1")
    load(page, f"{url}?session={chat}")
    expect(page.locator(CHIP)).to_have_text("Beta")  # still saved


def test_a_pick_whose_save_fails_after_a_message_goes_back(page: Any, url: str) -> None:
    chat = open_chat(page, url)
    saves = hold_saves(page, chat)
    pick(page, "Beta")
    send(page, "which model?")
    answered(page, "ran on beta-1")
    saves[0].abort()
    expect(page.locator(".lv-toast.lv-toast-error")).to_be_visible()
    # The message ran on Beta and saved nothing: the chat is still on Alpha.
    expect(page.locator(CHIP)).to_have_text("Alpha")
    send(page, "and now?")
    answered(page, "ran on alpha-1")


def test_a_pick_whose_save_fails_goes_back(page: Any, url: str) -> None:
    chat = open_chat(page, url)
    saves = hold_saves(page, chat)
    pick(page, "Beta")
    expect(page.locator(CHIP)).to_have_text("Beta")
    saves[0].abort()
    expect(page.locator(".lv-toast.lv-toast-error")).to_be_visible()
    expect(page.locator(CHIP)).to_have_text("Alpha")
    send(page, "and now?")
    answered(page, "ran on alpha-1")


def test_leaving_mid_reply_while_a_pick_is_held(page: Any, url: str) -> None:
    chat = open_chat(page, url)
    release = held(page, f"**/api/sessions/{chat}")
    pick(page, "Beta")
    send(page, "slow, then left")
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
    page.evaluate("() => window.lovia.newChat()")
    release()
    eventually(
        lambda: runs(page, url, chat) == ["completed", "completed"],
        "the reply left behind did not finish",
    )
    page.evaluate("id => window.lovia.openSession(id)", chat)
    answered(page, "ran on beta-1")
    expect(page.locator(CHIP)).to_have_text("Beta")


def test_stopping_while_a_pick_is_held(page: Any, url: str) -> None:
    chat = open_chat(page, url)
    streams: list[str] = []
    page.on(
        "request",
        lambda r: streams.append(r.url) if "/api/chat/stream" in r.url else None,
    )
    saves = hold_saves(page, chat)
    pick(page, "Beta")
    send(page, "slow, then stopped")
    page.locator("#stop").click()
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "false")
    eventually(
        lambda: runs(page, url, chat)[0] == "cancelled", "the stop did not stop it"
    )
    saves[0].continue_()
    expect(page.locator(".lv-toast", has_text="Switched to Beta")).to_be_visible()
    assert len(streams) == 1  # nothing started after the stop
    assert runs(page, url, chat) == ["cancelled", "completed"]


def test_deleting_while_a_pick_is_held(page: Any, url: str) -> None:
    chat = open_chat(page, url)
    saves = hold_saves(page, chat)
    pick(page, "Beta")
    send(page, "which model?")
    answered(page, "ran on beta-1")
    assert page.request.delete(f"{url}api/sessions/{chat}").ok
    saves[0].continue_()
    expect(page.locator(".lv-toast.lv-toast-error")).to_be_visible()
    gone = page.request.get(f"{url}api/sessions/{chat}").json()
    assert gone["exists"] is False  # not made again
    assert all(s["id"] != chat for s in page.request.get(f"{url}api/sessions").json())
