"""Chats in several directories: ``WorkspaceSwitch(roots=..., general=...,
agent_for=...)``, the ``/api/workspaces`` list, and binding chats from before
chats had a directory.

A chat is bound to a directory when it is created and keeps it; every run
checks it against the server's constraints first (refused, never moved), and
everything a run reads or creates — attachments, the Files panel, subagent
tasks, spawned chats, schedule fires — works in that directory.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent  # noqa: E402
from lovia.exceptions import UserError  # noqa: E402
from lovia.web import WorkspaceSwitch, create_app  # noqa: E402
from lovia.web.store import ChatStore, ScheduleRow  # noqa: E402
from lovia.web.workspaces import ChatBinding  # noqa: E402
from lovia.workspace import Workspace, workspace_of  # noqa: E402
from lovia.workspace.workspace import with_workspace  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402

_WRITE = call("write_file", {"path": "out.txt", "content": "hi"})


@pytest.fixture
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    """``(launch, other)``: the agent's own directory and another one."""
    launch, other = tmp_path / "launch", tmp_path / "other"
    launch.mkdir()
    other.mkdir()
    return launch, other


def _agent(root: Path, script: list, **kw: Any) -> Agent:
    return Agent(
        name="bot",
        model=ScriptedProvider(script),
        plugins=[Workspace.local(str(root))],
        **kw,
    )


def _client(
    agent: Agent, switch: WorkspaceSwitch | None, store: ChatStore | None = None
) -> TestClient:
    app = create_app(
        agent, store=store or ChatStore.in_memory(), titles=False, workspaces=switch
    )
    return TestClient(app)


async def _until(predicate: Any, timeout: float = 5.0) -> None:
    async def loop() -> None:
        while not await predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(loop(), timeout)


# ------------------------------------------------------------ the switch -


def test_roots_resolve_and_bound_what_a_chat_may_open(tmp_path: Path) -> None:
    allowed = tmp_path / "repos"
    switch = WorkspaceSwitch(roots=[str(allowed)], general=tmp_path / "g")
    own = tmp_path / "own"
    assert switch.roots == (allowed.resolve(),)
    assert switch.refusal(allowed / "x", own) is None  # under a root
    assert switch.refusal(own, own) is None  # the agent's own
    assert switch.refusal((tmp_path / "g").resolve(), own) is None  # general
    why = switch.refusal(tmp_path / "elsewhere", own)
    assert why is not None and "only directories under" in why
    fixed = WorkspaceSwitch(roots=None)
    assert "keeps every chat in" in (fixed.refusal(tmp_path / "x", own) or "")
    assert WorkspaceSwitch().refusal(tmp_path / "anything", own) is None
    with pytest.raises(UserError, match="list"):
        WorkspaceSwitch(roots=str(allowed))  # type: ignore[arg-type]


def test_a_none_mode_keeps_the_agent_policy_moved_to_the_chat_dir(
    dirs: tuple[Path, Path],
) -> None:
    launch, other = dirs
    base = Workspace.local(str(launch), mode="readonly", denied_paths=("secret/**",))
    moved = WorkspaceSwitch().workspace(Agent(name="a", plugins=[base]), other, None)
    assert moved.root == str(other)
    assert moved.policy == base.policy


# -------------------------------------------------------- new chats & runs -


def test_a_new_chat_works_in_the_directory_it_picked(dirs: tuple[Path, Path]) -> None:
    launch, other = dirs
    agent = _agent(launch, [_WRITE, text("done")])
    with _client(agent, WorkspaceSwitch()) as c:
        res = c.post(
            "/api/chat",
            json={
                "message": "go",
                "workspace_root": str(other),
                "workspace_mode": "coding",
            },
        )
        assert res.status_code == 200, res.text
        sid = res.json()["session_id"]
        assert c.get(f"/api/sessions/{sid}").json()["workspace_root"] == (
            other.resolve().as_posix()
        )
        (listed,) = [s for s in c.get("/api/sessions").json() if s["id"] == sid]
        assert listed["workspace_root"] == other.resolve().as_posix()
        roots = [w["root"] for w in c.get("/api/workspaces").json()["workspaces"]]
        assert other.resolve().as_posix() in roots  # used → listed
    assert (other / "out.txt").read_text() == "hi"
    assert not (launch / "out.txt").exists()


