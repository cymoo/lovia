"""``create_app(followups=True)``: a chat's agent is told it may end an
answer with ``#ask`` links; a task's agent never is."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, Subagents  # noqa: E402
from lovia.web import create_app  # noqa: E402
from lovia.web.followups import ASK_LINKS  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..plugins.test_subagents_fork import Forking  # noqa: E402
from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402


def _system(provider: ScriptedProvider, i: int = 0) -> str:
    return "\n".join(str(m.content) for m in provider.calls[i] if m.role == "system")


async def _run(deps: Any, agent: Agent[Any], sid: str) -> None:
    await deps.store.upsert(sid, agent=agent.name, title="chat")
    await deps.supervisor.start(
        session_id=sid,
        agent=agent,
        input="hi",
        is_new=False,
        title_message=None,
        autostart=True,
        source="user",
    )
    while deps.supervisor.get(sid) is not None:
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("on", [True, False])
async def test_a_chats_agent_is_told_only_while_on(on: bool) -> None:
    provider = ScriptedProvider([text("hello"), text("again")])
    agent = Agent(name="bot", instructions="Be brief.", model=provider)
    app = create_app(agent, store=ChatStore.in_memory(), titles=False, followups=on)
    deps = app.state.deps
    await _run(deps, agent, "s1")
    await _run(deps, agent, "s1")
    first, second = _system(provider, 0), _system(provider, 1)
    assert (ASK_LINKS in first) is on
    assert first.startswith("Be brief.")
    # Byte-stable from one turn to the next: the provider's cache holds.
    assert first == second


async def test_a_tasks_agent_is_not_told() -> None:
    child_provider = ScriptedProvider([text("findings")])
    child = Agent(name="researcher", model=child_provider)
    provider = ScriptedProvider(
        [call("spawn_subagent", {"prompt": "dig"}), text("bye"), text("noted")]
    )
    agent = Agent(name="bot", model=provider, plugins=[Subagents(child)])
    app = create_app(agent, store=ChatStore.in_memory(), titles=False, followups=True)
    deps = app.state.deps
    await _run(deps, agent, "s1")
    while not child_provider.calls:
        await asyncio.sleep(0.01)
    assert ASK_LINKS in _system(provider)
    assert ASK_LINKS not in _system(child_provider)


async def test_a_fork_keeps_its_parents_prompt() -> None:
    """A fork reads its parent's provider cache only on the same prefix."""
    provider = Forking(
        [
            call("spawn_subagent", {"prompt": "dig", "context": "fork"}),
            text("spawned"),
            text("noted"),
        ],
        fork=[text("found")],
    )
    agent = Agent(name="bot", model=provider, plugins=[Subagents(allow_fork=True)])
    app = create_app(agent, store=ChatStore.in_memory(), titles=False, followups=True)
    deps = app.state.deps
    await _run(deps, agent, "s1")
    while not provider.views[True]:
        await asyncio.sleep(0.01)

    def system(entries: list[Any]) -> list[str]:
        return [str(e.content) for e in entries if getattr(e, "role", "") == "system"]

    parent, fork = system(provider.views[False][0]), system(provider.views[True][0])
    assert any(ASK_LINKS in part for part in parent)
    assert fork == parent
