"""What the ``test_chat_widgets_*.py`` tests share: a model stub in this
process whose replies a test scripts (text, a plan update, its usage) and
may hold, a ``lovia web`` on it, chats seeded into its database, and a
two-agent app for the composer's agent chip.

The model stub is OpenAI-compatible. A run's call (a request that offers
tools) takes the next :class:`Step` from :attr:`Model.steps`, or says
"Done." when none is left; anything else (a title) is answered at once.
It also transcribes (``/audio/transcriptions``) for voice input.

    python _chat_widgets_site.py --seed DB SPEC     (under the server's Python)
    python _chat_widgets_site.py --agents PORT DB    (the two-agent app)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def seed(db: str, spec: str) -> None:
    """Write the chats ``spec`` (a JSON file) lists into ``db``. Each chat is
    ``{id, title, root, agent, runs: [{entries, meta}]}``; an entry is
    ``{"user": text, "origin": …}`` or ``{"assistant": text}``."""
    import asyncio

    from lovia.transcript import AssistantTextEntry, InputEntry
    from lovia.web.store import ChatStore

    chats = json.loads(Path(spec).read_text())

    def entry(e: dict[str, Any]) -> Any:
        if "user" in e:
            return InputEntry(role="user", content=e["user"], origin=e.get("origin"))
        return AssistantTextEntry(content=e["assistant"])

    async def write() -> None:
        store = ChatStore.sqlite(db)
        for c in chats:
            for i, run in enumerate(c["runs"]):
                await store.session.append(
                    c["id"],
                    [entry(e) for e in run["entries"]],
                    run_id=f"run-{c['id']}-{i}",
                    meta=run.get("meta"),
                )
            await store.upsert(
                c["id"],
                agent=c.get("agent", "lovia"),
                title=c["title"],
                workspace_root=c.get("root"),
            )

    asyncio.run(write())


def agents_app(port: str, db: str) -> None:
    """Two agents, "alpha" then "beta", on models that answer "Done.", and a
    welcome of the deployer's own (a title, two lines, two examples)."""
    from lovia import Agent
    from lovia.messages import AssistantTurn
    from lovia.testing import ScriptedProvider
    from lovia.web import ChatUI, create_app, serve

    def model() -> ScriptedProvider:
        return ScriptedProvider([AssistantTurn(content="Done.") for _ in range(50)])

    agents = {
        name: Agent(name=name, instructions="Be brief.", model=model())
        for name in ("alpha", "beta")
    }
    ui = ChatUI(
        welcome_title="Ask the docs",
        welcome_description=["Search the manual", "Explain an error"],
        welcome_examples=["What is lovia?", "How do I start?"],
    )
    app = create_app(agents, db_path=db, titles=False, ui=ui)
    serve(app, host="127.0.0.1", port=int(port))


if __name__ == "__main__":  # the server's halves, under the server's interpreter
    if sys.argv[1] == "--seed":
        seed(*sys.argv[2:4])
    else:
        agents_app(*sys.argv[2:4])
    sys.exit(0)


import contextlib  # noqa: E402  (not needed by the server's halves)
import threading  # noqa: E402
import urllib.request  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402
from typing import Iterator, Optional  # noqa: E402

import pytest  # noqa: E402

from ._harness import AUTH, load, server_python, serving  # noqa: E402

HERE = Path(__file__).resolve()


@dataclass
class Step:
    """One model call of a run: a plan update (``todos``) or ``text``,
    reporting ``usage`` (prompt, completion tokens); held until ``gate`` is
    set, when one is given."""

    text: str = "Done."
    todos: Optional[list] = None
    gate: Optional[threading.Event] = None
    usage: tuple = (1200, 30)


def todo(content: str, status: str = "pending", active: str = "") -> dict:
    return {"content": content, "status": status, "active_form": active or None}


