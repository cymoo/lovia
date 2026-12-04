"""What the ``test_chat_core_*.py`` tests share: a model stub in this process
that streams a reply in pieces a test can hold between, or fails a call; a
``lovia web`` on it (``_chat_widgets_site.serving_site``); a way to hold the
page's run stream request, and to cut or pause the stream once open.

The model stub is OpenAI-compatible. A run's call (a request that offers
tools) takes the next :class:`Step` of its chat's lane: the key a test
scripted with :meth:`Model.script`, found in the chat's first message, so a
run left over from another test (the server outlives each one) never takes
a step meant for this one. A lane with no step left says "Done.". Anything
else is answered at once: follow-up questions when asked for them, else a
title.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterator, Optional

import pytest

from ._harness import expect

FOLLOWUPS = ("What comes next?", "Show me an example")


@dataclass
class Step:
    """One model call of a run: ``parts`` streamed in order — a string is a
    piece of the reply, an Event is waited on before the rest — else
    ``text`` in one piece; a ``status`` other than 200 fails the call with
    ``error``. Held whole until ``gate`` is set, when one is given."""

    text: str = "Done."
    parts: Optional[list] = None
    status: int = 200
    error: str = "Incorrect API key provided"
    gate: Optional[threading.Event] = None


def hold() -> threading.Event:
    return threading.Event()


@dataclass
class Model:
    lanes: dict = field(default_factory=dict)  # key → [Step]
    bodies: list = field(default_factory=list)  # (lane, body) per run call
    gates: list = field(default_factory=list)  # every Event a call waits on
    url: str = ""
    server: Any = None

    def script(self, key: str, *steps: Step) -> None:
        """The steps the chat whose first message holds ``key`` takes."""
        self.lanes[key] = list(steps)
        for s in steps:
            self.gates += [s.gate] if s.gate else []
            self.gates += [p for p in s.parts or [] if isinstance(p, threading.Event)]

    def calls(self, key: str) -> list:
        """The request bodies of ``key``'s run calls so far."""
        return [body for lane, body in self.bodies if lane == key]

    def lane_of(self, body: dict) -> Optional[str]:
        users = [m for m in body.get("messages", []) if m.get("role") == "user"]
        first = json.dumps(users[0].get("content")) if users else ""
        return next((k for k in self.lanes if k in first), None)

    def start(self) -> None:
        model = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def _write(self, kind: str, data: bytes, status: int = 200) -> None:
                self.send_response(status)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._write("application/json", b'{"data": []}')

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers["content-length"]))
                try:
                    body = json.loads(raw)
                    asked = json.dumps(body.get("messages"))
                    if "one question per line" in asked:  # follow-ups
                        self._answer("\n".join(FOLLOWUPS), bool(body.get("stream")))
                        return
                    if "word title" in asked or not body.get("tools"):  # a title
                        self._answer("A title", bool(body.get("stream")))
                        return
                    lane = model.lane_of(body)
                    model.bodies.append((lane, body))
                    steps = model.lanes.get(lane) if lane else None
                    step = steps.pop(0) if steps else Step()
                    if step.gate is not None:
                        step.gate.wait(30)
                    self._stream(step)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the run was stopped meanwhile

            def _answer(self, text: str, stream: bool) -> None:
                if stream:
                    self._stream(Step(text=text))
                    return
                msg = {"role": "assistant", "content": text}
                choice = {"index": 0, "message": msg, "finish_reason": "stop"}
                self._write(
                    "application/json", json.dumps({"choices": [choice]}).encode()
                )

            def _chunk(self, delta: dict, end: Optional[str] = None) -> None:
                c = {"choices": [{"index": 0, "delta": delta, "finish_reason": end}]}
                self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
                self.wfile.flush()

            def _stream(self, step: Step) -> None:
                if step.status != 200:
                    err = {"error": {"message": step.error, "type": "error"}}
                    self._write(
                        "application/json", json.dumps(err).encode(), step.status
                    )
                    return
                # No length: the body ends when the connection closes, so
                # each piece reaches the server as it is written.
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()
                for part in step.parts or [step.text]:
                    if isinstance(part, threading.Event):
                        part.wait(30)
                    else:
                        self._chunk({"content": part})
                self._chunk({}, "stop")
                usage = {
                    "prompt_tokens": 1200,
                    "completion_tokens": 30,
                    "total_tokens": 1230,
                }
                self.wfile.write(
                    f"data: {json.dumps({'choices': [], 'usage': usage})}\n\n".encode()
                )
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reset(self) -> None:
        """Let every held call go (a failed test may leave one waiting), and
        forget the script."""
        for gate in self.gates:
            gate.set()
        self.gates.clear()
        self.lanes.clear()
        self.bodies.clear()


@pytest.fixture(scope="module")
def model() -> Iterator[Model]:
    m = Model()
    m.start()
    yield m
    m.reset()
    m.server.shutdown()


@pytest.fixture(autouse=True)
def fresh_model(model: Model) -> Iterator[None]:
    model.reset()
    yield
    model.reset()  # no held call outlives its test


