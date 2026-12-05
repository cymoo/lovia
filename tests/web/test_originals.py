"""File originals: before a turn's first write of a file, what it held is kept
as a version, under the top chat — for the chat's own runs and for every kind
of task it spawns; the limits that bound the store; and the directory no
agent may write."""

from __future__ import annotations

import gzip
import os
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent, Subagents  # noqa: E402
from lovia.approvals import Verdict  # noqa: E402
from lovia.reliability import RetryPolicy  # noqa: E402
from lovia.transcript import InputEntry, TranscriptEntry  # noqa: E402
from lovia.web import create_app  # noqa: E402
from lovia.web import originals as originals_module  # noqa: E402
from lovia.web.builder import Deployment, resolve_workspace  # noqa: E402
from lovia.web.config import (  # noqa: E402
    AssistantConfig,
    ConfigRuntime,
    LoadedConfig,
    WebConfig,
    storage,
)
from lovia.web.config import runtime as runtime_module  # noqa: E402
from lovia.web.default import default_app  # noqa: E402
from lovia.web.originals import (  # noqa: E402
    FileOriginals,
    Originals,
    RunFacts,
    Version,
    _turn,
    file_key,
    run_facts,
)
from lovia.web.store import ChatStore  # noqa: E402
from lovia.workspace import Workspace  # noqa: E402
from lovia.workspace.types import DirEntry, FileBytes  # noqa: E402

from ..scripted_provider import call, text  # noqa: E402
from .test_interrupted_runs import _Flaky, _gateway_down, _stream  # noqa: E402
from .test_message_refs import _detail_refs  # noqa: E402
from .test_subagent_fork import FORK, _Model, _settled  # noqa: E402
from .test_supervisor import _client  # noqa: E402
from .test_web import _app  # noqa: E402


def _write(path: str, content: str) -> Any:
    return call("write_file", {"path": path, "content": content})


async def _contents(store: Originals, chat: str, key: str) -> list[bytes | None]:
    entry = await store.entry(chat, key)
    assert entry is not None
    return [await store.content(chat, v) if v.kept else None for v in entry.versions]


