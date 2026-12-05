"""What ``test_toasts.py``, ``test_toasts_fixes.py``, ``test_project_mcp_note.py``
and ``test_compaction_card.py`` share: a model stub in this process that a
test scripts call by call and that writes a context summary when asked for
one, a ``lovia web`` on it (``_chat_widgets_site.serving_site``), the page's
toast module, and a project's ``.mcp.json``.

The model stub is OpenAI-compatible. A run's call (a request that offers
tools) takes the next :class:`Step` of :attr:`Model.steps` ("Done." when
none is left); a summary call (the compaction's, whose system prompt names
the summary's sections) is answered with :data:`SUMMARY`; anything else is
a title.
"""

from __future__ import annotations

import base64
import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator, Optional

import pytest

from ._harness import expect

# The headings lovia's summarizer asks for (lovia/context/prompts.py); a
# summary without them is asked for again.
SECTIONS = (
    "## Session intent",
    "## Current state",
    "## Key facts & decisions",
    "## Artifacts",
    "## Constraints & preferences",
    "## Next steps",
)
SUMMARY = "\n".join(f"{h}\nWe talked about the build." for h in SECTIONS)
# What an OpenAI-compatible endpoint says to a prompt over its window.
OVERFLOW = (
    "This model's maximum context length is 8000 tokens. However, your"
    " messages resulted in 9000 tokens. Please reduce the length of the messages."
)


@dataclass
class Step:
    """One run call: ``text`` streamed with ``usage`` (prompt, completion),
    or a plan update (``todos``), or refused with ``status`` and ``error``
    (and ``code``); held until ``gate`` is set, when one is given."""

    text: str = "Done."
    status: int = 200
    error: str = ""
    code: Optional[str] = None
    gate: Optional[threading.Event] = None
    usage: tuple = (1200, 30)
    todos: Optional[list] = None


@dataclass
class Model:
    steps: list = field(default_factory=list)
    calls: list = field(default_factory=list)  # each run call's request body
    summaries: int = 0  # summary calls answered
    url: str = ""
    server: Any = None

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
                    stream = bool(body.get("stream"))
                    if not body.get("tools"):
                        system = json.dumps(body.get("messages", [])[:1])
                        if SECTIONS[0] in system:
                            model.summaries += 1
                            self._answer(SUMMARY, stream)
                        else:
                            self._answer("A title", stream)
                        return
                    model.calls.append(body)
                    step = model.steps.pop(0) if model.steps else Step()
                    if step.gate is not None:
                        step.gate.wait(30)
                    if step.status != 200:
                        err = {"message": step.error, "type": "invalid_request_error"}
                        if step.code:
                            err["code"] = step.code
                        data = json.dumps({"error": err}).encode()
                        self._write("application/json", data, step.status)
                        return
                    self._answer(
                        step.text, True, step.usage, step.todos, len(model.calls)
                    )
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the run was stopped meanwhile

            def _answer(
                self,
                text: str,
                stream: bool,
                usage: tuple = (1200, 30),
                todos: Optional[list] = None,
                n: int = 0,
            ) -> None:
                if not stream:
                    msg = {"role": "assistant", "content": text}
                    choice = {"index": 0, "message": msg, "finish_reason": "stop"}
                    data = json.dumps({"choices": [choice]}).encode()
                    self._write("application/json", data)
                    return
                deltas: Any = (({"content": text}, None), ({}, "stop"))
                if todos is not None:
                    call = {
                        "index": 0,
                        "id": f"call_{n}",
                        "type": "function",
                        "function": {
                            "name": "todo_write",
                            "arguments": json.dumps({"todos": todos}),
                        },
                    }
                    deltas = (({"tool_calls": [call]}, None), ({}, "tool_calls"))
                chunks = [
                    {"choices": [{"index": 0, "delta": d, "finish_reason": end}]}
                    for d, end in deltas
                ]
                prompt, completion = usage
                chunks.append(
                    {
                        "choices": [],
                        "usage": {
                            "prompt_tokens": prompt,
                            "completion_tokens": completion,
                            "total_tokens": prompt + completion,
                        },
                    }
                )
                sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
                self._write("text/event-stream", (sse + "data: [DONE]\n\n").encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reset(self) -> None:
        """Let every held call go (a failed test may leave one waiting), and
        forget the script."""
        for s in self.steps:
            if s.gate is not None:
                s.gate.set()
        self.steps.clear()
        self.calls.clear()
        self.summaries = 0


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
    model.reset()  # no run outlives its test


# ---- toasts -------------------------------------------------------------------

TOASTS = "#toast-container .lv-toast"


def toast(page: Any, message: str, **opts: Any) -> None:
    """Call the page's own ``toast()`` (the instance the page imported:
    the same URL main.js resolves ``./ui/toast.js`` to). An ``action`` is
    given as its label: running it counts into ``window.__ran``."""
    page.evaluate(
        """async ([message, opts]) => {
            const main = document.querySelector('script[type=module][src*="js/main.js"]');
            const { toast } = await import(new URL('ui/toast.js', main.src).href);
            if (opts.action) {
                const label = opts.action;
                window.__ran = window.__ran || [];
                opts.action = { label, run: () => window.__ran.push(label) };
            }
            toast(message, opts);
        }""",
        [message, opts],
    )


def toasts(page: Any) -> Any:
    return page.locator(TOASTS)


def painted_on_top(page: Any, notice: Any) -> None:
    """Expect ``notice`` drawn over everything: a pixel of its pill, on
    screen, is its own background — not dimmed by a dialog's backdrop."""
    expect(notice).to_have_css("opacity", "1")  # faded in
    # The dialog and its backdrop faded in too.
    page.evaluate(
        """() => Promise.all(document.getAnimations()
            .filter(a => a.effect?.getComputedTiming().endTime !== Infinity)
            .map(a => a.finished.catch(() => {})))"""
    )
    box = notice.bounding_box()
    clip = {
        "x": box["x"] + 4,
        "y": box["y"] + 4,
        "width": box["width"] - 8,
        "height": box["height"] - 8,
    }
    png = base64.b64encode(page.screenshot(clip=clip)).decode()
    # Under a backdrop the pill is blurred and tinted: its light text on
    # dark loses its contrast. Drawn on top, both ends are there.
    darkest, lightest = page.evaluate(
        """async (png) => {
            const bitmap = await createImageBitmap(
                await (await fetch('data:image/png;base64,' + png)).blob());
            const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
            const ctx = canvas.getContext('2d');
            ctx.drawImage(bitmap, 0, 0);
            const px = ctx.getImageData(0, 0, bitmap.width, bitmap.height).data;
            let lo = 255, hi = 0;
            for (let i = 0; i < px.length; i += 4) {
                const v = (px[i] + px[i + 1] + px[i + 2]) / 3;
                lo = Math.min(lo, v);
                hi = Math.max(hi, v);
            }
            return [lo, hi];
        }""",
        png,
    )
    assert darkest < 60 and lightest > 220, (darkest, lightest)


# ---- a project's .mcp.json ----------------------------------------------------


def mcp_file(directory: str, servers: Optional[dict[str, Any]]) -> None:
    """Write ``directory``'s ``.mcp.json`` naming ``servers`` (None: no file)."""
    path = Path(directory) / ".mcp.json"
    if servers is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(json.dumps({"mcpServers": servers}))
