"""A ``return_direct`` tool's result as the answer, on every web path that
reads a run's answer: the stream's ``run_completed``, ``POST /api/chat``, the chat's
detail, its summary, its exports and ``read_chat``."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent, tool  # noqa: E402
from lovia.session import DIRECT_META_KEY, Segment  # noqa: E402
from lovia.transcript import (  # noqa: E402
    AssistantTextEntry,
    InputEntry,
    ToolCallEntry,
    ToolResultEntry,
)
from lovia.web import ChatStore  # noqa: E402
from lovia.web.api.serialization import segments_to_out  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_introspection import _run as _introspect  # noqa: E402
from .test_web import _app, _parse_sse  # noqa: E402

ANSWER = "## Clause 7\n\nQuokkas are exempt."


@tool(return_direct=True)
def clause(n: int) -> str:
    """A contract clause, verbatim."""
    return ANSWER


def _client(*script) -> TestClient:
    agent = Agent(name="bot", model=ScriptedProvider(list(script)), tools=[clause])
    return TestClient(_app(agent))


def _filler_then_clause():
    return replace(call("clause", {"n": 7}, call_id="c1"), content="Let me look.")


def test_done_and_the_blocking_chat_say_direct() -> None:
    c = _client(_filler_then_clause(), text("plain"))
    with c.stream(
        "POST", "/api/chat/stream", json={"message": "q", "session_id": "s1"}
    ) as res:
        body = "".join(res.iter_text())
    done = next(d for e, d in _parse_sse(body) if e == "run_completed")
    assert isinstance(done, dict)
    assert done["output"] == ANSWER and done["direct"] is True
    # A text answer's frame has no `direct` at all; the blocking reply says false.
    res = c.post("/api/chat", json={"message": "more", "session_id": "s1"}).json()
    assert res["output"] == "plain" and res["direct"] is False


def test_blocking_chat_says_direct() -> None:
    c = _client(call("clause", {"n": 7}))
    res = c.post("/api/chat", json={"message": "q"}).json()
    assert res["output"] == ANSWER and res["direct"] is True


def test_reload_marks_the_runs_answer_and_the_summary_reports_it() -> None:
    c = _client(_filler_then_clause())
    c.post("/api/chat", json={"message": "q", "session_id": "s1"})
    entries = c.get("/api/sessions/s1").json()["entries"]
    assert [(e["role"], e["direct"]) for e in entries] == [
        ("user", False),
        ("assistant", False),
        ("tool", True),
    ]
    # The filler is no report: the answer is.
    assert c.get("/api/sessions/s1/summary").json()["report"] == ANSWER


def test_a_stopped_run_ending_on_a_tool_result_is_no_answer() -> None:
    entries = [
        InputEntry(role="user", content="go"),
        ToolCallEntry(call_id="c1", name="clause", arguments="{}"),
        ToolResultEntry(call_id="c1", output="partial"),
    ]
    stopped = segments_to_out([Segment("r1", entries)], created_at=0, updated_at=1)
    assert not any(o.direct for o in stopped)
    done = segments_to_out(
        [Segment("r1", entries, {DIRECT_META_KEY: True})], created_at=0, updated_at=1
    )
    assert [o.direct for o in done] == [False, False, True]


def test_exports_present_it_as_the_answer() -> None:
    c = _client(_filler_then_clause())
    c.post("/api/chat", json={"message": "q", "session_id": "s1"})
    data = c.get("/api/sessions/s1/export?format=json").json()
    [result] = [m for m in data["messages"] if m["role"] == "tool"]
    assert result["direct"] is True and result["content"] == ANSWER
    md = c.get("/api/sessions/s1/export?format=md").text
    assert f"### Assistant\n\n{ANSWER}\n" in md
    assert "Tool result" not in md
    txt = c.get("/api/sessions/s1/export?format=txt").text
    assert txt.endswith(f"## ASSISTANT\n\n{ANSWER}\n")
    assert "## TOOL" not in txt


async def test_read_chat_reads_it_as_the_assistants(tmp_path: Path) -> None:
    launch = tmp_path / "launch"
    launch.mkdir()
    store = ChatStore.in_memory()
    await store.upsert("old", agent="bot", title="clauses")
    run = [
        InputEntry(role="user", content="clause 7?"),
        AssistantTextEntry(content="Let me look."),
        ToolCallEntry(call_id="c1", name="clause", arguments="{}"),
        ToolResultEntry(call_id="c1", output=ANSWER),
    ]
    await store.session.append("old", run, meta={DIRECT_META_KEY: True})
    # The same shape, stopped: its result is no answer.
    await store.session.append("old", [replace(e) for e in run])
    [read] = await _introspect(
        store, launch, [("read_chat", {"chat_id": "old"})], tmp_path
    )
    assert read.endswith(
        f"[assistant] Let me look.\n\n{ANSWER}\n\n"
        "[user] clause 7?\n\n[assistant] Let me look."
    )
