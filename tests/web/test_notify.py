"""notify_chat: what it does in a task chat whose subagent has finished."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from lovia import Agent  # noqa: E402
from lovia.transcript import InputEntry  # noqa: E402
from lovia.web.notify import notify_chat  # noqa: E402
from lovia.web.store import RunRow  # noqa: E402

from ..scripted_provider import ScriptedProvider  # noqa: E402
from .test_subagents import _app  # noqa: E402


async def _task_chat(deps, last_source: str) -> None:
    await deps.store.upsert("p1", agent="bot", title="chat")
    await deps.store.upsert("t1", agent="bot", title="task", parent_id="p1")
    await deps.store.start_run(
        RunRow("r1", "t1", "bot", last_source, "completed", None, 1.0, 2.0, None)
    )


async def test_a_finished_task_chat_keeps_the_message_and_starts_nothing() -> None:
    provider = ScriptedProvider([])
    deps = _app(Agent(name="bot", model=provider)).state.deps
    await _task_chat(deps, "subagent:t1")
    appended: list[str] = []
    emit = deps.emit
    deps.emit = lambda name, data: (appended.append(name), emit(name, data))[1]  # type: ignore[method-assign]

    await notify_chat(deps, "t1", "build done", origin="process", source="process:x")

    assert deps.supervisor.get("t1") is None and not provider.calls
    (entry,) = [e for e in await deps.session.load("t1") if isinstance(e, InputEntry)]
    assert (entry.content, entry.origin) == ("build done", "process")
    assert "session_appended" in appended
    assert (await deps.store.latest_runs(["t1"]))["t1"].id == "r1"  # no new run


@pytest.mark.parametrize("source", ["user", "subagent-report:t2"])
async def test_an_idle_task_chat_is_never_woken(source: str) -> None:
    # Whatever ran there last: a person's message from before task chats
    # became read-only, or a nested task's report.
    provider = ScriptedProvider([])
    deps = _app(Agent(name="bot", model=provider)).state.deps
    await _task_chat(deps, source)

    await notify_chat(deps, "t1", "build done", origin="process", source="process:x")

    assert deps.supervisor.get("t1") is None and not provider.calls
    assert (await deps.store.latest_runs(["t1"]))["t1"].id == "r1"  # no new run