def _served_bot(
    tmp_path: Path, script: list[Any], mode: Any = "coding", **kw: Any
) -> tuple[Any, Originals]:
    """A create_app bot whose writes keep originals, in ``tmp_path/ws`` (which
    holds ``a.txt``: "old") in workspace mode ``mode``."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("old")
    deps: list[Any] = []
    plugin = FileOriginals(
        Originals(tmp_path / "db.originals"),
        run_facts(lambda: deps[0] if deps else None),
    )
    agent = Agent(
        name="bot",
        model=_Flaky(script),
        workspace=Workspace.local(str(ws), mode=mode),
        plugins=[plugin],
    )
    app = _app(agent, **kw)
    deps.append(app.state.deps)
    return app, plugin.store


def _key(app: Any, path: str) -> str:
    (agent,) = app.state.deps.agents.values()
    return file_key(Path(agent.workspace.root).resolve().as_posix(), path)


# --------------------------------------------------------------------------- #
# what a turn keeps
# --------------------------------------------------------------------------- #


async def test_a_turns_first_write_keeps_the_old_content_and_only_that(
    tmp_path: Path,
) -> None:
    app, store = _served_bot(
        tmp_path,
        [
            _write("a.txt", "new"),
            call("edit_file", {"path": "a.txt", "old": "new", "new": "newer"}),
            text("ok"),
            _write("./a.txt", "third"),
            text("ok again"),
        ],
    )
    sid = uuid.uuid4().hex
    async with _client(app) as ac:
        await _stream(
            ac, "/api/chat/stream", json={"message": "one", "session_id": sid}
        )
        await _stream(
            ac, "/api/chat/stream", json={"message": "two", "session_id": sid}
        )
        refs = await _detail_refs(ac, sid)
    key = _key(app, "a.txt")
    # The hook ran before the tool body: the old content, not the new.
    assert await _contents(store, sid, key) == [b"old", b"newer"]
    (entry,) = (await store.entries(sid)).values()
    assert entry.path == "a.txt"
    # Each version is named by its message's ref and its opening words.
    assert [v.turn for v in entry.versions] == refs
    assert [v.label for v in entry.versions] == ["one", "two"]
    assert not any(v.task for v in entry.versions)


async def test_a_new_file_is_recorded_as_not_there_before(tmp_path: Path) -> None:
    app, store = _served_bot(
        tmp_path, [_write("b.txt", "hello"), _write("b.txt", "again"), text("ok")]
    )
    sid = uuid.uuid4().hex
    async with _client(app) as ac:
        await _stream(ac, "/api/chat/stream", json={"message": "go", "session_id": sid})
    (entry,) = (await store.entries(sid)).values()
    (version,) = entry.versions
    assert (version.existed, version.kept, version.sha) == (False, False, None)


async def test_a_new_file_is_one_file_however_the_turn_spells_it(
    tmp_path: Path,
) -> None:
    # Created as ./c.txt, then written as c.txt and by its absolute path: the
    # draft the assistant wrote first is no "before" of this turn.
    absolute = (tmp_path / "ws" / "c.txt").as_posix()
    app, store = _served_bot(
        tmp_path,
        [
            _write("./c.txt", "draft"),
            _write("c.txt", "second"),
            _write(absolute, "third"),
            text("ok"),
        ],
    )
    sid = uuid.uuid4().hex
    async with _client(app) as ac:
        await _stream(ac, "/api/chat/stream", json={"message": "go", "session_id": sid})
    (entry,) = (await store.entries(sid)).values()
    assert entry.path == "c.txt"
    (version,) = entry.versions
    assert (version.existed, version.kept, version.sha) == (False, False, None)


async def test_a_message_continuing_an_interrupted_run_gets_its_own_version(
    tmp_path: Path,
) -> None:
    app, store = _served_bot(
        tmp_path,
        [_write("a.txt", "v1"), _gateway_down(), _write("a.txt", "v2"), text("done")],
        store=ChatStore.in_memory(),
        retry=RetryPolicy(max_attempts=1),
    )
    sid = uuid.uuid4().hex
    async with _client(app) as ac:
        evs = await _stream(
            ac, "/api/chat/stream", json={"message": "start", "session_id": sid}
        )
        assert [e for e, _ in evs][-1] == "error"
        await _stream(
            ac, "/api/chat/stream", json={"message": "go on", "session_id": sid}
        )
        refs = await _detail_refs(ac, sid)
    (entry,) = (await store.entries(sid)).values()
    # One run, two messages: same run id, two refs.
    assert [v.turn for v in entry.versions] == refs
    assert refs[0].split(":")[0] == refs[1].split(":")[0]
    assert await _contents(store, sid, _key(app, "a.txt")) == [b"old", b"v1"]


async def test_a_resend_after_a_rewind_gets_its_own_version(tmp_path: Path) -> None:
    # The resent message takes the cut one's place among the chat's turns;
    # it is a new run, so not its identity.
    app, store = _served_bot(
        tmp_path,
        [_write("a.txt", "v1"), text("ok"), _write("a.txt", "v2"), text("ok")],
    )
    sid = uuid.uuid4().hex
    async with _client(app) as ac:
        await _stream(ac, "/api/chat/stream", json={"message": "go", "session_id": sid})
        res = await ac.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 0})
        assert res.status_code == 200, res.text
        await _stream(ac, "/api/chat/stream", json={"message": "go", "session_id": sid})
    (entry,) = (await store.entries(sid)).values()
    turns = [v.turn for v in entry.versions]
    assert len(set(turns)) == 2 and all(t.endswith(":0") for t in turns)
    assert await _contents(store, sid, _key(app, "a.txt")) == [b"old", b"v1"]


def _user(content: str, origin: str | None = "user") -> InputEntry:
    return InputEntry(role="user", content=content, origin=origin)


def test_a_turn_is_the_runs_newest_message_a_report_starts_none() -> None:
    system = InputEntry(role="system", content="sys")
    history: list[TranscriptEntry] = [system, _user("earlier")]
    # A steer is a turn of its own; a task's report is not.
    run = [_user("first"), _user("steer"), _user("report", "subagent")]
    assert _turn([*history, *run], 1) == (1, run[1])
    # Numbered among all the run's user inputs, as message refs are.
    run = [_user("report", "subagent"), _user("then this")]
    assert _turn([*history, *run], 1) == (1, run[1])
    # A run started by a report alone belongs to it.
    run = [_user("report", "process")]
    assert _turn([*history, *run], 1) == (0, run[0])
    assert _turn(history, 1) is None


# --------------------------------------------------------------------------- #
# reading under the run's policy
# --------------------------------------------------------------------------- #


class _Session:
    """A workspace session whose verdict and file a test sets."""

    def __init__(
        self,
        action: str,
        *,
        size: int = 3,
        deferred: bool = False,
        read_path: str = "dir/a.txt",
    ):
        self.action, self.size, self.deferred = action, size, deferred
        self.read_path = read_path
        self.reads = 0

    def decide_path(self, path: str, *, write: bool = False) -> Any:
        verdict = Verdict(self.action)  # type: ignore[arg-type]
        if not self.deferred:
            return verdict

        async def later() -> Verdict:
            return verdict

        return later()

    async def stat(self, path: str) -> DirEntry:
        return DirEntry(path="dir/a.txt", is_dir=False, size=self.size)

    async def read_bytes(self, path: str, **_kw: Any) -> FileBytes:
        self.reads += 1
        return FileBytes(path=self.read_path, data=b"old")


CHAT = "c" * 32


async def _capture(tmp_path: Path, session: _Session) -> tuple[Originals, Any]:
    store = Originals(tmp_path / "o")
    plugin = FileOriginals(store, run_facts(lambda: None))
    run = RunFacts(CHAT, "/ws", 0)
    # Twice in one turn: whatever the first stored, the second adds nothing.
    for _ in range(2):
        await plugin._capture(session, run, "a.txt", Version(turn="r:0"))  # type: ignore[arg-type]
    return store, await store.entries(CHAT)


@pytest.mark.parametrize("deferred", [False, True])
async def test_a_file_is_read_only_when_reading_it_is_plainly_allowed(
    tmp_path: Path, deferred: bool
) -> None:
    session = _Session("ask", deferred=deferred)
    _, entries = await _capture(tmp_path, session)
    (entry,) = entries.values()
    assert session.reads == 0
    # Known by the argument: the engine never resolved it.
    assert entry.path == "a.txt"
    (version,) = entry.versions
    assert (version.kept, version.reason) == (False, "not_allowed")
    # A remote session answers later; the read waits for it.
    session = _Session("allow", deferred=deferred)
    store, entries = await _capture(tmp_path / "2", session)
    assert await _contents(store, CHAT, file_key("/ws", "dir/a.txt")) == [b"old"]


async def test_a_file_over_the_read_limit_is_named_not_kept(tmp_path: Path) -> None:
    session = _Session("allow", size=originals_module.MAX_FILE_BYTES + 1)
    _, entries = await _capture(tmp_path, session)
    (version,) = entries[file_key("/ws", "dir/a.txt")].versions
    assert (version.kept, version.reason, session.reads) == (False, "too_large", 0)


async def test_a_file_that_moved_between_stat_and_read_is_not_kept(
    tmp_path: Path,
) -> None:
    session = _Session("allow", read_path="elsewhere.txt")
    _, entries = await _capture(tmp_path, session)
    (version,) = entries[file_key("/ws", "dir/a.txt")].versions
    assert (version.kept, version.reason) == (False, "read_error")


class _Ctrl:
    def __init__(self, root: str) -> None:
        self.binding = type("Binding", (), {"root": root})()
        self.grant_owner = (CHAT, None)
        self.history_runs: list[Any] = []


async def test_a_remote_workspace_is_named_with_its_host(tmp_path: Path) -> None:
    from lovia.run_context import RunContext

    async def facts_for(root: str) -> RunFacts | None:
        ctrl = _Ctrl(root)
        deps = type("Deps", (), {"supervisor": {CHAT: ctrl}})()
        ctx = RunContext(deps=None, entries=[], agent=Agent(name="a"), session_id=CHAT)
        return await run_facts(lambda: deps)(ctx)  # type: ignore[arg-type,return-value]

    remote = await facts_for("ssh://box//srv/app")
    local = await facts_for("/srv/app")
    assert remote is not None and local is not None
    assert remote.workspace == "ssh://box/srv/app" and local.workspace == "/srv/app"
    assert file_key(remote.workspace, "x") != file_key(local.workspace, "x")


# --------------------------------------------------------------------------- #
# every kind of task, under the top chat
# --------------------------------------------------------------------------- #


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Any]:
    """The default assistant (ConfigRuntime, as default_app builds it) on one
    model: ``serve(parent, task, customize=)``."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("old")
    models: dict[str, _Model] = {}
    clients: list[TestClient] = []
    monkeypatch.setattr(
        runtime_module, "provider_from_string", lambda m, **_: models[m]
    )

    def serve(
        parent: list[Any], task: list[Any], customize: Any = None, **assistant: Any
    ) -> Any:
        models["main-model"] = _Model("main-model", parent, task)
        path = storage.config_path(tmp_path / "home")
        config = WebConfig(
            assistant=AssistantConfig(memory=False, followups=False, **assistant)
        )
        loaded = LoadedConfig(config, path, storage.display_path(path), exists=False)
        runtime = ConfigRuntime(
            deployment=Deployment(
                workspace=str(tmp_path),
                home=tmp_path / "home",
                originals=tmp_path / "db.originals",
            ),
            loaded=loaded,
            store=ChatStore.in_memory(),
            customize=customize,
        )
        app = create_app({}, store=runtime.store, config_runtime=runtime, titles=False)
        client = TestClient(app, base_url="http://localhost").__enter__()
        clients.append(client)
        res = client.post(
            "/api/config/models",
            json={
                "name": "main",
                "model": "main-model",
                "base_url": "https://gw.example/v1",
                "api_key": "k",
            },
        )
        assert res.status_code == 201, res.text
        return client

    yield serve
    for client in clients:
        client.__exit__(None, None, None)


