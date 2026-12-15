"""What the ``test_approvals_*.py`` tests share: a model stub in this process
whose turns a test scripts (text, or tool calls that ask for approval), a
``lovia web`` on it in the "coding" permission mode, and a way to make its
unanswered cards suspend in a second instead of a minute.

The model stub is OpenAI-compatible. A run's call (a request that offers
tools) takes the next :class:`Turn` of its lane: ``"main"``, unless the
run's first user message names another lane (a subagent task's prompt), so
a chat and its task are scripted apart. A lane with no turn left says
"Done."; anything else (a title) is answered at once.

    python _approvals_site.py --serve SUSPEND_AFTER REVIEWER ARGS…   (the server)

``REVIEWER``, a directory (``0``: none), gives the assistant an
``approval_handler`` that approves a call whose arguments say "reviewed" and
leaves the rest to the card. One that says "held" is approved only once the
test lets it: the reviewer writes ``reviewing`` in that directory and waits
for ``open`` there (see :func:`hold_review`).
"""

from __future__ import annotations

import json
import sys

if __name__ == "__main__":  # the server, under the server's interpreter
    import lovia.web.__main__ as cli
    import lovia.web.default

    lovia.web.default.SUSPEND_AFTER = float(sys.argv[2])
    if sys.argv[3] != "0":
        import asyncio
        from pathlib import Path

        gate = Path(sys.argv[3])
        built = cli.default_app

        async def review(request, ctx):  # type: ignore[no-untyped-def]
            if "held" in request.call.arguments:
                (gate / "reviewing").touch()
                for _ in range(1500):  # 30 s, then the card asks
                    if (gate / "open").exists():
                        (gate / "open").unlink()
                        return "allow"
                    await asyncio.sleep(0.02)
                return "ask"
            return "allow" if "reviewed" in request.call.arguments else "ask"

        def reviewed(**kw):  # type: ignore[no-untyped-def]
            inner = kw.get("customize")

            def customize(agent):  # type: ignore[no-untyped-def]
                agent = inner(agent) if inner is not None else agent
                return agent.clone(approval_handler=review)

            return built(**{**kw, "customize": customize})

        cli.default_app = reviewed  # type: ignore[assignment]
    sys.exit(cli.main(sys.argv[4:]))


import contextlib  # noqa: E402  (not needed by the server)
import itertools  # noqa: E402
import threading  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, Iterator, Optional  # noqa: E402

import pytest  # noqa: E402

from ._chat_widgets_site import Site, config  # noqa: E402
from ._harness import serving  # noqa: E402

HERE = Path(__file__).resolve()


@dataclass
class Turn:
    """One model call: ``calls`` (each ``(tool, arguments)``) in one turn,
    else ``text``; held until ``gate`` is set, when one is given."""

    text: str = "Done."
    calls: list = field(default_factory=list)
    gate: Optional[threading.Event] = None


def shell(command: str, **more: Any) -> Turn:
    return Turn(calls=[("shell", {"command": command, **more})])


