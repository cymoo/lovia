"""Regenerate the Web UI screenshots in ``docs/images/``.

Runs a real ``lovia web`` (the default agent, a ``trusted`` workspace)
against a scripted OpenAI-compatible stub built into this file, so no API key is
spent and nothing is nondeterministic. The tools really execute: the agent plans
with ``todo_write`` (its last step left pending, so the plan line shows), starts
a dev server in the background, hands two jobs to background subagents, profiles
``checkout.py``, charts where the time goes with ``show_chart``, fixes the
slowest stage with ``edit_file`` and runs the tests. The panel's Background tab
is then opened on what is still running. The workspace (a git repo), config, and
chat DB live in a temp dir; only the images are written::

    python3 scripts/web_ui_screenshot.py      # -> docs/images/web-ui{,-dark}.webp

The driver needs ``playwright`` with Chromium (``pip install playwright &&
playwright install chromium``); no other package. The server runs under
``--python`` (default: the repo's ``.venv``), which needs ``lovia[web]``.
Re-run after UI changes; if a selector moved, the step that timed out says which.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
# Tall enough for the whole exchange, chart included, without scrolling.
VIEWPORT = {"width": 1600, "height": 1440}
SCALE = 1.5  # 2400x2160 output: sharp on retina at docs/README widths
QUALITY = 0.88  # WebP quality; small text stays crisp in both themes

PROMPT = "Checkout is slow. Find where the time goes and fix the worst part."
TITLE = "Speed up checkout"
FOLLOWUPS = [
    "Cache the tax service response too",
    "Show the load test results",
    "Go ahead with the rollout plan",
]
# Earlier chats for the sidebar: (id, title, age in hours, workspace folder —
# WORKSPACE, another in OTHER_WORKSPACES, or None for no project, "Chats").
WORKSPACE = "checkout-api"
OTHER_WORKSPACES = ("billing-service", "churn-model")
HISTORY = [
    ("s-tickets", "Summarize this week's support tickets", 5, None),
    ("s-invoice", "Fix rounding in invoice totals", 9, "billing-service"),
    ("s-retry", "Add retries to the payment webhook", 26, WORKSPACE),
    ("s-billing", "Refactor the billing export script", 29, "billing-service"),
    ("s-okr", "Draft Q4 OKR review notes", 55, None),
    ("s-churn", "Explain the churn model features", 110, "churn-model"),
]

# ---- the workspace ---------------------------------------------------------------

CHECKOUT_PY = '''\
"""Checkout: price a cart and reserve its stock."""

from db import query
from tax import quote


def load_items(cart):
    items = []
    for line in cart.lines:
        items.append(query("SELECT * FROM products WHERE id = ?", line.product_id))
    return items


def checkout(cart):
    items = load_items(cart)
    subtotal = sum(item.price * line.qty for item, line in zip(items, cart.lines))
    return {"subtotal": subtotal, "tax": quote(cart.region, subtotal)}
'''

# What the fix replaces, and with what (edit_file's ``old`` / ``new``).
SLOW = """\
    items = []
    for line in cart.lines:
        items.append(query("SELECT * FROM products WHERE id = ?", line.product_id))
    return items
"""
FAST = """\
    ids = [line.product_id for line in cart.lines]
    rows = query("SELECT * FROM products WHERE id IN ?", ids)
    by_id = {row.id: row for row in rows}
    return [by_id[i] for i in ids]
"""

# Stand-ins that print what the real thing would: nothing here needs a network
# or a database, and each exits (or keeps running) as its part in the scene asks.
PROFILE_PY = """\
print("POST /checkout  p50 842 ms over 200 requests")
for stage, ms in [("product queries", 488), ("tax service", 177),
                  ("inventory lock", 101), ("serialization", 76)]:
    print(f"  {stage:<16}{ms:>5} ms  {ms / 842:>5.0%}")
"""
# The ones that keep running say one line, then stay until the workspace (a
# temp dir) is gone: however the server ends, none outlives the picture.
_STAY = """\
import os, time

print({line!r}, flush=True)
while os.path.exists(__file__):
    time.sleep(1)