def test_a_new_chat_defaults_to_the_agent_directory(dirs: tuple[Path, Path]) -> None:
    launch, _ = dirs
    with _client(_agent(launch, [text("hi")]), WorkspaceSwitch()) as c:
        sid = c.post("/api/chat", json={"message": "go"}).json()["session_id"]
        detail = c.get(f"/api/sessions/{sid}").json()
        assert detail["workspace_root"] == launch.resolve().as_posix()


@pytest.mark.parametrize(
    ("ask", "status", "code"),
    [
        ("relative/dir", 400, "invalid_request"),
        ("{other}/missing", 409, "workspace_missing"),
        ("{elsewhere}", 409, "workspace_not_allowed"),
    ],
)
def test_a_refused_directory_writes_nothing(
    tmp_path: Path, dirs: tuple[Path, Path], ask: str, status: int, code: str
) -> None:
    launch, other = dirs
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    switch = WorkspaceSwitch(roots=[str(other)])
    store = ChatStore.in_memory()
    with _client(_agent(launch, [text("never")]), switch, store) as c:
        res = c.post(
            "/api/chat",
            json={
                "message": "go",
                "session_id": "s1",
                "workspace_root": ask.format(other=other, elsewhere=elsewhere),
            },
        )
        assert res.status_code == status, res.text
        assert res.json()["detail"]["code"] == code
        assert c.get("/api/sessions").json() == []


def test_a_server_without_a_switch_refuses_a_directory(
    dirs: tuple[Path, Path],
) -> None:
    launch, other = dirs
    with _client(_agent(launch, []), None) as c:
        res = c.post("/api/chat", json={"message": "go", "workspace_root": str(other)})
        assert res.status_code == 400


def test_a_chat_in_a_directory_the_server_no_longer_allows_is_refused(
    tmp_path: Path, dirs: tuple[Path, Path]
) -> None:
    launch, other = dirs
    db = tmp_path / "chat.db"
    with _client(
        _agent(launch, [text("one")]), WorkspaceSwitch(), ChatStore.sqlite(db)
    ) as c:
        sid = c.post(
            "/api/chat", json={"message": "go", "workspace_root": str(other)}
        ).json()["session_id"]
    # The same chats (a restart: one store per server) under a server locked
    # to its own directory.
    agent = _agent(launch, [_WRITE, text("never")])
    with _client(agent, WorkspaceSwitch(roots=None), ChatStore.sqlite(db)) as c:
        res = c.post("/api/chat", json={"message": "again", "session_id": sid})
        assert res.status_code == 409
        assert res.json()["detail"]["code"] == "workspace_not_allowed"
        # Nor do its files show.
        res = c.post("/api/workspace/changes", params={"session_id": sid}, json={})
        assert res.status_code == 409
    assert not (launch / "out.txt").exists() and not (other / "out.txt").exists()


def test_the_general_directory_is_created_on_first_use(
    tmp_path: Path, dirs: tuple[Path, Path]
) -> None:
    launch, _ = dirs
    general = tmp_path / "home" / ".lovia" / "workspace"
    switch = WorkspaceSwitch(roots=None, general=general)
    with _client(_agent(launch, [_WRITE, text("ok")]), switch) as c:
        items = c.get("/api/workspaces").json()["workspaces"]
        assert [i["kind"] for i in items] == ["default", "general"]
        assert not general.exists()  # listed, not made
        res = c.post(
            "/api/chat", json={"message": "go", "workspace_root": str(general)}
        )
        assert res.status_code == 200, res.text
    assert (general / "out.txt").is_file()