def _self_clone(agent: Agent[Any]) -> Agent[Any]:
    rest = [p for p in agent.plugins if not isinstance(p, Subagents)]
    return agent.clone(plugins=[*rest, Subagents()])


@pytest.mark.parametrize("kind", ["sub", "fork", "self"])
def test_each_kind_of_task_keeps_one_version_per_run_under_the_top_chat(
    served: Any, tmp_path: Path, kind: str
) -> None:
    from lovia.web import WorkspaceSwitch

    spawn = FORK if kind == "fork" else {"prompt": "dig into X"}
    client = served(
        [
            call("spawn_subagent", spawn),
            text("spawned"),
            text("noted"),
            # The task, continued: a run of its own in its chat.
            call("send_to_subagent", {"id": "t1", "message": "and more"}),
            text("asked"),
            text("noted again"),
        ],
        [_write("a.txt", "v1"), _write("a.txt", "v1b"), text("first")]
        + [_write("a.txt", "v2"), text("second")],
        customize=_self_clone if kind == "self" else None,
    )
    deps = client.app.state.deps
    if kind == "self":
        # As default_app has it: a self-clone is made again under a switch.
        runtime = deps.config_runtime
        deps.workspace_switch = WorkspaceSwitch(
            roots=None, build=runtime.workspace_for, agent_for=runtime.agent_for
        )
    sid = client.post("/api/chat", json={"message": "look into X"}).json()["session_id"]
    _settled(client, sid, 1)
    assert (
        client.post(
            "/api/chat", json={"message": "more", "session_id": sid}
        ).status_code
        == 200
    )
    task = _settled(client, sid, 2)

    store = deps.config_runtime.originals.store
    entries = client.portal.call(store.entries, sid)
    (entry,) = entries.values()
    assert [(v.task, v.label) for v in entry.versions] == [(True, "dig into X")] * 2
    key = file_key(tmp_path.resolve().as_posix(), "a.txt")
    assert client.portal.call(_contents, store, sid, key) == [b"old", b"v1b"]
    # Nothing under the task's own id.
    assert not (tmp_path / "db.originals" / task.id).exists()


