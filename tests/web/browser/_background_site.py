"""What the Background tab's browser tests share: a server on a plain folder,
a stub model in this process that each test scripts, and the helpers that
start background work and read the panel.

A test starts work the way the assistant does: it sends a message (as another
client, ``POST /api/chat``) whose text names a script, and the stub answers
that run with the script's steps — a ``shell`` call with ``background: true``
for a command, a ``spawn_subagent`` call for a task. A task's own run is
scripted by a word in its prompt. A step may wait on a gate, so a task stays
at work exactly as long as a test needs; a command waits on a file of the
test's (``Site.release``). Anything unscripted (a title, an exit notice, a
task's report reaching its chat) is answered "Done." at once.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest

from ._harness import AUTH, expect, load, serving


@dataclass
class Step:
    """One answer of a scripted run: a tool call, or text; after ``gate`` is
    set when there is one. ``status``: fail the request with that HTTP code."""

    call: tuple[str, dict[str, Any]] | None = None
    text: str = "Done."
    gate: threading.Event | None = None
    status: int = 0


@dataclass
class Model:
    """An OpenAI-compatible endpoint answering by ``scripts``: the run whose
    last user message contains a script's word gets its steps in order (one
    per answer since that message)."""

    scripts: dict[str, list[Step]] = field(default_factory=dict)
    gates: list[threading.Event] = field(default_factory=list)
    url: str = ""

    def gate(self) -> threading.Event:
        g = threading.Event()
        self.gates.append(g)
        return g

    def let_go(self) -> None:
        """Every gate set: a test's runs outlive it by nothing."""
        for g in self.gates:
            g.set()

    def step(self, body: dict[str, Any]) -> Step | None:
        if not body.get("stream") or not body.get("tools"):
            return None
        messages = body.get("messages", [])
        last = max(
            (i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1
        )
        if last < 0:
            return None
        said = _text(messages[last].get("content"))
        answered = sum(1 for m in messages[last + 1 :] if m.get("role") == "assistant")
        for word, steps in list(self.scripts.items()):
            if word in said:
                return steps[answered] if answered < len(steps) else None
        return None


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return ""


def _handler(model: Model) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            pass

        def do_GET(self) -> None:  # the context-window probe
            self._send(200, "application/json", b'{"data": []}')

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            step = model.step(body) or Step()
            try:
                if step.gate is not None:
                    step.gate.wait(30)
                if step.status:
                    error = {"error": {"message": "the stub said no", "type": "x"}}
                    self._send(
                        step.status, "application/json", json.dumps(error).encode()
                    )
                elif body.get("stream"):
                    self._stream(step)
                else:
                    message = {"role": "assistant", "content": step.text}
                    choice = {"index": 0, "message": message, "finish_reason": "stop"}
                    data = json.dumps({"choices": [choice]}).encode()
                    self._send(200, "application/json", data)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the run was stopped meanwhile

        def _stream(self, step: Step) -> None:
            if step.call is not None:
                name, args = step.call
                function = {"name": name, "arguments": json.dumps(args)}
                call = {"index": 0, "id": f"call_{uuid.uuid4().hex[:8]}"}
                delta: dict[str, Any] = {
                    "tool_calls": [{**call, "type": "function", "function": function}]
                }
                finish = "tool_calls"
            else:
                delta, finish = {"content": step.text}, "stop"
            chunks = [
                {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
            ]
            sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
            self._send(200, "text/event-stream", (sse + "data: [DONE]\n\n").encode())

        def _send(self, code: int, kind: str, data: bytes) -> None:
            self.send_response(code)
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


@contextlib.contextmanager
def _model() -> Iterator[Model]:
    model = Model()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(model))
    model.url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield model
    finally:
        model.let_go()
        server.shutdown()


class Site:
    def __init__(self, url: str, ws: Path, model: Model) -> None:
        self.url, self.ws, self.model = url, ws, model

    def send(self, chat: str, message: str) -> tuple[int, Any]:
        """Send ``message`` to ``chat`` (made on the first, in trusted mode: a
        command needs no approval) and wait for the run to end.

        A run of the chat's own may be under way (a command's exit notice, a
        task's report): the message waits for it, as a person would."""
        body = {"message": message, "session_id": chat, "workspace_mode": "trusted"}
        deadline = time.monotonic() + 20
        while True:
            req = urllib.request.Request(
                self.url + "api/chat",
                data=json.dumps(body).encode(),
                method="POST",
                headers={"Content-Type": "application/json", **AUTH},
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as res:
                    return res.status, json.loads(res.read() or b"null")
            except urllib.error.HTTPError as err:
                said = json.loads(err.read() or b"null")
                busy = err.code == 409 and said["detail"]["code"] == "run_active"
                if not busy or time.monotonic() > deadline:
                    return err.code, said
            time.sleep(0.05)  # setup, not a check: no page is looked at

    def get(self, path: str) -> Any:
        req = urllib.request.Request(self.url + path.lstrip("/"), headers=AUTH)
        with urllib.request.urlopen(req, timeout=10) as res:
            return json.loads(res.read())

    def processes(self, chat: str) -> list[dict[str, Any]]:
        return self.get(f"api/sessions/{chat}/processes")

    def tasks(self, chat: str) -> list[dict[str, Any]]:
        return self.get(f"api/sessions?parent={chat}")

    def cancel(self, chat: str) -> int:
        """Stop ``chat``'s run, as another tab would."""
        req = urllib.request.Request(
            f"{self.url}api/chat/cancel?session_id={chat}",
            data=b"",
            method="POST",
            headers=AUTH,
        )
        with urllib.request.urlopen(req, timeout=10) as res:
            return int(res.status)

    def release(self, name: str) -> None:
        """Let a command made by ``held_command(name)`` go on to its end."""
        (self.ws / f".go-{name}").write_text("")

    def start_command(
        self,
        chat: str,
        command: str,
        description: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Have the assistant of ``chat`` start ``command`` in the background
        — or, given a ``timeout``, run it to be moved there at that; returns
        its row once it is listed."""
        word = f"cmd-{token()}"
        args: dict[str, Any] = {"command": command}
        args |= {"background": True} if timeout is None else {"timeout": timeout}
        if description is not None:
            args["description"] = description
        before = {p["process_id"] for p in self._processes_or_none(chat)}
        self.model.scripts[word] = [Step(call=("shell", args)), Step(text="Started.")]
        status, _ = self.send(chat, f"Please run it ({word})")
        assert status == 200
        new = [p for p in self.processes(chat) if p["process_id"] not in before]
        assert len(new) == 1, new
        return new[0]

    def _processes_or_none(self, chat: str) -> list[dict[str, Any]]:
        try:
            return self.processes(chat)
        except urllib.error.HTTPError:
            return []

    def spawn(self, chat: str, prompt: str, *child: Step) -> dict[str, Any]:
        """Have the assistant of ``chat`` spawn a task on ``prompt``, whose own
        run answers with ``child`` (its prompt ends with the script's word);
        returns the task's chat once listed."""
        word = f"spawn-{token()}"
        task = f"task-{token()}"
        self.model.scripts[task] = list(child)
        before = {t["id"] for t in self._tasks_or_none(chat)}
        call = ("spawn_subagent", {"prompt": f"{prompt} ({task})"})
        self.model.scripts[word] = [Step(call=call), Step(text="Spawned.")]
        status, said = self.send(chat, f"Please delegate it ({word})")
        assert status == 200, said
        new = [t for t in self.tasks(chat) if t["id"] not in before]
        assert len(new) == 1, new
        return new[0]

    def _tasks_or_none(self, chat: str) -> list[dict[str, Any]]:
        try:
            return self.tasks(chat)
        except urllib.error.HTTPError:
            return []


def wait_for(name: str) -> str:
    """Shell that waits until ``Site.release(name)`` (or the server's end)."""
    return f"while [ ! -e .go-{name} ] && [ ! -e .go-all ]; do sleep 0.05; done"


def held_command(name: str, before: str = "", after: str = "", code: int = 0) -> str:
    """A command that prints ``before``, waits for ``Site.release(name)``, then
    prints ``after`` and exits with ``code``."""
    return f"printf '{before}'; {wait_for(name)}; printf '{after}'; exit {code}"


def new_chat() -> str:
    return uuid.uuid4().hex


def token() -> str:
    """A name of its own (a gate file's, say): the workspace is shared."""
    return uuid.uuid4().hex[:8]


@contextlib.contextmanager
def serving_site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    """A server on an empty folder, with the stub model (a module's ``site``)."""
    root = tmp_path_factory.mktemp("background")
    home, ws = root / "home", root / "ws"
    home.mkdir()
    ws.mkdir()
    with _model() as model:
        stub = {
            "id": "stub",
            "name": "stub",
            "model": "stub",
            "flavor": "openai",
            "base_url": model.url,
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

        def command(port: int) -> list[str]:
            return [
                "-m",
                "lovia.web",
                "--port",
                str(port),
                "--home",
                str(home),
                str(ws),
            ]

        with serving(command, root) as url:
            try:
                yield Site(url, ws, model)
            finally:
                # No run or command waits on a gate past its server.
                model.let_go()
                (ws / ".go-all").write_text("")


# ---- The page ----------------------------------------------------------------

# The line over the composer that opens the tab (the topbar button before it).
BUTTON = "#bg-strip .lv-bg-strip"
# In a task's chat: the topbar's way back to the chat it works for.
PARENT = "#parent-btn"
LIST = "#background-list"
ROWS = "#background-list .lv-bg-row"
TAB = "#files-tab-background"
COUNT = "#files-bg-count"
ENDED = "#background-list .lv-files-group-toggle"
INFO = "#files-viewer-info"
BODY = "#files-viewer-body"
NAME = "#files-viewer-name"


ACTIVE = re.compile(r"\blv-active\b")


def open_chat(page: Any, site: Site, chat: str) -> None:
    load(page, f"{site.url}?session={chat}")


def open_background(page: Any) -> None:
    """Open the panel at the Background tab with the line over the composer."""
    page.click(BUTTON)
    expect(page.locator(TAB)).to_have_class(ACTIVE)


def row(page: Any, title: str) -> Any:
    """A row of the list, by the title it shows."""
    name = page.locator(".lv-bg-name", has_text=title)
    return page.locator(ROWS).filter(has=name)


def open_item(page: Any, title: str) -> None:
    """Open a row's page in the viewer (it covers the list)."""
    row(page, title).locator(".lv-bg-main").click()
    expect(page.locator(NAME)).to_contain_text(title)


def back_to_list(page: Any) -> None:
    page.click("#files-viewer-back")
    expect(page.locator(LIST)).to_be_visible()


def unfold_ended(page: Any) -> None:
    toggle = page.locator(ENDED)
    if toggle.get_attribute("aria-expanded") != "true":
        toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")


def expect_clipboard(page: Any, text: str) -> None:
    """The clipboard comes to hold ``text`` (a copy is written async)."""
    read = "() => navigator.clipboard.readText()"
    # Each poll asks anew and compares what the last ask read (a predicate
    # that returns a promise counts as true at once).
    poll = """want => {
        navigator.clipboard.readText().then((t) => { window.__clip = t; });
        return window.__clip === want;
    }"""
    try:
        page.wait_for_function(poll, arg=text)
    except Exception:  # noqa: BLE001 — say what it holds instead
        assert page.evaluate(read) == text
        raise


def settle(page: Any) -> None:
    """Give the page's handlers their turn."""
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => setTimeout(r, 50)))"
    )