@dataclass
class Model:
    lanes: dict = field(default_factory=dict)  # lane → [Turn]
    bodies: list = field(default_factory=list)  # (lane, request body) per call
    gates: list = field(default_factory=list)
    url: str = ""
    server: Any = None
    ids: Any = field(default_factory=itertools.count)
    openers: Any = field(default_factory=itertools.count)
    opener: str = ""  # see fresh()

    def script(self, *turns: Turn, lane: str = "main") -> None:
        self.lanes[lane] = list(turns)

    def fresh(self) -> str:
        """A first message no other chat started with: from now on only the
        chat it starts takes the main lane's turns (call it before scripting
        them). A run of an earlier test's
        chat that calls late (the server outlives each test) is answered
        "Done." instead of taking a turn meant for this one."""
        self.opener = f"go #{next(self.openers)}."
        return self.opener

    def start(self) -> None:
        model = self

        class Handler(BaseHTTPRequestHandler):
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
                raw = self.rfile.read(int(self.headers["content-length"]))
                try:
                    body = json.loads(raw)
                    if not body.get("tools") or _titling(body):  # not a run's
                        msg = {"role": "assistant", "content": "A title"}
                        choice = {"index": 0, "message": msg, "finish_reason": "stop"}
                        data = json.dumps({"choices": [choice]}).encode()
                        self._write("application/json", data)
                        return
                    lane = model.lane_of(body)
                    model.bodies.append((lane, body))
                    turns = model.lanes.get(lane) or []
                    turn = turns.pop(0) if turns else Turn()
                    if turn.gate is not None:
                        model.gates.append(turn.gate)
                        turn.gate.wait(30)
                    self._stream(turn)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the run was stopped meanwhile

            def _stream(self, turn: Turn) -> None:
                if turn.calls:
                    calls = [
                        {
                            "index": i,
                            "id": f"call_{next(model.ids)}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                        for i, (name, args) in enumerate(turn.calls)
                    ]
                    deltas = [({"tool_calls": calls}, None), ({}, "tool_calls")]
                else:
                    deltas = [({"content": turn.text}, None), ({}, "stop")]
                chunks = [
                    {"choices": [{"index": 0, "delta": d, "finish_reason": end}]}
                    for d, end in deltas
                ]
                sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
                self._write("text/event-stream", (sse + "data: [DONE]\n\n").encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def lane_of(self, body: dict) -> str:
        users = [m for m in body.get("messages", []) if m.get("role") == "user"]
        first = json.dumps(users[0].get("content")) if users else ""
        lane = next((k for k in self.lanes if k != "main" and k in first), "main")
        return "stale" if lane == "main" and self.opener not in first else lane

    def reset(self) -> None:
        """Let every held call go (a failed test may leave one waiting),
        and forget the script."""
        for gate in self.gates + [
            t.gate for turns in self.lanes.values() for t in turns if t.gate
        ]:
            gate.set()
        self.gates.clear()
        self.lanes.clear()
        self.bodies.clear()
        self.opener = ""

    def results(self) -> list:
        """The tool results the main lane's longest call was sent, in order."""
        sent = [b["messages"] for lane, b in self.bodies if lane == "main"]
        longest = max(sent, key=len, default=[])
        return [m["content"] for m in longest if m["role"] == "tool"]


def _titling(body: dict) -> bool:
    """A chat's title, which may offer tools too: it quotes the chat's first
    message, so it would otherwise take a turn meant for a run."""
    from lovia.web.titles import TITLE_INSTRUCTIONS

    return any(
        TITLE_INSTRUCTIONS in str(m.get("content")) for m in body.get("messages", [])
    )


def decisions(page: Any) -> list:
    """The bodies of the decisions ``page`` sends from now on."""
    sent: list = []

    def heard(request: Any) -> None:
        if request.url.endswith("/api/chat/approve"):
            sent.append(json.loads(request.post_data))

    page.on("request", heard)
    return sent


def listen(page: Any) -> None:
    """Keep what the page says to a screen reader from now on (the live
    regions are rewritten by each announcement); see :func:`said`."""
    page.evaluate(
        """() => {
            window.__said = [];
            for (const id of ['sr-status', 'sr-alert']) {
                const el = document.getElementById(id);
                new MutationObserver(() => {
                    if (el.textContent) window.__said.push(el.textContent);
                }).observe(el, { childList: true, characterData: true, subtree: true });
            }
        }"""
    )


def said(page: Any) -> list:
    return page.evaluate("() => window.__said")


def hears(page: Any, text: str) -> None:
    """Wait until the page has said ``text`` since :func:`listen`."""
    page.wait_for_function("t => window.__said.includes(t)", arg=text)


def card(page: Any, question: str = "Run command?") -> Any:
    """The approval card in the transcript asking ``question``."""
    return page.locator("#transcript").get_by_role("group", name=question)


def rows(page: Any) -> Any:
    """The reply's tool rows, in order."""
    return page.locator("#transcript .lv-tool")


def badge(row: Any) -> Any:
    """How a call's approval went, on its row."""
    return row.locator("summary .lv-tool-approval")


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


def coding(model_url: str, **assistant: Any) -> dict[str, Any]:
    """The stub's config, in the mode where commands and writes ask."""
    return config(model_url, mode="coding", **assistant)


@contextlib.contextmanager
def serving_site(
    root: Path, conf: dict, suspend_after: float = 60, reviewer: bool = False
) -> Iterator[Site]:
    """``lovia web`` in ``root/ws`` with ``conf`` as its config.json; an
    unanswered card suspends its run after ``suspend_after`` seconds. With
    ``reviewer``, calls whose arguments say "reviewed" need no card, and
    ones that say "held" wait on :func:`hold_review`."""
    for d in ("home", "ws", "other", "gate"):
        (root / d).mkdir()
    (root / "home" / "config.json").write_text(json.dumps(conf))

    def command(port: int) -> list[str]:
        home = str(root / "home")
        return [
            str(HERE),
            "--serve",
            str(suspend_after),
            str(root / "gate") if reviewer else "0",
            "--port",
            str(port),
            "--home",
            home,
            str(root / "ws"),
        ]

    with serving(command, root) as url:
        yield Site(url, root)


@contextlib.contextmanager
def hold_review(site: Site, timeout: float = 10.0) -> Iterator[None]:
    """Wait until the reviewer is reviewing a "held" call; the body runs
    while it waits, and leaving lets it approve."""
    import time

    gate = site.root / "gate"
    deadline = time.monotonic() + timeout
    while not (gate / "reviewing").exists():
        assert time.monotonic() < deadline, "the reviewer was never asked"
        time.sleep(0.02)
    (gate / "reviewing").unlink()
    try:
        yield
    finally:
        (gate / "open").touch()