def test_a_tasks_command_keeps_under_the_top_chat(served: Any, tmp_path: Path) -> None:
    client = served(
        [call("spawn_subagent", {"prompt": "count"}), text("spawned"), text("noted")],
        [call("shell", {"command": "printf v1 > a.txt"}), text("done")],
        mode="trusted",
    )
    sid = client.post("/api/chat", json={"message": "count it"}).json()["session_id"]
    task = _settled(client, sid, 1)
    store = client.app.state.deps.config_runtime.originals.store
    (entry,) = client.portal.call(store.entries, sid).values()
    (version,) = entry.versions
    assert (version.source, version.task, version.label) == ("shell", True, "count")
    key = file_key(tmp_path.resolve().as_posix(), "a.txt")
    assert client.portal.call(_contents, store, sid, key) == [b"old"]
    assert not (tmp_path / "db.originals" / task.id).exists()


def test_a_tasks_restore_file_puts_back_the_top_chats_version(
    served: Any, tmp_path: Path
) -> None:
    client = served(
        [
            _write("a.txt", "new"),
            call("spawn_subagent", {"prompt": "put a.txt back"}),
            text("spawned"),
            text("noted"),
        ],
        [call("restore_file", {"path": "a.txt"}), text("restored")],
    )
    sid = client.post("/api/chat", json={"message": "edit, then undo"}).json()
    task = _settled(client, sid["session_id"], 1)
    assert (tmp_path / "a.txt").read_text() == "old"
    # The viewer's history: the API lists the restore's version, as it does
    # after the UI's own.
    res = client.get("/api/originals", params={"session_id": sid["session_id"]})
    (entry,) = res.json()["entries"]
    assert [v["kind"] for v in entry["versions"]] == ["before_turn", "before_restore"]
    assert not (tmp_path / "db.originals" / task.id).exists()