"""
SERVE_PY = _STAY.format(line="checkout-api listening on http://127.0.0.1:8080")
WATCH_PY = _STAY.format(line="watching tests/ ... 6 passed")
# The two that the background tasks park on: still at work in the picture.
LOADTEST_PY = _STAY.format(line="load test: 50 rps for 15 min against /checkout")
AUDIT_PY = _STAY.format(line="scanning orders.py, cart.py ...")
MIGRATE_PY = """\
print("dry run: would add index products(id), 0 rows rewritten")
"""
SEED_PY = """\
print("seeded 500 carts into the dev database")
"""
TESTS_PY = """\
print("tests/test_checkout.py ......                                    [100%]")
print("6 passed in 0.41s")
"""

FILES = {
    "checkout.py": CHECKOUT_PY,
    "profile.py": PROFILE_PY,
    "serve.py": SERVE_PY,
    "watch.py": WATCH_PY,
    "migrate.py": MIGRATE_PY,
    "seed.py": SEED_PY,
    "loadtest.py": LOADTEST_PY,
    "audit.py": AUDIT_PY,
    "run_tests.py": TESTS_PY,
    "README.md": "# Checkout API\n\nPrices a cart and reserves its stock.\n",
}

# ---- the script -------------------------------------------------------------------

FINAL = (
    "Checkout spent **58%** of its time loading products one query at a time. "
    "`load_items` now fetches them in one:\n\n"
    "```python\n"
    "def load_items(cart):\n"
    "    ids = [line.product_id for line in cart.lines]\n"
    '    rows = query("SELECT * FROM products WHERE id IN ?", ids)\n'
    "    by_id = {row.id: row for row in rows}\n"
    "    return [by_id[i] for i in ids]\n"
    "```\n\n"
    "p50 went from **842 ms** to **371 ms**, and the tests pass. A load test "
    "and an audit of the other endpoints are still running in the background."
    "\n\n" + "".join(f"- [{q}](#ask)\n" for q in FOLLOWUPS)
)

# Drawn in the chat by the built-in show_chart tool; shares as PROFILE_PY prints.
CHART = {
    "title": {"text": "Where a checkout request spends its time"},
    "tooltip": {"trigger": "item"},
    "series": [
        {
            "type": "pie",
            "radius": ["44%", "72%"],
            "center": ["50%", "54%"],
            "label": {"formatter": "{b}  {c}%"},
            "data": [
                {"name": "Product queries", "value": 58},
                {"name": "Tax service", "value": 21},
                {"name": "Inventory lock", "value": 12},
                {"name": "Serialization", "value": 9},
            ],
        }
    ],
}

# The last step stays pending, so the plan line above the composer shows.
PLAN = [
    ("Profile a checkout request", "Profiling checkout"),
    ("Fix the slowest stage", "Fixing the product queries"),
    ("Run the tests", "Running the tests"),
    ("Roll out behind a flag", "Planning the rollout"),
]

# The two jobs handed to background subagents. A task is titled by the first
# line of its prompt, and the stub tells the child runs apart by it.
AUDIT = "Audit the other endpoints for N+1 queries"
LOADTEST = "Load-test the checkout fix"
CHILD_TURNS: dict[str, list[dict[str, Any]]] = {
    AUDIT: [
        {"tool": {"name": "grep_files", "args": {"pattern": "for .* in .*:"}}},
        {"tool": {"name": "read_file", "args": {"path": "checkout.py"}}},
        # Parked here: the task is still at work when the picture is taken.
        {
            "tool": {
                "name": "shell",
                "args": {"command": "python3 audit.py orders.py cart.py"},
            }
        },
    ],
    LOADTEST: [
        {
            "tool": {
                "name": "shell",
                "args": {"command": "python3 loadtest.py --rps 50 --minutes 15"},
            }
        },
    ],
}


def todos(done: int, *, active: bool = True) -> dict[str, Any]:
    """``done`` steps completed; the next one in progress unless ``active``
    is false."""
    items = [
        {
            "content": content,
            "status": "completed"
            if i < done
            else "in_progress"
            if i == done and active
            else "pending",
            "active_form": active_form,
        }
        for i, (content, active_form) in enumerate(PLAN)
    ]
    return {"name": "todo_write", "args": {"todos": items}}


def shell(command: str, **args: Any) -> dict[str, Any]:
    return {"name": "shell", "args": {"command": command, **args}}


def read_output(nth: int, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Read the ``nth`` background command's output, by the id its start
    returned (the ids are random)."""
    ids: list[str] = []
    for m in messages:
        if m.get("role") == "tool":
            for found in re.findall(r"bg-[0-9a-f]{6}", str(m.get("content"))):
                if found not in ids:
                    ids.append(found)
    return {"name": "read_process_output", "args": {"process_id": ids[nth]}}


# The background commands, in the order they start.
SERVE, WATCH, SEED, MIGRATE = range(4)