def test_attachments_resolve_in_the_draft_directory(dirs: tuple[Path, Path]) -> None:
    # A workspace file attached from the Files panel is looked up in the
    # directory the draft picked; an upload lands in neither directory.
    launch, other = dirs
    (other / "notes.txt").write_text("hello")
    provider = ScriptedProvider([text("seen")])
    agent = Agent(name="bot", model=provider, plugins=[Workspace.local(str(launch))])
    sid = uuid.uuid4().hex
    with _client(agent, WorkspaceSwitch()) as c:
        up = c.post(
            f"/api/sessions/{sid}/attachments",
            files={"file": ("pasted.txt", b"hi", "text/plain")},
        )
        assert up.status_code == 200, up.text
        res = c.post(
            "/api/chat",
            json={
                "message": "read it",
                "session_id": sid,
                "workspace_root": str(other),
                "attachments": [
                    {"path": "notes.txt", "mime": "text/plain", "kind": "file"},
                    {"name": "pasted.txt", "mime": "text/plain", "kind": "file"},
                ],
            },
        )
        assert res.status_code == 200, res.text
    sent = provider.calls[0][-1].content[-1].text
    assert "\nnotes.txt\n" in sent  # kept: it exists in the chat's directory
    assert f"{sid}/pasted.txt" in sent.replace("\\", "/")
    assert not (other / "uploads").exists() and not (launch / "uploads").exists()


def test_files_panel_reads_the_chat_directory(dirs: tuple[Path, Path]) -> None:
    launch, other = dirs
    (other / "here.txt").write_text("x")
    (launch / "there.txt").write_text("y")
    with _client(_agent(launch, [text("ok")]), WorkspaceSwitch()) as c:
        sid = c.post(
            "/api/chat", json={"message": "go", "workspace_root": str(other)}
        ).json()["session_id"]

        def listed(**scope: str) -> list[str]:
            body = {"paths": ["here.txt", "there.txt"]}
            res = c.post("/api/workspace/changes", params=scope, json=body)
            return [e["path"] for e in res.json()["files"]]

        assert listed(session_id=sid) == ["here.txt"]
        info = c.get("/api/workspace", params={"root": str(other)}).json()
        assert info["name"] == "other"
        assert listed() == ["there.txt"]


# ------------------------------------------------ what a run hands on -


def test_agent_for_gets_each_run_with_its_directory(dirs: tuple[Path, Path]) -> None:
    launch, other = dirs
    seen: list[Path] = []
    provider = ScriptedProvider([text("ok")])

    def agent_for(agent: Agent, root: Path) -> Agent:
        seen.append(root)
        # A workspace set here is replaced by the chat's.
        return with_workspace(
            agent.clone(instructions=f"project {root.name}"),
            Workspace.local(str(launch), mode="trusted"),
        )

    agent = Agent(name="bot", model=provider, plugins=[Workspace.local(str(launch))])
    store = ChatStore.in_memory()
    with _client(agent, WorkspaceSwitch(agent_for=agent_for), store) as c:
        res = c.post(
            "/api/chat",
            json={
                "message": "go",
                "workspace_root": str(other),
                "workspace_mode": "readonly",
            },
        )
        assert res.status_code == 200, res.text
    assert seen == [other.resolve()]
    system = provider.calls[0][0]
    assert "project other" in str(system.content)


async def test_a_subagent_task_works_in_its_parent_directory(
    dirs: tuple[Path, Path],
) -> None:
    from lovia import Subagents

    launch, other = dirs
    child = _agent(launch, [_WRITE, text("dug")]).clone(name="digger")
    parent = Agent(
        name="bot",
        model=ScriptedProvider([call("spawn_subagent", {"prompt": "dig"}), text("ok")]),
        plugins=[Workspace.local(str(launch)), Subagents(child)],
    )
    app = create_app(
        parent, store=ChatStore.in_memory(), titles=False, workspaces=WorkspaceSwitch()
    )
    deps = app.state.deps
    root = other.resolve().as_posix()
    await deps.store.upsert(
        "p", agent="bot", workspace_root=root, workspace_mode="coding"
    )
    await deps.supervisor.start(
        session_id="p",
        agent=parent,
        input="go",
        is_new=False,
        title_message=None,
        autostart=True,
    )

    async def task_done() -> bool:
        kids = await deps.store.list_children("p")
        if len(kids) != 1:
            return False
        run = await deps.store.latest_run_for(f"subagent:{kids[0].id}")
        return run is not None and run.status != "running"

    await _until(task_done)
    (task,) = await deps.store.list_children("p")
    assert task.workspace_root == root
    assert (other / "out.txt").is_file() and not (launch / "out.txt").exists()


