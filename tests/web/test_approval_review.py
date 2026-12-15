"""The agent's ``approval_handler`` as a reviewer: asked before a card goes
out (``ApprovalRequired.review``), its yes approves one call with no card,
anything else — or no answer within ``REVIEW_TIMEOUT`` — puts the card up.
A stop, send now and a mode switch during the review all have the last word
(design: docs/design/web-extension-authoring.md, section 6)."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, Verdict, tool  # noqa: E402
from lovia.transcript import ToolResultEntry  # noqa: E402
from lovia.web import ChatStore, WorkspaceSwitch, create_app  # noqa: E402
from lovia.web import supervisor as supervisor_module  # noqa: E402
from lovia.web.supervisor import (  # noqa: E402
    NOT_APPROVED_FOR_MESSAGE,
    RunController,
    agent_grant_context,
)
from lovia.workspace import Workspace  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402
from .test_grants import _frames  # noqa: E402
from .test_supervisor import _client, _spawn, _wait_run  # noqa: E402


def _agent(handler: Any, runs: list[str], *steps: Any) -> Agent[Any]:
    @tool(permission=Verdict("ask", "Pushes to a remote.", ("shell:git push",)))
    async def push() -> str:
        """Push to the remote."""
        runs.append("push")
        return "pushed"

    return Agent(
        name="bot",
        model=ScriptedProvider(
            list(steps or (call("push", {}, call_id="c1"), text("done")))
        ),
        tools=[push],
        approval_handler=handler,
    )


def _app(agent: Agent[Any], **kw: Any) -> Any:
    kw.setdefault("titles", False)
    kw.setdefault("store", ChatStore.in_memory())
    return create_app(agent, **kw)


def _start(ac: Any, message: str = "go") -> tuple[asyncio.Task[None], list[str]]:
    return _spawn(ac, "/api/chat/stream", json={"message": message, "session_id": "s1"})


async def _approvals(ac: Any) -> dict[str, Any]:
    return (await ac.get("/api/sessions/s1")).json()["approvals"]


async def _approve(ac: Any, decision: str = "approve") -> None:
    res = await ac.post(
        "/api/chat/approve",
        json={"session_id": "s1", "call_id": "c1", "decision": decision},
    )
    assert res.status_code == 200, res.text


# ------------------------------------------------------------- outcomes ---


@pytest.mark.parametrize("sync", [False, True])
async def test_a_reviewer_yes_runs_the_call_with_no_card(sync: bool) -> None:
    runs: list[str] = []
    asked: list[Any] = []

    def review(request, ctx):  # type: ignore[no-untyped-def]
        asked.append(request)
        return "allow"

    async def areview(request, ctx):  # type: ignore[no-untyped-def]
        return review(request, ctx)

    store = ChatStore.in_memory()
    agent = _agent(review if sync else areview, runs)
    async with _client(_app(agent, store=store)) as ac:
        task, lines = _start(ac)
        await asyncio.wait_for(task, timeout=5)
        await _wait_run(ac, "s1", gone=True)
        approvals = await _approvals(ac)
        grants = (await ac.get("/api/sessions/s1/grants")).json()
    assert runs == ["push"] and len(asked) == 1
    # No card first, and the settlement names the reviewer.
    assert _frames(lines, "approval_required") == []
    assert _frames(lines, "approval_resolved") == [
        {"id": "c1", "approved": True, "cause": "reviewer"}
    ]
    c1 = approvals["c1"]
    assert (c1["outcome"], c1["cause"], c1["reason"]) == ("approve", "reviewer", "")
    assert grants == []  # this call only: nothing is remembered


@pytest.mark.parametrize("answer", ["ask", "deny", False, "maybe"])
async def test_anything_but_a_yes_puts_the_card_up(answer: Any) -> None:
    runs: list[str] = []
    asked: list[Any] = []

    async def review(request, ctx):  # type: ignore[no-untyped-def]
        asked.append(request)
        return answer

    async with _client(_app(_agent(review, runs))) as ac:
        task, lines = _start(ac)
        await _wait_run(ac, "s1", status="blocked_on_approval")
        assert runs == []
        await _approve(ac)
        await asyncio.wait_for(task, timeout=5)
        await _wait_run(ac, "s1", gone=True)
        c1 = (await _approvals(ac))["c1"]
    # The card, answered by the person; the handler was asked once only.
    (card,) = _frames(lines, "approval_required")
    assert card["granted"] is False and card["reason"] == "Pushes to a remote."
    assert _frames(lines, "approval_resolved") == [
        {"id": "c1", "approved": True, "cause": "user"}
    ]
    assert (c1["outcome"], c1["cause"]) == ("approve", "user")
    assert runs == ["push"] and len(asked) == 1


async def test_a_remembered_grant_answers_before_the_reviewer() -> None:
    runs: list[str] = []
    asked: list[Any] = []

    async def review(request, ctx):  # type: ignore[no-untyped-def]
        asked.append(request)
        return "allow"

    store = ChatStore.in_memory()
    agent = _agent(review, runs)
    await store.add_grants("s1", ["shell:git push"], agent_grant_context("bot", agent))
    async with _client(_app(agent, store=store)) as ac:
        task, lines = _start(ac)
        await asyncio.wait_for(task, timeout=5)
    (note,) = _frames(lines, "approval_required")
    assert note["granted"] is True
    assert _frames(lines, "approval_resolved") == [] and asked == []
    assert runs == ["push"]


# ----------------------------------------------------------- the wait ---


async def test_a_slow_reviewer_is_dropped_and_its_late_yes_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(supervisor_module, "REVIEW_TIMEOUT", 0.05)
    runs: list[str] = []
    late: list[str] = []

    async def review(request, ctx):  # type: ignore[no-untyped-def]
        await asyncio.sleep(0.3)
        late.append("answered")  # while the card is up: too late to count
        return "allow"

    async with _client(_app(_agent(review, runs))) as ac:
        task, lines = _start(ac)
        await _wait_run(ac, "s1", status="blocked_on_approval")
        await asyncio.sleep(0.4)  # past the reviewer's own answer
        run = await _wait_run(ac, "s1")
        assert run["status"] == "blocked_on_approval" and runs == []
        await _approve(ac, "deny")
        await asyncio.wait_for(task, timeout=5)
    assert late == ["answered"]
    assert len(_frames(lines, "approval_required")) == 1
    assert _frames(lines, "approval_resolved") == [
        {"id": "c1", "approved": False, "cause": "user"}
    ]
    assert runs == []


def _hanging(started: asyncio.Event) -> Any:
    async def review(request, ctx):  # type: ignore[no-untyped-def]
        started.set()
        await asyncio.sleep(60)
        return "allow"  # pragma: no cover

    return review


async def test_a_stop_during_the_review_ends_it_at_once() -> None:
    runs: list[str] = []
    started = asyncio.Event()
    store = ChatStore.in_memory()
    async with _client(_app(_agent(_hanging(started), runs), store=store)) as ac:
        task, lines = _start(ac)
        await asyncio.wait_for(started.wait(), timeout=5)
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        # Long before the 10 s the review may take.
        await asyncio.wait_for(task, timeout=3)
        await _wait_run(ac, "s1", gone=True)
    assert runs == []
    assert _frames(lines, "approval_required") == []
    assert _frames(lines, "approval_resolved") == []


async def test_send_now_during_the_review_ends_it_at_once() -> None:
    runs: list[str] = []
    started = asyncio.Event()
    store = ChatStore.in_memory()
    agent = _agent(
        _hanging(started), runs, call("push", {}, call_id="c1"), text("read it")
    )
    async with _client(_app(agent, store=store)) as ac:
        task, lines = _start(ac)
        await asyncio.wait_for(started.wait(), timeout=5)
        run = await _wait_run(ac, "s1")
        res = await ac.post(
            "/api/chat/inject",
            json={"session_id": "s1", "message": "not now", "id": "steer-1"},
        )
        assert res.json()["accepted"] is True
        res = await ac.post(
            "/api/chat/send_now",
            json={"session_id": "s1", "run_id": run["run_id"], "id": "steer-1"},
        )
        assert res.json() == {"accepted": True}
        await asyncio.wait_for(task, timeout=3)
        await _wait_run(ac, "s1", gone=True)
    assert runs == []
    assert _frames(lines, "approval_resolved") == [
        {"id": "c1", "approved": False, "cause": "cancel", "superseded": True}
    ]
    entries = await store.session.load("s1")
    (result,) = [e for e in entries if isinstance(e, ToolResultEntry)]
    assert NOT_APPROVED_FOR_MESSAGE in str(result.output)


async def test_a_suspended_cards_answer_wins_over_the_reviewer() -> None:
    runs: list[str] = []
    asked: list[Any] = []

    async def review(request, ctx):  # type: ignore[no-untyped-def]
        asked.append(request)
        # First "ask" (the card goes out and the run suspends), then a yes
        # that must not overturn the person's answer on the resume.
        return "ask" if len(asked) == 1 else "allow"

    async with _client(_app(_agent(review, runs), suspend_after=0.2)) as ac:
        task, _ = _start(ac)
        await asyncio.wait_for(task, timeout=5)
        await _wait_run(ac, "s1", status="waiting")
        await _approve(ac, "deny")
        await _wait_run(ac, "s1", gone=True)
        c1 = (await _approvals(ac))["c1"]
    assert runs == [] and len(asked) == 1
    assert (c1["outcome"], c1["cause"]) == ("deny", "user")


async def test_a_blocking_chat_keeps_the_runners_own_order() -> None:
    runs: list[str] = []
    asked: list[Any] = []

    async def review(request, ctx):  # type: ignore[no-untyped-def]
        asked.append(request)
        return "allow"

    async with _client(_app(_agent(review, runs))) as ac:
        res = await ac.post("/api/chat", json={"message": "go", "session_id": "s1"})
        assert res.status_code == 200, res.text
        approvals = await _approvals(ac)
    # The runner's fallback asked the handler, once; nothing to record.
    assert runs == ["push"] and len(asked) == 1
    assert approvals == {}


# ---------------------------------------------------- a mode switch ---


def _gated(root: Path, mode: str, handler: Any) -> tuple[Agent[Any], Any]:
    agent = Agent(
        name="bot",
        model=ScriptedProvider(
            [
                call(
                    "write_file",
                    {"path": ".git/hooks/x", "content": "hi"},
                    call_id="c1",
                ),
                text("done"),
            ]
        ),
        plugins=[Workspace.local(str(root), mode=mode)],  # type: ignore[arg-type]
        approval_handler=handler,
    )
    app = create_app(
        agent, store=ChatStore.in_memory(), titles=False, workspaces=WorkspaceSwitch()
    )
    return agent, app


async def _chat_in(app: Any, root: Path, mode: str) -> None:
    await app.state.deps.store.upsert(
        "s1", agent="bot", workspace_root=str(root.resolve()), workspace_mode=mode
    )


async def _refused_by_readonly(app: Any, lines: list[str], root: Path) -> None:
    assert not (root / ".git" / "hooks" / "x").exists()
    assert _frames(lines, "approval_required") == []
    assert _frames(lines, "approval_resolved") == [
        {"id": "c1", "approved": False, "cause": "policy"}
    ]
    entries = await app.state.deps.store.session.load("s1")
    (result,) = [e for e in entries if isinstance(e, ToolResultEntry)]
    assert (
        result.output == "Tool write_file was not approved: the workspace is read-only"
    )
    (row,) = await app.state.deps.store.list_approvals("s1")
    assert (row.outcome, row.cause) == ("deny", "policy")


async def test_a_grant_looked_up_under_a_mode_since_narrowed_does_not_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The hole remembered approvals had before the reviewer came: a switch
    # while the lookup ran let a grant from the wider mode approve the call.
    _, app = _gated(tmp_path, "trusted", None)

    async def granted(self, ev):  # type: ignore[no-untyped-def]
        await app.state.deps.switch_mode("s1", "readonly")
        return True

    monkeypatch.setattr(RunController, "_granted", granted)
    async with _client(app) as ac:
        await _chat_in(app, tmp_path, "trusted")
        task, lines = _start(ac)
        await asyncio.wait_for(task, timeout=5)
    await _refused_by_readonly(app, lines, tmp_path)


async def test_a_reviewer_yes_under_a_mode_since_narrowed_does_not_apply(
    tmp_path: Path,
) -> None:
    app: Any = None

    async def review(request, ctx):  # type: ignore[no-untyped-def]
        await app.state.deps.switch_mode("s1", "readonly")
        return "allow"

    _, app = _gated(tmp_path, "trusted", review)
    async with _client(app) as ac:
        await _chat_in(app, tmp_path, "trusted")
        task, lines = _start(ac)
        await asyncio.wait_for(task, timeout=5)
    await _refused_by_readonly(app, lines, tmp_path)


async def test_a_switch_that_still_asks_puts_up_the_card_the_new_mode_asks(
    tmp_path: Path,
) -> None:
    # Judged again until the mode holds still — here it moves once more
    # during the recheck itself — and the card asks as the last one does.
    app: Any = None
    judged: list[str] = []
    runs: list[str] = []

    def move() -> None:
        ctrl = app.state.deps.supervisor.get("s1")
        ctrl.binding = replace(ctrl.binding)  # another binding, by identity

    def permission(args, ctx):  # type: ignore[no-untyped-def]
        judged.append("judged")
        if len(judged) == 2:
            move()  # during the first recheck
        return Verdict("ask", f"Asked {len(judged)}.", (f"scope:{len(judged)}",))

    @tool(permission=permission)
    async def push() -> str:
        """Push."""
        runs.append("push")
        return "pushed"

    async def review(request, ctx):  # type: ignore[no-untyped-def]
        move()
        return "allow"  # for a mode that no longer stands

    agent = Agent(
        name="bot",
        model=ScriptedProvider([call("push", {}, call_id="c1"), text("done")]),
        tools=[push],
        approval_handler=review,
    )
    app = _app(agent)
    async with _client(app) as ac:
        task, lines = _start(ac)
        await _wait_run(ac, "s1", status="blocked_on_approval")
        await ac.post(
            "/api/chat/approve",
            json={
                "session_id": "s1",
                "call_id": "c1",
                "decision": "approve",
                "remember": True,
            },
        )
        await asyncio.wait_for(task, timeout=5)
        grants = (await ac.get("/api/sessions/s1/grants")).json()
    assert len(judged) == 3 and runs == ["push"]
    (card,) = _frames(lines, "approval_required")
    assert (card["reason"], card["scopes"]) == ("Asked 3.", ["scope:3"])
    # "Always allow" remembers what the card offered.
    assert [g["scope"] for g in grants] == ["scope:3"]
    assert _frames(lines, "approval_resolved") == [
        {"id": "c1", "approved": True, "cause": "user"}
    ]


async def test_a_stop_with_a_switch_during_the_review_judges_nothing_again() -> None:
    # Stopped: the call will not run whatever the new mode says, so it is not
    # judged again before the stop answers it.
    app: Any = None
    judged: list[str] = []
    runs: list[str] = []

    def permission(args, ctx):  # type: ignore[no-untyped-def]
        judged.append("judged")
        return Verdict("ask", "Asks.")

    @tool(permission=permission)
    async def push() -> str:
        """Push."""
        runs.append("push")  # pragma: no cover
        return "pushed"

    async def review(request, ctx):  # type: ignore[no-untyped-def]
        ctrl = app.state.deps.supervisor.get("s1")
        ctrl.binding = replace(ctrl.binding)
        ctrl.cancel_run(user=True)
        return "allow"

    agent = Agent(
        name="bot",
        model=ScriptedProvider([call("push", {}, call_id="c1"), text("done")]),
        tools=[push],
        approval_handler=review,
    )
    app = _app(agent)
    async with _client(app) as ac:
        task, lines = _start(ac)
        await asyncio.wait_for(task, timeout=5)
    assert judged == ["judged"] and runs == []
    assert _frames(lines, "approval_resolved") == []


# --------------------------------------------------- a reused call id ---


async def test_each_turn_keeps_its_own_settlement_under_a_reused_id() -> None:
    runs: list[str] = []
    answers = iter(["allow", "ask"])

    async def review(request, ctx):  # type: ignore[no-untyped-def]
        return next(answers)

    agent = _agent(
        review,
        runs,
        call("push", {}, call_id="c1"),
        text("first"),
        call("push", {}, call_id="c1"),
        text("second"),
    )
    async with _client(_app(agent)) as ac:
        task, lines = _start(ac)
        await asyncio.wait_for(task, timeout=5)
        assert (await _approvals(ac))["c1"]["cause"] == "reviewer"
        task, lines2 = _start(ac, "again")
        await _wait_run(ac, "s1", status="blocked_on_approval")
        await _approve(ac, "deny")
        await asyncio.wait_for(task, timeout=5)
        c1 = (await _approvals(ac))["c1"]
    assert _frames(lines, "approval_resolved")[0]["cause"] == "reviewer"
    assert len(_frames(lines2, "approval_required")) == 1
    assert (c1["outcome"], c1["cause"]) == ("deny", "user")  # the last one kept
    assert runs == ["push"]