@dataclass
class Model:
    steps: list = field(default_factory=list)
    calls: list = field(default_factory=list)  # each run call's request body
    takes: list = field(default_factory=list)  # each transcription's body
    gates: list = field(default_factory=list)  # the gates calls wait on now
    heard: str = "Hello from the microphone"
    hearing: threading.Event = field(default_factory=threading.Event)
    url: str = ""
    server: Any = None

    def start(self) -> None:
        model = self
        self.hearing.set()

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
                    if self.path.endswith("/audio/transcriptions"):
                        model.takes.append(raw)
                        model.hearing.wait(30)
                        body = json.dumps({"text": model.heard}).encode()
                        self._write("application/json", body)
                        return
                    body = json.loads(raw)
                    if not body.get("tools"):  # a title: not a run's call
                        msg = {"role": "assistant", "content": "A title"}
                        choice = {"index": 0, "message": msg, "finish_reason": "stop"}
                        data = json.dumps({"choices": [choice]}).encode()
                        self._write("application/json", data)
                        return
                    model.calls.append(body)
                    step = model.steps.pop(0) if model.steps else Step()
                    if step.gate is not None:
                        model.gates.append(step.gate)
                        step.gate.wait(30)
                    self._stream(step, len(model.calls))
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the run was stopped meanwhile

            def _stream(self, step: Step, n: int) -> None:
                if step.todos is not None:
                    args = json.dumps({"todos": step.todos})
                    call = {
                        "index": 0,
                        "id": f"call_{n}",
                        "type": "function",
                        "function": {"name": "todo_write", "arguments": args},
                    }
                    deltas = [({"tool_calls": [call]}, None), ({}, "tool_calls")]
                else:
                    deltas = [({"content": step.text}, None), ({}, "stop")]
                chunks = [
                    {"choices": [{"index": 0, "delta": d, "finish_reason": end}]}
                    for d, end in deltas
                ]
                prompt, completion = step.usage
                usage = {
                    "prompt_tokens": prompt,
                    "completion_tokens": completion,
                    "total_tokens": prompt + completion,
                }
                chunks.append({"choices": [], "usage": usage})
                sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
                self._write("text/event-stream", (sse + "data: [DONE]\n\n").encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reset(self) -> None:
        """Let every held call go (a failed test may leave one waiting),
        and forget the script."""
        for gate in self.gates + [s.gate for s in self.steps if s.gate]:
            gate.set()
        self.gates.clear()
        self.steps.clear()
        self.calls.clear()
        self.takes.clear()
        self.heard = "Hello from the microphone"
        self.hearing.set()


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


class Site:
    """A ``lovia web`` in ``ws`` (``other`` added to its folders) on the
    model stub, with voice input on."""

    def __init__(self, url: str, root: Path) -> None:
        self.url, self.root = url, root
        self.home = root / "home"
        self.ws = str((root / "ws").resolve())
        self.other = str((root / "other").resolve())

    def api(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.url + path.lstrip("/"),
            data=data,
            method=method,
            headers={"Content-Type": "application/json", **AUTH},
        )
        with urllib.request.urlopen(req, timeout=10) as res:
            return json.loads(res.read() or b"null")

    def chats(self, *chats: dict[str, Any]) -> dict[str, str]:
        """Replace every chat with ``chats``; their ids by title."""
        self.api("DELETE", "/api/sessions")
        return seed_chats(self.root, str(self.home / "lovia.db"), chats, self.ws)


def chat(title: str, *runs: list, **kw: Any) -> dict[str, Any]:
    """A chat titled ``title`` with ``runs`` (each a list of entries; by
    default one exchange)."""
    if not runs:
        runs = ([{"user": f"About {title}"}, {"assistant": f"Answer on {title}."}],)
    return {"title": title, "runs": [{"entries": r} for r in runs], **kw}


def seed_chats(
    root: Path, db: str, chats: tuple, where: Optional[str] = None
) -> dict[str, str]:
    spec = []
    for i, c in enumerate(chats):
        c = dict(c)
        c.setdefault("id", f"{i + 1:032x}")
        c.setdefault("root", where)
        spec.append(c)
    path = root / "spec.json"
    path.write_text(json.dumps(spec))
    subprocess_run([server_python(), str(HERE), "--seed", db, str(path)])
    return {c["title"]: c["id"] for c in spec}


def subprocess_run(argv: list) -> None:
    import subprocess

    subprocess.run(argv, check=True)


def config(model_url: str, **assistant: Any) -> dict[str, Any]:
    stub = {
        "id": "stub",
        "name": "Stub",
        "model": "stub-1",
        "flavor": "openai",
        "base_url": model_url,
        "api_key": "x",
        "context_window": 10000,
        "vision": "off",
    }
    lean = {"memory": False, "search": False, "subagents": False, "followups": False}
    return {
        "version": 4,
        "models": [stub],
        "roles": {"chat": "stub", "aux": "stub"},
        "skills": {"dirs": []},
        "assistant": {**lean, **assistant},
        "voice": {"base_url": model_url, "model": "whisper-1"},
        "trust_env": False,
    }


@contextlib.contextmanager
def serving_site(
    root: Path, conf: Optional[dict], args: tuple[str, ...] = ()
) -> Iterator[Site]:
    """``lovia web ARGS`` launched in ``root/ws`` with ``conf`` as its
    config.json (None: none, the first-run state)."""
    for d in ("home", "ws", "other"):
        (root / d).mkdir()
    if conf is not None:
        (root / "home" / "config.json").write_text(json.dumps(conf))

    def command(port: int) -> list[str]:
        home = str(root / "home")
        return [
            "-m",
            "lovia.web",
            "--port",
            str(port),
            "--home",
            home,
            *args,
            str(root / "ws"),
        ]

    with serving(command, root) as url:
        s = Site(url, root)
        if conf is not None:
            s.api("POST", "/api/workspaces", {"path": s.other})
        yield s


@contextlib.contextmanager
def serving_agents(root: Path) -> Iterator[str]:
    """The two-agent app; yields its URL."""
    db = str(root / "chat.db")
    with serving(lambda port: [str(HERE), "--agents", str(port), db], root) as url:
        yield url


def open_app(page: Any, url: str, session: Optional[str] = None) -> None:
    load(page, url + (f"?session={session}" if session else ""))


def settle(page: Any) -> None:
    """Give the page's handlers their turn."""
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => setTimeout(r, 50)))"
    )


def send(page: Any, text: str) -> None:
    page.fill("#prompt", text)
    page.keyboard.press("Enter")


def idle(page: Any) -> Any:
    """Expect the transcript to say no run is going."""
    from ._harness import expect

    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "false")


def session_id(page: Any) -> Optional[str]:
    return page.evaluate("() => window.lovia.state.sessionId")


def wait_for_session(page: Any) -> str:
    page.wait_for_function("() => !!window.lovia.state.sessionId")
    return str(session_id(page))