async def test_a_schedule_fire_works_in_the_schedule_directory(
    dirs: tuple[Path, Path],
) -> None:
    from lovia.web.scheduler import Scheduler

    launch, other = dirs
    store = ChatStore.in_memory()
    app = create_app(
        _agent(launch, [_WRITE, text("done")]),
        store=store,
        titles=False,
        workspaces=WorkspaceSwitch(),
    )
    deps = app.state.deps
    now = time.time()
    root = other.resolve().as_posix()
    await store.add_schedule(
        ScheduleRow(
            id="sch",
            agent="bot",
            input="tick",
            session_id=None,
            trigger_kind="every",
            trigger_expr="3600",
            next_fire=now + 3600,
            active=True,
            last_session_id=None,
            created_at=now,
            updated_at=now,
            workspace_mode="coding",
            workspace_root=root,
        )
    )
    row = await store.get_schedule("sch")
    assert row is not None and row.workspace_root == root
    target = await Scheduler(deps).fire_now(row)
    assert target is not None

    async def finished() -> bool:
        return deps.supervisor.get(target) is None

    await _until(finished)
    meta = await store.get(target)
    assert meta is not None and meta.workspace_root == root
    assert (other / "out.txt").is_file()


def test_a_schedule_picks_its_directory_and_mode_like_a_new_chat(
    dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    launch, other = dirs
    c = _client(
        _agent(launch, []),
        WorkspaceSwitch(
            roots=[str(launch), str(other)],
            modes=("readonly", "coding"),
            default_mode="coding",
        ),
    )
    base = {"input": "tick", "trigger_kind": "every", "trigger_expr": "3600"}

    # No directory asked: none stored (the agent's own), the default mode.
    plain = c.post("/api/schedules", json=base).json()
    assert plain["workspace_root"] is None and plain["workspace_mode"] == "coding"

    made = c.post(
        "/api/schedules",
        json={**base, "workspace_root": str(other), "workspace_mode": "readonly"},
    )
    assert made.status_code == 200, made.text
    sid = made.json()["id"]
    assert made.json()["workspace_root"] == other.resolve().as_posix()
    assert made.json()["workspace_mode"] == "readonly"

    outside = {**base, "workspace_root": str(tmp_path)}
    assert c.post("/api/schedules", json=outside).status_code == 409
    wider = {**base, "workspace_mode": "trusted"}
    assert c.post("/api/schedules", json=wider).status_code == 400

    # A patch is checked the same way; a root left out is kept.
    moded = c.patch(f"/api/schedules/{sid}", json={"workspace_mode": "coding"}).json()
    assert moded["workspace_root"] == other.resolve().as_posix()
    assert moded["workspace_mode"] == "coding"
    patch_out = c.patch(f"/api/schedules/{sid}", json={"workspace_root": str(tmp_path)})
    assert patch_out.status_code == 409
    own = c.patch(f"/api/schedules/{sid}", json={"workspace_root": None}).json()
    assert own["workspace_root"] is None and own["workspace_mode"] == "coding"


def test_a_schedule_cannot_pick_a_directory_without_a_switch(
    dirs: tuple[Path, Path],
) -> None:
    launch, other = dirs
    c = _client(_agent(launch, []), None)
    base = {"input": "tick", "trigger_kind": "every", "trigger_expr": "3600"}
    plain = c.post("/api/schedules", json=base).json()
    assert plain["workspace_root"] is None and plain["workspace_mode"] is None
    asked = {**base, "workspace_root": str(other)}
    assert c.post("/api/schedules", json=asked).status_code == 400


def test_a_live_run_hands_on_its_directory(dirs: tuple[Path, Path]) -> None:
    from lovia.web.api.deps import RouterDeps

    launch, other = dirs
    deps = RouterDeps(agents={}, store=ChatStore.in_memory())
    deps.workspace_switch = WorkspaceSwitch()

    class _Ctrl:
        binding = ChatBinding(other.as_posix(), "readonly")

    deps.supervisor._controllers["s"] = _Ctrl()  # type: ignore[assignment]
    inherited = deps.inherited(deps.run_snapshot("s"), None)
    agent = _agent(launch, [])
    made = deps.new_chat_binding(agent, inherited.mode, inherited.root)
    assert made == ChatBinding(other.resolve().as_posix(), "readonly")


# --------------------------------------------------------- the list API -


def test_the_list_add_remove_and_complete(
    tmp_path: Path, dirs: tuple[Path, Path]
) -> None:
    launch, other = dirs
    (other / "alpha").mkdir()
    (other / "Beta").mkdir()
    (other / ".hidden").mkdir()
    (other / "afile").write_text("")
    with _client(_agent(launch, []), WorkspaceSwitch()) as c:
        listed = c.get("/api/workspaces").json()
        assert listed["default"] == launch.resolve().as_posix()
        assert listed["can_add"] is True and listed["roots"] is None
        added = c.post("/api/workspaces", json={"path": str(other)}).json()
        assert added["kind"] == "added" and added["name"] == "other"
        assert (
            c.post("/api/workspaces", json={"path": str(tmp_path / "nope")}).status_code
            == 404
        )
        # The agent's own is always there, never duplicated.
        again = c.post("/api/workspaces", json={"path": str(launch)}).json()
        assert again["kind"] == "default" and again["id"] is None
        roots = [w["root"] for w in c.get("/api/workspaces").json()["workspaces"]]
        assert roots.count(launch.resolve().as_posix()) == 1
        assert c.get("/api/workspaces/dirs", params={"path": f"{other}/"}).json() == [
            f"{other}/alpha",
            f"{other}/Beta",
        ]
        assert c.get("/api/workspaces/dirs", params={"path": f"{other}/b"}).json() == [
            f"{other}/Beta"
        ]
        assert c.get("/api/workspaces/dirs", params={"path": f"{other}/."}).json() == [
            f"{other}/.hidden"
        ]
        assert c.delete(f"/api/workspaces/{added['id']}").status_code == 200
        assert c.delete(f"/api/workspaces/{added['id']}").status_code == 404
        roots = [w["root"] for w in c.get("/api/workspaces").json()["workspaces"]]
        assert other.resolve().as_posix() not in roots


def test_a_listed_directory_takes_a_display_name(dirs: tuple[Path, Path]) -> None:
    launch, other = dirs
    with _client(_agent(launch, []), WorkspaceSwitch()) as c:

        def names() -> dict[str, str]:
            listed = c.get("/api/workspaces").json()["workspaces"]
            return {w["kind"]: w["name"] for w in listed}

        def rename(root: Path | str, name: str) -> Any:
            return c.patch("/api/workspaces", json={"root": str(root), "name": name})

        added = c.post("/api/workspaces", json={"path": str(other)}).json()
        renamed = rename(added["root"], "  API (staging) ").json()
        assert renamed["name"] == "API (staging)" and renamed["id"] == added["id"]
        # The agent's own takes one too, and stays the one always-listed entry.
        assert rename(launch.resolve().as_posix(), "Home").json()["kind"] == "default"
        assert names() == {"default": "Home", "added": "API (staging)"}
        # Empty goes back to the folder's own name.
        assert rename(added["root"], "").json()["name"] == "other"
        # Only what the list holds.
        assert rename(other / "nope", "x").status_code == 404


def test_completion_stays_within_the_allowed_trees(tmp_path: Path) -> None:
    repos = tmp_path / "srv" / "repos"
    (repos / "app").mkdir(parents=True)
    (tmp_path / "srv" / "etc").mkdir()
    launch = tmp_path / "launch"
    launch.mkdir()
    switch = WorkspaceSwitch(roots=[str(repos)])
    with _client(_agent(launch, []), switch) as c:
        listed = c.get("/api/workspaces").json()
        assert listed["roots"] == [repos.resolve().as_posix()]
        srv = c.get("/api/workspaces/dirs", params={"path": f"{tmp_path}/srv/"}).json()
        assert srv == [f"{tmp_path}/srv/repos"]  # on the way to a root only
        res = c.post("/api/workspaces", json={"path": str(tmp_path / "srv" / "etc")})
        assert res.json()["detail"]["code"] == "workspace_not_allowed"
    with _client(_agent(launch, []), WorkspaceSwitch(roots=None)) as c:
        assert c.get("/api/workspaces").json()["can_add"] is False
        assert c.get("/api/workspaces/dirs", params={"path": "/"}).json() == []


def test_without_a_switch_there_is_no_list(dirs: tuple[Path, Path]) -> None:
    launch, _ = dirs
    with _client(_agent(launch, []), None) as c:
        assert c.get("/api/workspaces").status_code == 404
        assert c.get("/api/info").json()["features"]["workspace_switch"] is False


# ---------------------------------------------- chats from before roots -


async def test_associating_binds_only_unbound_chats_once(
    dirs: tuple[Path, Path],
) -> None:
    launch, other = dirs
    store = ChatStore.in_memory()
    await store.upsert("old1", agent="bot")
    await store.upsert("old2", agent="bot")
    await store.upsert("new", agent="bot", workspace_root=launch.as_posix())
    with _client(_agent(launch, []), WorkspaceSwitch(), store) as c:
        res = c.post(
            "/api/sessions/associate",
            json={"session_ids": ["old1", "new", "gone"], "root": str(other)},
        )
        assert res.status_code == 200, res.text
        assert res.json() == {
            "associated": ["old1"],
            "root": other.resolve().as_posix(),
        }
        res = c.patch("/api/sessions/old2", json={"workspace_root": str(other)})
        assert res.json()["workspace_root"] == other.resolve().as_posix()
        res = c.patch("/api/sessions/old2", json={"workspace_root": str(launch)})
        assert res.json()["detail"]["code"] == "workspace_fixed"
        refused = c.post(
            "/api/sessions/associate",
            json={"session_ids": ["new"], "root": "relative"},
        )
        assert refused.status_code == 400
    meta = await store.get("new")
    assert meta is not None and meta.workspace_root == launch.as_posix()


@pytest.mark.parametrize("roots", ["any", None])
async def test_a_message_to_an_unlinked_chat_waits_for_a_directory(
    dirs: tuple[Path, Path], roots: str | None
) -> None:
    launch, other = dirs
    store = ChatStore.in_memory()
    await store.upsert("old", agent="bot")  # from before chats had a directory
    agent = _agent(launch, [_WRITE, text("done")])
    with _client(agent, WorkspaceSwitch(roots=roots), store) as c:
        res = c.post("/api/chat", json={"message": "go", "session_id": "old"})
        if roots is None:
            # One fixed directory: nothing to ask — it runs where it always did.
            assert res.status_code == 200, res.text
            assert (launch / "out.txt").is_file()
            return
        assert res.json()["detail"]["code"] == "workspace_unassociated"
        assert not (launch / "out.txt").exists()
        c.patch("/api/sessions/old", json={"workspace_root": str(other)})
        res = c.post("/api/chat", json={"message": "go", "session_id": "old"})
        assert res.status_code == 200, res.text
    assert (other / "out.txt").is_file()


def test_without_a_switch_a_chat_stored_elsewhere_is_refused_not_moved(
    tmp_path: Path, dirs: tuple[Path, Path]
) -> None:
    launch, other = dirs
    db = tmp_path / "chat.db"
    with _client(
        _agent(launch, [text("one"), text("two")]),
        WorkspaceSwitch(),
        ChatStore.sqlite(db),
    ) as c:
        sid = c.post(
            "/api/chat", json={"message": "go", "workspace_root": str(other)}
        ).json()["session_id"]
        here = c.post("/api/chat", json={"message": "go"}).json()["session_id"]
    # The same chats on a server that dropped workspaces=.
    agent = _agent(launch, [_WRITE, text("done")])
    with _client(agent, None, ChatStore.sqlite(db)) as c:
        res = c.post("/api/chat", json={"message": "again", "session_id": sid})
        assert res.json()["detail"]["code"] == "workspace_not_allowed"
        assert not (launch / "out.txt").exists()
        # One stored in the agent's own directory carries on.
        res = c.post("/api/chat", json={"message": "again", "session_id": here})
        assert res.status_code == 200, res.text
    assert (launch / "out.txt").is_file()


async def test_hooks_see_the_directory_the_run_works_in(
    dirs: tuple[Path, Path],
) -> None:
    from lovia import Subagents
    from lovia.web.scheduler import Scheduler

    launch, other = dirs
    seen: dict[str, str] = {}

    def hook(trigger: Any) -> None:
        seen[trigger.source.split(":")[0]] = workspace_of(trigger.agent).root

    child = _agent(launch, [text("dug")]).clone(name="digger")
    parent = Agent(
        name="bot",
        model=ScriptedProvider([call("spawn_subagent", {"prompt": "dig"}), text("ok")]),
        plugins=[Workspace.local(str(launch)), Subagents(child)],
    )
    store = ChatStore.in_memory()
    app = create_app(
        parent,
        store=store,
        titles=False,
        workspaces=WorkspaceSwitch(),
        run_deps=hook,
    )
    deps = app.state.deps
    root = other.resolve().as_posix()
    now = time.time()
    await store.add_schedule(
        ScheduleRow(
            id="sch",
            agent="bot",
            input="tick",
            session_id=None,
            trigger_kind="every",
            trigger_expr="3600",
            next_fire=now + 3600,
            active=True,
            last_session_id=None,
            created_at=now,
            updated_at=now,
            workspace_root=root,
        )
    )
    row = await store.get_schedule("sch")
    assert row is not None
    target = await Scheduler(deps).fire_now(row)
    assert target is not None

    async def spawned() -> bool:
        return "subagent" in seen

    await _until(spawned)  # the fire's run spawned a task: its hook too
    assert seen["schedule"] == root
    assert seen["subagent"] == root


async def test_linking_a_chat_under_a_live_run_elsewhere_is_refused(
    dirs: tuple[Path, Path],
) -> None:
    from lovia.web.api.deps import RouterDeps

    launch, other = dirs
    store = ChatStore.in_memory()
    await store.upsert("old", agent="bot")  # no directory yet
    deps = RouterDeps(agents={"bot": _agent(launch, [])}, store=store)
    deps.workspace_switch = WorkspaceSwitch()

    class _Ctrl:  # a schedule fire running the chat in the agent's own
        binding = ChatBinding(launch.resolve().as_posix(), None)

    deps.supervisor._controllers["old"] = _Ctrl()  # type: ignore[assignment]
    from lovia.web.errors import WebError

    with pytest.raises(WebError) as refused:
        await deps.associate(["old"], str(other))
    assert refused.value.code == "run_active"
    assert (await store.get("old")).workspace_root is None  # type: ignore[union-attr]
    # Linking it to the directory the run already works in is fine.
    _, bound = await deps.associate(["old"], str(launch))
    assert list(bound) == ["old"]


async def test_store_migrates_the_schedule_root_and_list(tmp_path: Path) -> None:
    store = ChatStore.sqlite(tmp_path / "chat.db")
    row = await store.touch_workspace("/a/b")
    assert (row.root, row.name) == ("/a/b", "b")
    later = await store.touch_workspace("/a/b")
    assert later.id == row.id and later.last_used_at >= row.last_used_at
    assert [w.root for w in await store.list_workspaces()] == ["/a/b"]
    assert await store.remove_workspace(row.id) is True
    assert await store.list_workspaces() == []
