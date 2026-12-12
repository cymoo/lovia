"""Where a message is in a chat's record: a run, and an entry's place in that
run's own entries. Search hits name one, the session view says which entries
each message covers, and a rewind never makes an old one name another."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia.transcript import (  # noqa: E402
    AssistantTextEntry,
    InputEntry,
    ReasoningEntry,
    ToolCallEntry,
    ToolResultEntry,
)
from lovia.web.api.serialization import segments_to_out  # noqa: E402
from lovia.session import NOTICE_META_KEY, Segment  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..scripted_provider import ScriptedProvider, text  # noqa: E402
from .test_web import _app  # noqa: E402
from lovia import Agent  # noqa: E402


def _user(content: str) -> InputEntry:
    return InputEntry(role="user", content=content)


def _landing(messages: list[dict], entry: dict) -> int | None:
    """The message an entry is in, by the rule the page lands with."""
    for i, m in enumerate(messages):
        at = m.get("at")
        if (
            at
            and at["run"] == entry["run"]
            and at["first"] <= entry["index"] <= at["last"]
        ):
            return i
    return None


def test_each_message_says_which_entries_of_its_run_it_covers() -> None:
    seg = Segment(
        "r0",
        [
            InputEntry(role="system", content="prompt"),
            _user("q"),
            ReasoningEntry(content="hmm"),
            AssistantTextEntry(content="looking"),
            ToolCallEntry(call_id="c1", name="t", arguments="{}"),
            ToolResultEntry(call_id="c1", output="out"),
            AssistantTextEntry(content="done"),
        ],
        meta={NOTICE_META_KEY: [{"reason": "x", "position": 5}]},
    )
    outs = segments_to_out(
        [seg, Segment("r1", [_user("next")])], created_at=0, updated_at=1
    )
    got = [(o.role, o.at and (o.at.run, o.at.first, o.at.last)) for o in outs]
    assert got == [
        ("user", ("r0", 1, 1)),
        ("assistant", ("r0", 2, 4)),
        ("context_compacted", None),
        ("tool", ("r0", 5, 5)),
        ("assistant", ("r0", 6, 6)),
        ("user", ("r1", 0, 0)),
    ]


def test_a_search_hit_names_the_entry_and_the_view_lands_on_it() -> None:
    store = ChatStore.in_memory()
    agent = Agent(name="bot", model=ScriptedProvider([text("noted"), text("ok")]))
    c = TestClient(_app(agent, store=store))
    c.post("/api/chat", json={"message": "a shopping list", "session_id": "s1"})
    c.post("/api/chat", json={"message": "buy a kiwi", "session_id": "s1"})

    (hit,) = c.get("/api/sessions?q=kiwi").json()
    assert hit["snippet"] == "buy a kiwi"
    run = hit["entry"]["run"]
    assert hit["entry"] == {"run": run, "index": 0}
    # A title match names no entry.
    assert c.get("/api/sessions?q=shopping").json()[0]["entry"] is None

    messages = c.get("/api/sessions/s1").json()["entries"]
    i = _landing(messages, hit["entry"])
    assert i == 2 and messages[i]["content"] == "buy a kiwi"


async def test_a_rewound_entry_names_nothing_and_never_another() -> None:
    store = ChatStore.in_memory()
    sid = "s1"
    await store.session.append(
        sid,
        [
            _user("q1"),
            AssistantTextEntry(content="a1"),
            _user("q2"),  # queued mid-run: the same run's
            AssistantTextEntry(content="a2"),
        ],
        run_id="run-0",
    )
    await store.upsert(sid, agent="bot")
    agent = Agent(name="bot", model=ScriptedProvider([text("a3")]))
    c = TestClient(_app(agent, store=store))
    before = c.get(f"/api/sessions/{sid}").json()["entries"]
    q2 = {"run": "run-0", "index": 2}
    assert before[_landing(before, q2)]["content"] == "q2"

    c.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 1})
    c.post("/api/chat", json={"message": "q2 again", "session_id": sid})
    after = c.get(f"/api/sessions/{sid}").json()["entries"]
    # The retry sits where q2 was, but in a run of its own: q2 is gone.
    assert [m["content"] for m in after] == ["q1", "a1", "q2 again", "a3"]
    assert _landing(after, q2) is None
    assert after[_landing(after, {"run": "run-0", "index": 1})]["content"] == "a1"