def spawn(job: str, detail: str) -> dict[str, Any]:
    return {"name": "spawn_subagent", "args": {"prompt": f"{job}\n\n{detail}"}}


# One entry per model turn of the main run, picked by how many tool results the
# request already carries. ``reason`` streams as reasoning, ``text`` as the reply.
TURNS: list[dict[str, Any]] = [
    {
        "reason": "Measure before changing anything: profile one checkout request, "
        "fix whatever dominates, and confirm with the tests. The other endpoints "
        "can be checked in parallel.",
        "tool": todos(0),
    },
    {"tool": shell("python3 serve.py --port 8080", background=True)},
    {"tool": shell("python3 watch.py tests/", background=True)},
    # The two that end at once are read as they end, as a model would: an
    # exit nobody read is told to the chat, which would draw it a card.
    {"tool": shell("python3 seed.py --carts 500", background=True)},
    {"read": SEED},
    {"tool": shell("python3 migrate.py --dry-run", background=True)},
    {"read": MIGRATE},
    {"tool": shell("python3 profile.py")},
    {"tool": {"name": "show_chart", "args": {"option": CHART}}},
    {"tool": todos(1)},
    {"tool": {"name": "read_file", "args": {"path": "checkout.py"}}},
    {
        "tool": {
            "name": "edit_file",
            "args": {"path": "checkout.py", "old": SLOW, "new": FAST},
        }
    },
    {"tool": spawn(AUDIT, "Look at orders.py and cart.py. Report file and line.")},
    {"tool": spawn(LOADTEST, "50 rps for 15 minutes; report p50 and p99.")},
    {"tool": todos(2)},
    {"tool": shell("python3 run_tests.py")},
    {"tool": todos(3, active=False)},
    {"text": FINAL},
]

MEMORY_DIGEST = json.dumps(
    {
        "facts": [],
        "stale": [],
        "summary": "Profiled checkout: product queries were 58% of the time; "
        "batched them in load_items.",
    }
)


# ---- stub model ------------------------------------------------------------------


def pick_turn(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """Answer the side calls by their prompts; walk TURNS for the main run, and
    a task's own turns for a subagent."""
    text = json.dumps(messages)
    if "facts: new durable facts" in text:  # the Memory plugin's run digest
        return {"text": MEMORY_DIGEST}
    if "3-6 word title" in text:
        return {"text": TITLE}
    done = sum(1 for m in messages if m.get("role") == "tool")
    opening = next(
        (str(m.get("content")) for m in messages if m.get("role") == "user"), ""
    )
    for job, turns in CHILD_TURNS.items():
        if opening.startswith(job):
            return turns[done] if done < len(turns) else {"text": "Done."}
    turn = TURNS[done] if done < len(TURNS) else {"text": "Done."}
    if "read" in turn:
        # Long enough for the command to have exited, well short of the
        # couple of seconds lovia web takes to look again (processes.py).
        time.sleep(0.5)
        return {"tool": read_output(turn["read"], messages)}
    return turn


class StubModel(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    call_seq = 0

    def log_message(self, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        self._json({"data": [{"id": "glm-5.3", "context_window": 200_000}]})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)))
        messages = body.get("messages", [])
        turn = pick_turn(messages)
        call = None
        if tool := turn.get("tool"):
            StubModel.call_seq += 1
            call = {
                "id": f"call_{StubModel.call_seq}",
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "arguments": json.dumps(tool["args"]),
                },
            }
        # Plausible, growing token counts so the UI's usage readouts aren't zero.
        usage = {
            "prompt_tokens": 2400 + 380 * len(messages),
            "completion_tokens": 40 + len(turn.get("text", "")) // 4,
        }
        finish = "tool_calls" if call else "stop"
        if not body.get("stream"):
            message: dict[str, Any] = {"role": "assistant", "content": turn.get("text")}
            if call:
                message["tool_calls"] = [call]
            self._json(
                {
                    "id": "chatcmpl-stub",
                    "object": "chat.completion",
                    "model": "glm-5.3",
                    "choices": [
                        {"index": 0, "message": message, "finish_reason": finish}
                    ],
                    "usage": usage,
                }
            )
            return
        try:
            self._stream(turn, call, finish, usage)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _stream(
        self,
        turn: dict[str, Any],
        call: dict[str, Any] | None,
        finish: str,
        usage: dict[str, int],
    ) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("connection", "close")
        self.end_headers()

        def send(chunk: dict[str, Any]) -> None:
            chunk.update(
                id="chatcmpl-stub", object="chat.completion.chunk", model="glm-5.3"
            )
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            self.wfile.flush()

        def delta(d: dict[str, Any], reason: str | None = None) -> None:
            send({"choices": [{"index": 0, "delta": d, "finish_reason": reason}]})

        for key, field in (("reason", "reasoning_content"), ("text", "content")):
            text = turn.get(key) or ""
            for i in range(0, len(text), 12):
                delta({field: text[i : i + 12]})
                time.sleep(0.02)
        if call:
            delta({"tool_calls": [{"index": 0, **call}]})
        delta({}, finish)
        send({"choices": [], "usage": usage})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