# --------------------------------------------------------------------------- #
# the limits
# --------------------------------------------------------------------------- #


async def test_a_file_keeps_its_first_version_and_the_newest_ones(
    tmp_path: Path,
) -> None:
    store = Originals(tmp_path / "o")
    for i in range(originals_module.MAX_VERSIONS + 5):
        await store.add(CHAT, "/ws", "a.txt", Version(turn=f"r:{i}"), f"v{i}".encode())
    (entry,) = (await store.entries(CHAT)).values()
    turns = [v.turn for v in entry.versions]
    assert len(turns) == originals_module.MAX_VERSIONS
    assert turns[0] == "r:0" and turns[1] == "r:6" and turns[-1] == "r:24"
    # Content no version names any more is gone.
    blobs = {p.stem for p in (tmp_path / "o" / CHAT).glob("*.gz")}
    assert blobs == {v.sha for v in entry.versions}


async def test_a_turn_stores_one_before_turn_version_of_a_file(tmp_path: Path) -> None:
    store = Originals(tmp_path / "o")
    assert await store.add(CHAT, "/ws", "a", Version(turn="r:0"), b"x") is not None
    assert await store.add(CHAT, "/ws", "a", Version(turn="r:0"), b"y") is None
    # A chat id an API client chose names no folder.
    assert await store.add("mine", "/ws", "a", Version(turn="r:0"), b"x") is None
    assert not (tmp_path / "o" / "mine").exists()


