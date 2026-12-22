"""Capture the English and Chinese lovia web demos in docs/images/.

Run .venv/bin/python -m scripts.web_ui_screenshot with playwright and Chromium
installed. A local scripted model uses real tools in a temporary workspace to
read sample data, draw a chart, write a report and start two background tasks.
Use --lang en or --lang zh to regenerate just one language in both themes.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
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
VIEWPORT = {"width": 1728, "height": 1080}
SCALE = 1.25
QUALITY = 0.92
WORKSPACE = "analytics"
OTHER_WORKSPACES = ("checkout-api", "research")
ZH = os.environ.get("LOVIA_SCREENSHOT_LANG") == "zh"


def local(en: str, zh: str) -> str:
    return zh if ZH else en


TITLE = local("Subscription churn", "订阅用户流失分析")
PROMPT = local(
    "Which plan lost the most subscribers in June? Chart the trend and save a report.",
    "6 月哪个套餐流失的用户最多？画出近半年的趋势，生成一份报告。",
)
HISTORY = [
    ("s-survey", local("Summarize survey results", "整理用户调研结果"), 3, WORKSPACE),
    ("s-sales", local("Weekly sales report", "销售周报"), 25, WORKSPACE),
    (
        "s-retry",
        local("Retry failed payments", "为支付失败添加重试机制"),
        6,
        "checkout-api",
    ),
    ("s-cart", local("Speed up checkout", "优化结算接口性能"), 26, "checkout-api"),
    ("s-notes", local("Compare search engines", "对比搜索引擎"), 49, "research"),
    ("s-paper", local("Review paper abstracts", "整理论文摘要"), 72, "research"),
    ("s-okr", local("Draft a project proposal", "起草项目计划书"), 5, None),
    ("s-trip", local("Plan a trip to Kyoto", "京都旅行计划"), 29, None),
]

# Monthly cancellations by plan. Use the same data for the file and the chart.
BASIC = [42, 48, 39, 56, 72, 108]
PRO = [28, 31, 26, 34, 32, 36]
CSV = "month,basic,pro\n" + "".join(
    f"{month},{basic},{pro}\n" for month, (basic, pro) in enumerate(zip(BASIC, PRO), 1)
)
# Park the simulated audits until the temporary workspace is removed.
WAIT = """import os, time
while os.path.exists(__file__):
    time.sleep(1)