# Wraps the page's fetch of a run's stream (a send's or a reattach's) so a
# test can end it cleanly, the way a proxy's idle timeout does — the page
# reads an end with no `done`, while the server only sees its client leave
# (the run goes on) — or hold what arrives on it while the server goes on.
WRAPPED = """(() => {
    const real = window.fetch.bind(window);
    const open = new Set();
    let paused = null;
    let resume = null;
    window.__cut = () => {
        for (const s of [...open]) s.cut();
    };
    window.__pause = () => {
        if (!paused) paused = new Promise((r) => { resume = r; });
    };
    window.__resume = () => {
        const go = resume;
        paused = resume = null;
        if (go) go();
    };
    window.__open = () => open.size;
    window.fetch = async (input, init) => {
        const url = typeof input === 'string' ? input : input.url;
        const res = await real(input, init);
        if (!/\\/api\\/chat\\/(stream|reconnect)/.test(url) || !res.body) return res;
        const reader = res.body.getReader();
        let ctrl = null;
        const s = {
            cut() {
                open.delete(s);
                try { ctrl.close(); } catch {}
                reader.cancel().catch(() => {});
            },
        };
        open.add(s);
        const body = new ReadableStream({
            start(c) { ctrl = c; },
            async pull(c) {
                let step;
                try {
                    step = await reader.read();
                } catch (err) {
                    open.delete(s);
                    try { c.error(err); } catch {}
                    return;
                }
                if (paused) await paused;
                if (!open.has(s)) return;  // cut meanwhile
                if (step.done) {
                    open.delete(s);
                    try { c.close(); } catch {}
                    return;
                }
                try { c.enqueue(step.value); } catch {}
            },
            cancel() {
                open.delete(s);
                reader.cancel().catch(() => {});
            },
        });
        return new Response(body, { status: res.status, headers: res.headers });
    };
})()"""


class HeldStream:
    """The page's next run stream request (``/api/chat/stream``), held until
    :meth:`release`: the server admits the run only then.

    Unlike ``held()`` the release waits for the answer's head, not its end:
    a run stream ends when its run does."""

    def __init__(self, page: Any) -> None:
        self.page = page
        self.waiting: list = []
        page.route("**/api/chat/stream", lambda route: self.waiting.append(route))

    def caught(self) -> None:
        """Wait (10s at most) until the request is held here."""
        deadline = time.monotonic() + 10
        while not self.waiting:
            assert time.monotonic() < deadline, "no run stream was asked for"
            # A frame's round trip, during which the route callback runs.
            self.page.evaluate("() => new Promise(requestAnimationFrame)")

    def release(self) -> None:
        self.caught()
        with self.page.expect_response("**/api/chat/stream"):
            for route in self.waiting:
                route.continue_()
        self.page.unroute("**/api/chat/stream")


def run_status(page: Any, chat_id: str) -> str:
    """How the chat's last run ended, once its record says (waited for)."""
    handle = page.wait_for_function(
        """(id) => {
            const req = new XMLHttpRequest();  // synchronous: one answer a poll
            req.open('GET', `api/runs/history?session_id=${id}`, false);
            req.send();
            const [last] = JSON.parse(req.responseText);
            return last && last.status !== 'running' ? last.status : null;
        }""",
        arg=chat_id,
        polling=100,
    )
    return str(handle.json_value())


def wrap_streams(page: Any) -> None:
    """Make every run stream the page opens one a test can cut (:func:`cut`)
    or pause (:func:`pause`). Call before loading the page."""
    page.add_init_script(WRAPPED)


def cut(page: Any) -> None:
    """End the page's open run streams as a dropped connection does."""
    page.wait_for_function("() => window.__open() > 0")
    page.evaluate("() => window.__cut()")


def pause(page: Any) -> Callable[[], None]:
    """Hold what the page's run streams bring until the returned function is
    called: the server goes on, the page hears it late."""
    page.evaluate("() => window.__pause()")
    return lambda: page.evaluate("() => window.__resume()")


TRANSCRIPT = "#transcript"
USERS = "#transcript .lv-turn.lv-user"
REPLIES = "#transcript .lv-turn.lv-assistant"


def users(page: Any) -> Any:
    return page.locator(USERS)


def replies(page: Any) -> Any:
    return page.locator(REPLIES)


def busy(page: Any) -> None:
    """Expect the transcript to say a run is going."""
    expect(page.locator(TRANSCRIPT)).to_have_attribute("aria-busy", "true")


def stop_button(page: Any) -> Any:
    return page.locator("#stop")


def nothing_spins(page: Any) -> None:
    """Expect no run on screen: nothing busy, streaming or waiting."""
    expect(page.locator(TRANSCRIPT)).not_to_have_attribute("aria-busy", "true")
    expect(stop_button(page)).to_be_hidden()
    expect(page.locator("#transcript .lv-turn.lv-streaming")).to_have_count(0)
    expect(page.locator("#awaiting-model")).to_have_count(0)