async def test_the_quota_empties_old_versions_and_keeps_their_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Originals(tmp_path / "o")
    size = len(_blob())
    monkeypatch.setattr(originals_module, "MAX_CHAT_BYTES", 3 * size + size // 2)
    added: list[Version] = []
    for path, turn in [("a", "r:0"), ("b", "r:0"), ("a", "r:1"), ("a", "r:2")]:
        version = await store.add(
            CHAT, "/ws", path, Version(turn=turn), os.urandom(1000)
        )
        assert version is not None
        added.append(version)
    entries = await store.entries(CHAT)
    a = entries[file_key("/ws", "a")].versions
    b = entries[file_key("/ws", "b")].versions
    # Over by one: the oldest that is not a file's first goes.
    assert [v.kept for v in a] == [True, False, True]
    assert a[1].reason == "cleaned" and a[1].sha == added[2].sha
    assert b[0].kept
    with pytest.raises(FileNotFoundError):
        await store.content(CHAT, a[1])
    # Its record still says the turn kept the file: a second write in that
    # turn must not store what the assistant wrote as the original.
    assert await store.captured(CHAT, file_key("/ws", "a"), "r:1")
    assert await store.add(CHAT, "/ws", "a", Version(turn="r:1"), b"changed") is None
    # Then the firsts — but never the version just written.
    monkeypatch.setattr(originals_module, "MAX_CHAT_BYTES", size // 2)
    newest = await store.add(CHAT, "/ws", "c", Version(turn="r:3"), os.urandom(1000))
    assert newest is not None
    entries = await store.entries(CHAT)
    kept = [v for e in entries.values() for v in e.versions if v.kept]
    assert [v.id for v in kept] == [newest.id]


def _blob() -> bytes:
    return gzip.compress(os.urandom(1000))


async def test_content_must_match_its_record(tmp_path: Path) -> None:
    store = Originals(tmp_path / "o")
    version = await store.add(CHAT, "/ws", "a", Version(turn="r:0"), b"old")
    assert version is not None and await store.content(CHAT, version) == b"old"
    (tmp_path / "o" / CHAT / f"{version.sha}.gz").write_bytes(gzip.compress(b"bad"))
    with pytest.raises(ValueError):
        await store.content(CHAT, version)


async def test_the_sweep_drops_gone_and_idle_chats(tmp_path: Path) -> None:
    store = Originals(tmp_path / "o")
    gone, idle, live = "a" * 32, "b" * 32, "c" * 32
    for chat in (gone, idle, live):
        await store.add(chat, "/ws", "x", Version(turn="r:0"), b"x")
    (tmp_path / "o" / "not-a-chat").mkdir()
    now = time.time()
    old = now - originals_module.EXPIRE_AFTER - 1
    active = {idle: old, live: now - 60}
    for chat in (gone, idle):
        os.utime(tmp_path / "o" / chat, (old, old))

    async def last_active(chat: str) -> float | None:
        return active.get(chat)

    await store.sweep(last_active, now=now)
    names = sorted(p.name for p in (tmp_path / "o").iterdir())
    assert names == [".gitignore", live, "not-a-chat"]


async def test_a_directory_written_lately_outlives_an_idle_chat_row(
    tmp_path: Path,
) -> None:
    # Work went on in a task, or an approval was answered after a long wait:
    # the top chat's row is old, its directory was just written.
    store = Originals(tmp_path / "o")
    await store.add(CHAT, "/ws", "x", Version(turn="r:0"), b"x")
    now = time.time()

    async def last_active(chat: str) -> float | None:
        return now - originals_module.EXPIRE_AFTER - 1

    await store.sweep(last_active, now=now)
    assert (tmp_path / "o" / CHAT).is_dir()


async def test_the_root_is_never_committed(tmp_path: Path) -> None:
    store = Originals(tmp_path / "o")
    await store.add(CHAT, "/ws", "a", Version(turn="r:0"), b"old")
    assert "*" in (tmp_path / "o" / ".gitignore").read_text().splitlines()


# --------------------------------------------------------------------------- #
# the directory no agent may write
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("mode", ["coding", "trusted"])
async def test_the_originals_directory_is_denied_wherever_it_is(
    tmp_path: Path, mode: str
) -> None:
    inside = tmp_path / "lovia.db.originals"  # a database in the workspace
    outside = tmp_path.parent / f"{tmp_path.name}-elsewhere.originals"
    # A path the deny rule's glob would read as a pattern, not as itself.
    globby = tmp_path / "Work [2026]*?" / "lovia.db.originals"
    for root in (inside, outside, globby):
        deployment = Deployment(
            workspace=str(tmp_path), home=tmp_path / "h", originals=root
        )
        workspace = resolve_workspace(deployment, AssistantConfig(mode=mode))
        assert workspace is not None
        session = await workspace.open()
        try:
            target = (root / CHAT / "k.json").as_posix()
            assert session.decide_path(target, write=True).action == "deny"
            assert session.decide_path(target).action == "deny"
        finally:
            await session.close()


def test_default_app_keeps_originals_beside_its_database(tmp_path: Path) -> None:
    app = default_app(
        home=tmp_path / "home", workspace=tmp_path, db_path=tmp_path / "x.db"
    )
    runtime = app.state.deps.config_runtime
    root = (tmp_path / "x.db.originals").absolute()
    assert runtime.deployment.originals == root
    assert runtime.originals is not None and runtime.originals.store.root == root


def test_default_app_can_keep_no_originals(tmp_path: Path) -> None:
    app = default_app(
        home=tmp_path / "home",
        workspace=tmp_path,
        db_path=tmp_path / "x.db",
        originals=False,
    )
    runtime = app.state.deps.config_runtime
    assert runtime.originals is None and runtime.deployment.originals is None
    workspace = resolve_workspace(runtime.deployment)
    assert workspace is not None
    assert not any("originals" in p for p in workspace.policy.denied_paths)
