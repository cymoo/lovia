"""What ``test_chat_core_reasoning.py`` needs: a model stub in this process
that streams reasoning (``reasoning_content`` deltas, as DeepSeek-style
OpenAI-compatible endpoints do) before its reply, and can hold between the
pieces while a test looks.

A run's call (a request that offers tools) takes the next script of
:attr:`Model.steps`: each a list of ``("reasoning", text)``,
``("content", text)``, ``("tool", name, args)`` (the call ends the step)
or an Event waited on before the rest. With none
left it says "Done."; anything else (a title) is answered at once.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator

import pytest


@dataclass
class Model:
    steps: list = field(default_factory=list)
    gates: list = field(default_factory=list)
    calls: int = 0  # tool calls made, for their ids
    url: str = ""
    server: Any = None

    def script(self, *steps: list) -> None:
        self.steps = list(steps)
        for step in steps:
            self.gates += [p for p in step if isinstance(p, threading.Event)]

    def start(self) -> None:
        model = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                data = b'{"data": []}'
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers["content-length"]))
                try:
                    body = json.loads(raw)
                    if not body.get("tools"):  # a title: not a run's call
                        step: list = [("content", "A title")]
                    else:
                        step = model.steps.pop(0) if model.steps else []
                        step = step or [("content", "Done.")]
                    self._stream(step)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the run was stopped meanwhile

            def _chunk(self, delta: dict, end: Any = None) -> None:
                c = {"choices": [{"index": 0, "delta": delta, "finish_reason": end}]}
                self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
                self.wfile.flush()

            def _stream(self, step: list) -> None:
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()
                end = "stop"
                for part in step:
                    if isinstance(part, threading.Event):
                        part.wait(30)
                    elif part[0] == "tool":
                        _, name, args = part
                        model.calls += 1
                        call = {
                            "index": 0,
                            "id": f"call_{model.calls}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                        self._chunk({"tool_calls": [call]})
                        end = "tool_calls"
                    else:
                        kind, text = part
                        key = "reasoning_content" if kind == "reasoning" else "content"
                        self._chunk({key: text})
                self._chunk({}, end)
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reset(self) -> None:
        """Let every held call go, and forget the script."""
        for gate in self.gates:
            gate.set()
        self.gates.clear()
        self.steps.clear()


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
