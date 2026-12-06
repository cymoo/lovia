"""The examples of docs/en/testing.md, "Testing a web app", kept running.

Each block below is copied verbatim into the page (and docs/zh/testing.md):
change one, change the other — the last test checks they agree.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

# --- docs: the app ----------------------------------------------------------

import json  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent, Runner, tool  # noqa: E402
from lovia.testing import ScriptedProvider, call, text  # noqa: E402
from lovia.transcript import ToolResultEntry  # noqa: E402
from lovia.web import create_app, keep_ui_data, put_ui_data, ui_result  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

ROWS = [["A-1", 40], ["B-2", 25], ["C-3", 10]]


@tool
async def top_products(n: int = 3) -> str:
    """Best sellers, shown to the user as a table."""
    ref = await put_ui_data({"columns": ["sku", "units"], "rows": ROWS})
    preview = {"columns": ["sku", "units"], "rows": ROWS[:n], "row_count": len(ROWS)}
    return ui_result("table", preview, data=ref)


def client_for(*turns) -> TestClient:
    """A client of an app whose model plays ``turns``: one app, one client."""
    agent = Agent(
        name="shop", model=ScriptedProvider(list(turns)), tools=[top_products]
    )
    return TestClient(create_app(agent, store=ChatStore.in_memory(), titles=False))


# --- docs: a blocking turn --------------------------------------------------


def test_a_turn_answers():
    with client_for(call("top_products", {"n": 1}), text("A-1 sells best.")) as client:
        r = client.post("/api/chat", json={"message": "Best sellers?"})
        assert r.status_code == 200, r.text
        assert r.json()["output"] == "A-1 sells best."


# --- docs: a stream -----------------------------------------------------------


def sse(body: str) -> list[tuple[str, dict]]:
    """``[(event, data)]`` of a whole ``text/event-stream`` body."""
    frames = []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if ": " in line
        )
        if "event" in fields:
            frames.append((fields["event"], json.loads(fields.get("data", "null"))))
    return frames


def test_the_stream_carries_the_table():
    with client_for(call("top_products", {"n": 1}), text("Here.")) as client:
        r = client.post("/api/chat/stream", json={"message": "Best sellers?"})
        frames = sse(r.text)
        assert frames[-1][0] == "done"
        sid = frames[0][1]["session_id"]
        [result] = [data for event, data in frames if event == "tool_result"]
        envelope = json.loads(result["result"])["lovia_ui"]
        assert envelope["props"]["row_count"] == 3  # what the model read
        stored = client.get(f"/api/sessions/{sid}/ui-data/{envelope['data']}")
        assert stored.json()["rows"] == ROWS  # what the page draws


# --- docs: a tool's stored data, without HTTP ---------------------------------


async def test_the_tool_keeps_every_row():
    store = ChatStore.in_memory()
    await store.upsert("chat-1")
    agent = Agent(
        name="shop",
        model=ScriptedProvider([call("top_products", {"n": 1}), text("Done.")]),
        tools=[top_products],
    )
    with keep_ui_data(store, "chat-1"):
        result = await Runner.run(agent, "Best sellers?")
    [entry] = [e for e in result.entries if isinstance(e, ToolResultEntry)]
    ref = json.loads(entry.output)["lovia_ui"]["data"]
    assert json.loads(await store.get_ui_data("chat-1", ref))["rows"] == ROWS


# --- the pages show this file's code ----------------------------------------


@pytest.mark.parametrize(
    ("page", "heading"),
    [("en/testing.md", "## Testing a web app"), ("zh/testing.md", "## 测试 Web 应用")],
)
def test_the_docs_show_this_code(page: str, heading: str) -> None:
    md = (Path(__file__).parents[2] / "docs" / page).read_text(encoding="utf-8")
    section = md[md.index(heading) :].split("\n## ", 1)[0]
    blocks = re.findall(r"```python\n(.*?)```", section, re.S)
    here = Path(__file__).read_text(encoding="utf-8").replace("  # noqa: E402", "")
    assert len(blocks) == 4
    for block in blocks:
        assert block in here, block