# ---- setup -----------------------------------------------------------------------


def seed(db: str, root: str, general: str) -> None:
    """Write HISTORY into the chat DB, as chats of folders under ``root`` or of
    ``general`` (no project). Runs under the server's interpreter."""
    import asyncio
    import sqlite3

    from lovia.transcript import AssistantTextEntry, InputEntry
    from lovia.web.store import ChatStore

    async def write() -> None:
        store = ChatStore.sqlite(db)
        for name in OTHER_WORKSPACES:  # the sidebar lists registered folders
            await store.touch_workspace(str(Path(root) / name))
        for sid, title, _, folder in HISTORY:
            entries = [
                InputEntry(role="user", content=title),
                AssistantTextEntry(content="Done."),
            ]
            await store.session.append(sid, entries, run_id=f"run-{sid}")
            await store.upsert(
                sid,
                agent="lovia",
                title=title,
                workspace_root=str(Path(root) / folder) if folder else general,
            )

    asyncio.run(write())
    now = time.time()
    with sqlite3.connect(db) as conn:  # upsert stamps "now"; backdate for the sidebar
        conn.executemany(
            "UPDATE chat_sessions SET created_at = ?, updated_at = ? WHERE id = ?",
            [
                (now - hours * 3600, now - hours * 3600, sid)
                for sid, _, hours, _ in HISTORY
            ],
        )


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def default_python() -> str:
    for rel in (".venv/bin/python", ".venv/Scripts/python.exe"):
        if (REPO / rel).exists():
            return str(REPO / rel)
    return sys.executable


def wait_ready(url: str, proc: subprocess.Popen[bytes], log: Path) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            sys.exit(f"lovia web exited early:\n{log.read_text()}")
        try:
            urllib.request.urlopen(url, timeout=1)
            return
        except OSError:
            time.sleep(0.3)
    sys.exit(f"lovia web did not come up at {url}:\n{log.read_text()}")


def models_of(url: str, secret: str) -> list[str]:
    """The base URLs of the models the server has, asked as the paired page."""
    request = urllib.request.Request(
        url + "api/config", headers={"Authorization": f"Bearer {secret}"}
    )
    with urllib.request.urlopen(request, timeout=5) as res:
        doc = json.load(res)
    return [str(m.get("base_url")) for m in doc.get("models") or []]


def to_webp(page: Any, png: bytes) -> bytes:
    """Encode through Chromium's canvas, so the driver needs no image library."""
    url = page.evaluate(
        """async ([b64, q]) => {
            const img = new Image();
            img.src = 'data:image/png;base64,' + b64;
            await img.decode();
            const c = document.createElement('canvas');
            c.width = img.naturalWidth;
            c.height = img.naturalHeight;
            c.getContext('2d').drawImage(img, 0, 0);
            return c.toDataURL('image/webp', q);
        }""",
        [base64.b64encode(png).decode(), QUALITY],
    )
    if not url.startswith("data:image/webp"):
        sys.exit("this Chromium cannot encode WebP")
    return base64.b64decode(url.split(",", 1)[1])


def pair_browser(home: Path, port: int) -> tuple[str, str]:
    """A browser paired already, as lovia/web/pairing.py records it: this
    server opens no browser to pair. Its page's secret and its cookie."""
    secret = secrets.token_urlsafe(24)

    def digest(value: str) -> str:
        return hashlib.sha256(value.encode()).hexdigest()

    cookie = digest(f"lovia-pairing-cookie\0{secret}")  # pairing.py's _cookie_of
    record = {"session": digest(secret), "cookie": digest(cookie)}
    (home / f"web-pairings-127.0.0.1-{port}.json").write_text(
        json.dumps({"version": 1, "browsers": [record]})
    )
    return secret, cookie