"""
FILES = {"churn.csv": CSV, "cohorts.py": WAIT, "refunds.py": WAIT}
SUMMARY = local(
    "Basic lost **108 subscribers** in June, up 50% from May. That’s 75% of June cancellations.",
    "6 月，**基础版流失了 108 名用户**，比 5 月增加 50%，占当月全部流失用户的 75%。",
)
FOLLOWUPS = [
    local("Compare churn rates", "对比流失率"),
    local("Break down by region", "按地区细分"),
]
FINAL = SUMMARY + "\n\n" + "".join(f"- [{q}](#ask)\n" for q in FOLLOWUPS)
CHART = {
    "animation": False,
    "title": {"text": local("Monthly cancellations by plan", "各套餐每月流失用户数")},
    "tooltip": {"trigger": "axis"},
    "legend": {"top": 6},
    "grid": {"top": 52, "left": 45, "right": 20, "bottom": 36},
    "xAxis": {
        "type": "category",
        "data": [f"{n}月" for n in range(1, 7)]
        if ZH
        else ["Jan", "Feb", "Mar", "Apr", "May", "Jun"],
    },
    "yAxis": {"type": "value", "max": 120, "interval": 30},
    "series": [
        {
            "type": "bar",
            "name": local("Basic", "基础版"),
            "data": BASIC,
            "barWidth": "46%",
            "itemStyle": {"color": "#309b83", "borderRadius": [5, 5, 0, 0]},
            "label": {"show": True, "position": "top", "fontWeight": "bold"},
        },
        {
            "type": "line",
            "name": local("Pro", "专业版"),
            "data": PRO,
            "symbolSize": 9,
            "itemStyle": {"color": "#e89747"},
            "lineStyle": {"width": 3},
        },
    ],
}
CHILD_TURNS = {
    local("Compare signup cohorts", "按注册月份对比流失率"): "cohorts.py",
    local("Check refund records", "核对退款记录"): "refunds.py",
}
TURNS: list[dict[str, Any]] = [
    {"tool": {"name": "read_file", "args": {"path": "churn.csv"}}},
    *[
        {"tool": {"name": "spawn_subagent", "args": {"prompt": job}}}
        for job in CHILD_TURNS
    ],
    {
        "tool": {
            "name": "write_file",
            "args": {"path": "report.md", "content": f"# {TITLE}\n\n{SUMMARY}\n"},
        }
    },
    {"tool": {"name": "show_chart", "args": {"option": CHART}}},
    {"text": FINAL},
]
MEMORY_DIGEST = json.dumps({"facts": [], "stale": [], "summary": SUMMARY})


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
    for job, script in CHILD_TURNS.items():
        if opening.startswith(job):
            if done:
                return {"text": "Done."}
            return {"tool": {"name": "shell", "args": {"command": f"python3 {script}"}}}
    return TURNS[done] if done < len(TURNS) else {"text": "Done."}


class StubModel(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    call_seq = 0

    def log_message(self, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        self._json({"data": [{"id": "demo", "context_window": 200_000}]})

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
                    "model": "demo",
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
                id="chatcmpl-stub", object="chat.completion.chunk", model="demo"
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


def models_of(url: str) -> list[str]:
    """The base URLs of the models the server has."""
    with urllib.request.urlopen(url + "api/config", timeout=5) as res:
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


def shoot(url: str, out: Path) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(
            viewport=VIEWPORT, device_scale_factor=SCALE, locale=local("en-US", "zh-CN")
        )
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
        page.wait_for_function('document.body.innerText.includes("report.md")')
        for job in CHILD_TURNS:
            page.locator("#background-list").get_by_text(job).first.wait_for()
        page.wait_for_timeout(5000)  # Let the run-finished toast fade.
        if "**" in page.locator("#transcript").inner_text():
            raise RuntimeError("Unrendered Markdown in the sample reply")
        suffix = "-zh" if ZH else ""
        encoder = browser.new_page()  # about:blank: no page CSP around data: URLs
        for scheme, name in (
            ("light", f"web-ui{suffix}.webp"),
            ("dark", f"web-ui{suffix}-dark.webp"),
        ):
            page.emulate_media(color_scheme=scheme)
            page.wait_for_timeout(1600)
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
    ap.add_argument("--lang", choices=("en", "zh"))
    args = ap.parse_args()
    if args.seed:
        seed(*args.seed)
        return

    if not os.environ.get("LOVIA_SCREENSHOT_LANG"):
        for lang in [args.lang] if args.lang else ["en", "zh"]:
            subprocess.run(
                [sys.executable, __file__, *sys.argv[1:]],
                env={**os.environ, "LOVIA_SCREENSHOT_LANG": lang},
                check=True,
            )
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
        git = ["git", "-C", str(ws), "-c", "user.name=Demo"]
        git += ["-c", "user.email=dev@example.com"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "Sample data"], check=True)
        # A throwaway --home: the server reads this config, not ~/.lovia, so it
        # can only ever reach the stub (and memory lands here too).
        model = {
            "id": "stub",
            "name": "demo",
            "model": "demo",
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
            cmd += ["--home", str(home), "--db", str(db), str(ws)]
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
                if models_of(url) != [model["base_url"]]:
                    sys.exit(f"server did not load the stub config:\n{log.read_text()}")
                args.out.mkdir(parents=True, exist_ok=True)
                shoot(url, args.out)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()  # its background tasks were still at work
    stub.shutdown()


if __name__ == "__main__":
    main()
