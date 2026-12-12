"""``session_rewound``: the lifecycle event a rewind that went through sends."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia import Agent  # noqa: E402
from lovia.transcript import AssistantTextEntry, InputEntry  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_supervisor import _blocking_tool, _client, _spawn, _wait_run  # noqa: E402
from .test_web import _app  # noqa: E402


def _recording(app: Any) -> list[tuple[str, Any]]:
    deps = app.state.deps
    emitted: list[tuple[str, Any]] = []
    emit = deps.emit
    deps.emit = lambda event, data: (emitted.append((event, data)), emit(event, data))
    return emitted


def _rewound(emitted: list[tuple[str, Any]]) -> list[Any]:
    return [d for e, d in emitted if e == "session_rewound"]


async def test_a_rewind_says_so_once_and_a_refused_one_not_at_all() -> None:
    store = ChatStore.in_memory()
    await store.session.append(
        "s1",
        [
            InputEntry(role="user", content="q1"),
            AssistantTextEntry(content="a1"),
            InputEntry(role="user", content="q2"),
            AssistantTextEntry(content="a2"),
        ],
        run_id="run-0",
    )
    await store.upsert("s1", agent="bot")
    app = _app(Agent(name="bot", model=ScriptedProvider([])), store=store)
    emitted = _recording(app)
    async with _client(app) as ac:
        missing = await ac.post("/api/sessions/s1/rewind", json={"user_turn": 5})
        assert missing.status_code == 404
        assert _rewound(emitted) == []
        res = await ac.post("/api/sessions/s1/rewind", json={"user_turn": 1})
        assert res.status_code == 200 and res.json()["removed"] == 2
    assert _rewound(emitted) == [{"session_id": "s1"}]


async def test_a_rewind_refused_over_a_live_run_says_nothing() -> None:
    release = asyncio.Event()
    provider = ScriptedProvider([call("block", {}), text("done")])
    agent = Agent(name="bot", model=provider, tools=[_blocking_tool(release)])
    app = _app(agent)
    emitted = _recording(app)
    async with _client(app) as ac:
        task, _ = _spawn(
            ac, "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        )
        await _wait_run(ac, "s1")
        res = await ac.post("/api/sessions/s1/rewind", json={"user_turn": 0})
        assert res.status_code == 409
        release.set()
        await _wait_run(ac, "s1", gone=True)
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
    assert _rewound(emitted) == []