def shoot(url: str, out: Path, port: int, paired: tuple[str, str]) -> None:
    from playwright.sync_api import sync_playwright

    secret, cookie = paired
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(
            viewport=VIEWPORT, device_scale_factor=SCALE, locale="en-US"
        )
        context.add_cookies(
            [{"name": f"lovia_session_{port}", "value": cookie, "url": url}]
        )
        context.add_init_script(
            f"localStorage.setItem('lovia.pairing:', {json.dumps(secret)})"
        )
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded")  # SSE never lets the net idle
        page.click("#new-chat")
        page.fill("#prompt", PROMPT)
        page.click("#send")
        # The run is over and its answer's ask links are drawn.
        page.wait_for_selector(
            "#transcript[aria-busy='false'] .lv-assistant a[href='#ask']",
            timeout=60_000,
        )
        page.wait_for_selector(f"#chat-title:has-text('{TITLE}')")

        page.click("#bg-strip .lv-bg-strip")  # the panel, on its Background tab
        page.wait_for_selector("#background-list [data-focus='ended']")
        page.click("#background-list [data-focus='ended']")  # and what has ended
        # The run-finished toast fades, and the timers tick past a few seconds.
        page.wait_for_timeout(24_000)

        encoder = browser.new_page()  # about:blank: no page CSP around data: URLs
        for scheme, name in (("light", "web-ui.webp"), ("dark", "web-ui-dark.webp")):
            page.emulate_media(color_scheme=scheme)
            page.wait_for_timeout(800)
            data = to_webp(encoder, page.screenshot())
            (out / name).write_bytes(data)
            print(f"wrote {out / name} ({len(data) / 1024:.0f} KB)")
        browser.close()


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--out", type=Path, default=REPO / "docs" / "images")
    ap.add_argument(
        "--python",
        default=default_python(),
        help="interpreter with lovia[web] for the server (default: the repo .venv)",
    )
    ap.add_argument(
        "--seed", nargs=3, metavar=("DB", "ROOT", "GENERAL"), help=argparse.SUPPRESS
    )
    args = ap.parse_args()
    if args.seed:
        seed(*args.seed)
        return

    stub = ThreadingHTTPServer(("127.0.0.1", 0), StubModel)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(prefix="lovia-shot-") as tmp:
        root = Path(tmp).resolve()  # the server stores resolved roots
        ws, home, db = root / WORKSPACE, root / "home", root / "chat.db"
        for folder in (ws, home, *(root / name for name in OTHER_WORKSPACES)):
            folder.mkdir()
        for name, content in FILES.items():
            (ws / name).write_text(content)
        git = ["git", "-C", str(ws), "-c", "user.name=Checkout"]
        git += ["-c", "user.email=dev@example.com"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "Checkout API"], check=True)
        # A throwaway --home: the server reads this config, not ~/.lovia, so it
        # can only ever reach the stub (and memory lands here too).
        model = {
            "id": "stub",
            "name": "glm-5.3",
            "model": "glm-5.3",
            "flavor": "openai",
            "base_url": f"http://127.0.0.1:{stub.server_address[1]}/v1",
            "api_key": "stub",
            "context_window": 200_000,
            "vision": "off",
        }
        config = {
            "version": 3,
            "models": [model],
            "roles": {"chat": "stub", "aux": "stub"},
            "skills": {"dirs": []},
            # Unprompted shell, so the scripted run never parks on a card.
            "assistant": {"mode": "trusted"},
        }
        (home / "config.json").write_text(json.dumps(config))
        subprocess.run(
            [
                args.python,
                __file__,
                "--seed",
                str(db),
                str(root),
                str(home / "workspace"),
            ],
            check=True,
        )

        port = free_port()
        log = root / "server.log"
        with log.open("wb") as log_file:
            cmd = [args.python, "-m", "lovia.web", "--port", str(port)]
            cmd += ["--home", str(home), "--db", str(db), "--no-open", str(ws)]
            paired = pair_browser(home, port)
            proc = subprocess.Popen(
                cmd,
                cwd=root,
                env={**os.environ, "BROWSER": "true", "PYTHONUNBUFFERED": "1"},
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
            try:
                url = f"http://127.0.0.1:{port}/"
                wait_ready(url, proc, log)
                if models_of(url, paired[0]) != [model["base_url"]]:
                    sys.exit(f"server did not load the stub config:\n{log.read_text()}")
                args.out.mkdir(parents=True, exist_ok=True)
                shoot(url, args.out, port, paired)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()  # its background tasks were still at work
    stub.shutdown()


if __name__ == "__main__":
    main()
