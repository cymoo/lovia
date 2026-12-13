"""File originals over HTTP: a chat's versions listed, a version's content
served as the raw file is, its diff against the file now, and a restore that
keeps what it overwrites — behind the API guard, refused while anything in
the chat runs, and only ever on the one file the entry names."""

from __future__ import annotations

import asyncio
import gzip
import os
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from lovia.web import WorkspaceSwitch, create_app  # noqa: E402
from lovia.web import originals as originals_module  # noqa: E402
from lovia.web.builder import Deployment  # noqa: E402
from lovia.web.config import (  # noqa: E402
    AssistantConfig,
    ConfigRuntime,
    LoadedConfig,
    WebConfig,
    storage,
)
from lovia.web.config import models as models_module  # noqa: E402
from lovia.web.default import default_app  # noqa: E402
from lovia.web.originals import Originals, Version, restore_policy  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402
from lovia.workspace import (  # noqa: E402
    PathRule,
    PermissionDeniedError,
    Workspace,
    workspace_of,
)
from lovia.workspace.workspace import with_workspace  # noqa: E402

from .test_auth import TOKEN, _statuses_unread  # noqa: E402
from .test_subagent_fork import _Model  # noqa: E402


class _Served:
    """The default assistant on ``ws`` (holding ``a.txt``: "old"), with one
    chat and a task under it."""

    def __init__(self, client: TestClient, ws: Path) -> None:
        self.client = client
        self.ws = ws
        self.root = ws.resolve().as_posix()
        self.deps = client.app.state.deps  # type: ignore[attr-defined]
        self.store: Originals = self.deps.config_runtime.originals.store
        self.chat = uuid.uuid4().hex
        self.task = uuid.uuid4().hex
        db = self.deps.store
        client.portal.call(lambda: db.upsert(self.chat, agent="lovia"))
        client.portal.call(
            lambda: db.upsert(self.task, agent="lovia", parent_id=self.chat)
        )

    def keep(self, path: str, data: bytes | None, **kw: Any) -> Version:
        version = Version(**kw)
        added = self.client.portal.call(
            self.store.add, self.chat, self.root, path, version, data
        )
        assert added is not None
        return added

    def key(self, path: str) -> str:
        return originals_module.file_key(self.root, path)

    def get(self, route: str, path: str, version: Version, **params: Any) -> Any:
        return self.client.get(
            f"/api/originals/{route}",
            params={
                "session_id": self.chat,
                "key": self.key(path),
                "version": version.id,
                **params,
            },
        )

    def restore(self, path: str, version: str) -> Any:
        return self.client.post(
            "/api/originals/restore",
            json={"session_id": self.chat, "key": self.key(path), "version": version},
        )


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Any]:
    clients: list[TestClient] = []
    monkeypatch.setattr(
        models_module,
        "provider_from_string",
        lambda m, **_: _Model("main-model", [], []),
    )

    def serve(readonly: bool = False, switch: bool = False, **kw: Any) -> _Served:
        ws = tmp_path / "ws"
        ws.mkdir(exist_ok=True)
        (ws / "a.txt").write_text("old")
        path = storage.config_path(tmp_path / "home")
        config = WebConfig(assistant=AssistantConfig(memory=False, followups=False))
        loaded = LoadedConfig(config, path, storage.display_path(path), exists=False)
        runtime = ConfigRuntime(
            deployment=Deployment(
                workspace=str(ws),
                readonly=readonly,
                home=tmp_path / "home",
                originals=tmp_path / "db.originals",
            ),
            loaded=loaded,
            store=ChatStore.in_memory(),
        )
        app = create_app(
            {}, store=runtime.store, config_runtime=runtime, titles=False, **kw
        )
        client = TestClient(app, base_url="http://localhost").__enter__()
        clients.append(client)
        headers = {"authorization": f"Bearer {kw['token']}"} if "token" in kw else {}
        res = client.post(
            "/api/config/models",
            json={
                "name": "main",
                "model": "main-model",
                "base_url": "https://gw.example/v1",
                "api_key": "k",
            },
            headers=headers,
        )
        assert res.status_code == 201, res.text
        if switch:
            # As default_app has it: chats pick a directory and a mode.
            client.app.state.deps.workspace_switch = WorkspaceSwitch(  # type: ignore[attr-defined]
                roots="any",
                modes=runtime.deployment.modes(),  # type: ignore[arg-type]
                build=runtime.workspace_for,
                agent_for=runtime.agent_for,
            )
        return _Served(client, ws)

    yield serve
    for client in clients:
        client.__exit__(None, None, None)


def _code(res: Any) -> str:
    return res.json()["detail"]["code"]


# --------------------------------------------------------------------------- #
# mounted where the guard is
# --------------------------------------------------------------------------- #


async def test_every_route_is_behind_the_guard_before_its_body(
    tmp_path: Path,
) -> None:
    (tmp_path / "ws").mkdir()
    app = default_app(home=tmp_path / "home", workspace=tmp_path / "ws", token=TOKEN)
    statuses = await _statuses_unread(app)
    assert statuses["POST /api/originals/restore"] == 401
    assert statuses["POST /api/originals/counts"] == 401
    with TestClient(app) as client:
        for route in ("", "/content", "/diff"):
            res = client.get(f"/api/originals{route}", params={"session_id": "x"})
            assert res.status_code == 401, route


def test_the_feature_is_on_only_where_versions_are_kept(tmp_path: Path) -> None:
    for kept in (True, False):
        app = default_app(
            home=tmp_path / "home",
            workspace=tmp_path,
            db_path=tmp_path / f"{kept}.db",
            originals=kept,
        )
        with TestClient(app, base_url="http://localhost") as client:
            assert client.get("/api/info").json()["features"]["originals"] is kept
            listing = client.get("/api/originals", params={"session_id": "x"})
            assert listing.status_code == 404
            detail = listing.json()["detail"]
            if kept:
                assert detail["code"] == "session_not_found"
            else:
                assert detail == "Not Found"  # no such route


# --------------------------------------------------------------------------- #
# list, content, diff
# --------------------------------------------------------------------------- #


def test_a_tasks_id_lists_its_top_chats_versions(served: Any) -> None:
    s = served()
    v = s.keep("a.txt", b"old", label="fix it")
    s.keep("new.txt", None, existed=False)
    res = s.client.get("/api/originals", params={"session_id": s.task})
    assert res.status_code == 200, res.text
    entries = res.json()["entries"]
    assert [(e["path"], e["key"], e["workspace"]) for e in entries] == [
        ("a.txt", s.key("a.txt"), s.root),
        ("new.txt", s.key("new.txt"), s.root),
    ]
    (first,) = entries[0]["versions"]
    assert first["id"] == v.id and first["label"] == "fix it" and first["kept"]
    assert entries[1]["versions"][0]["existed"] is False
    missing = s.client.get("/api/originals", params={"session_id": uuid.uuid4().hex})
    assert _code(missing) == "session_not_found"


def test_content_answers_as_the_raw_file_does(served: Any) -> None:
    s = served()
    page = b"<script>alert(1)</script>"
    (s.ws / "r.html").write_bytes(page)
    v = s.keep("r.html", page)
    for download in (False, True):
        mine = s.get("content", "r.html", v, download=download)
        raw = s.client.get(
            "/api/workspace/raw",
            params={"session_id": s.chat, "path": "r.html", "download": download},
        )
        assert mine.status_code == raw.status_code == (200 if download else 415)
        if download:
            assert mine.content == page
            for h in (
                "content-type",
                "cache-control",
                "x-content-type-options",
                "content-disposition",
            ):
                assert mine.headers[h] == raw.headers[h], h
            assert mine.headers["content-disposition"].startswith("attachment")
            etag = mine.headers["etag"]
    cached = s.client.get(
        "/api/originals/content",
        params={"session_id": s.chat, "key": s.key("r.html"), "version": v.id},
        headers={"if-none-match": etag},
    )
    assert cached.status_code == 415  # inline HTML: never, cached or not
    cached = s.get("content", "r.html", v, download=True)
    assert cached.status_code == 200
    again = s.client.get(
        "/api/originals/content",
        params={
            "session_id": s.chat,
            "key": s.key("r.html"),
            "version": v.id,
            "download": True,
        },
        headers={"if-none-match": etag},
    )
    assert again.status_code == 304


def test_a_version_without_content_or_id_is_not_found(served: Any) -> None:
    s = served()
    gone = s.keep("new.txt", None, existed=False)
    assert _code(s.get("content", "new.txt", gone, download=True)) == (
        "version_not_found"
    )
    other = Version()
    assert _code(s.get("content", "new.txt", other)) == "version_not_found"


def test_diff_against_the_file_now(served: Any) -> None:
    s = served()
    v = s.keep("a.txt", b"one\ntwo\n")
    (s.ws / "a.txt").write_text("one\nthree\n")
    res = s.get("diff", "a.txt", v)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["path"] == "a.txt" and not body["binary"] and not body["truncated"]
    assert "--- a/a.txt\n+++ b/a.txt\n" in body["diff"]
    assert "-two\n+three" in body["diff"]


def test_diff_to_a_later_version_is_one_messages_change(served: Any) -> None:
    # What a message changed runs to what the next one found, however the
    # file moved on since.
    s = served()
    first = s.keep("a.txt", b"one\ntwo\n", turn="r:0")
    second = s.keep("a.txt", b"one\ntwo\nthree\n", turn="r:1")
    (s.ws / "a.txt").write_text("one\nthree\nfour\n")
    diff = s.get("diff", "a.txt", first, end=second.id).json()["diff"]
    assert "+three" in diff and "four" not in diff and "-two" not in diff
    assert s.get("diff", "a.txt", second, end=second.id).json()["diff"] == ""
    # The next message found the file gone: every line went.
    gone = s.keep("a.txt", None, turn="r:2", existed=False)
    assert "-three" in s.get("diff", "a.txt", second, end=gone.id).json()["diff"]
    assert _code(s.get("diff", "a.txt", first, end=Version().id)) == (
        "version_not_found"
    )


@pytest.mark.parametrize(
    "old, new, lines",
    [
        (b"a\nb\n", b"a\nb", [" a", "-b", "+b", "\\ No newline at end of file"]),
        (b"a\r\nb\r\n", b"a\nb\n", ["-a\r", "-b\r", "+a", "+b"]),
    ],
)
def test_diff_shows_a_change_of_line_endings_alone(
    served: Any, old: bytes, new: bytes, lines: list[str]
) -> None:
    s = served()
    v = s.keep("a.txt", old)
    (s.ws / "a.txt").write_bytes(new)
    diff = s.get("diff", "a.txt", v).json()["diff"]
    assert diff.split("\n")[3:] == lines, diff


def test_diff_says_binary_and_too_large_instead(served: Any) -> None:
    s = served()
    v = s.keep("a.txt", b"\xff\xfe")
    assert s.get("diff", "a.txt", v).json() == {
        "path": "a.txt",
        "diff": "",
        "binary": True,
        "truncated": False,
    }
    (s.ws / "a.txt").write_text("x\n" * 20_001)
    w = s.keep("a.txt", b"x\n")
    assert s.get("diff", "a.txt", w).json()["truncated"] is True
    (s.ws / "a.txt").write_bytes(b"x" * (originals_module.MAX_DIFF_BYTES + 1))
    assert s.get("diff", "a.txt", w).json() == {
        "path": "a.txt",
        "diff": "",
        "binary": False,
        "truncated": True,
    }


def test_an_identical_copy_has_no_diff_binary_or_large(served: Any) -> None:
    s = served()
    for data in (b"\x89PNG\x00\xff", b"x" * (originals_module.MAX_DIFF_BYTES + 1)):
        (s.ws / "a.txt").write_bytes(data)
        v = s.keep("a.txt", data)
        assert s.get("diff", "a.txt", v).json() == {
            "path": "a.txt",
            "diff": "",
            "binary": False,
            "truncated": False,
        }


def _counts(s: Any, *spans: tuple[str, Version, Version | None]) -> Any:
    res = s.client.post(
        "/api/originals/counts",
        json={
            "session_id": s.chat,
            "spans": [
                {"key": s.key(p), "start": a.id, "end": b.id if b else None}
                for p, a, b in spans
            ],
        },
    )
    assert res.status_code == 200, res.text
    return res.json()


def test_counts_run_from_a_reply_to_the_next_version_or_the_file_now(
    served: Any,
) -> None:
    # Each reply's card counts its own change: up to what the next reply
    # found, the last one up to the file now.
    s = served()
    first = s.keep("a.txt", b"one\ntwo\n", turn="r:0")
    second = s.keep("a.txt", b"one\ntwo\nthree\n", turn="r:1")
    (s.ws / "a.txt").write_text("one\nthree\nfour\n")
    body = _counts(s, ("a.txt", first, second), ("a.txt", second, None))
    assert body == {
        "counts": [{"added": 1, "removed": 0}, {"added": 1, "removed": 1}],
        "uncounted": False,
    }
    # Asked again, the file changed since: the span to now follows it.
    (s.ws / "a.txt").write_text("one\ntwo\nthree\n")
    body = _counts(s, ("a.txt", first, second), ("a.txt", second, None))
    assert body["counts"] == [{"added": 1, "removed": 0}, {"added": 0, "removed": 0}]


def test_counts_of_a_file_made_or_deleted_by_the_reply(served: Any) -> None:
    s = served()
    (s.ws / "new.txt").write_text("x\ny\n")
    made = s.keep("new.txt", None, turn="r:0", existed=False)
    gone = s.keep("a.txt", b"a\nb\n", turn="r:0")
    (s.ws / "a.txt").unlink()
    body = _counts(s, ("new.txt", made, None), ("a.txt", gone, None))
    assert body["counts"] == [{"added": 2, "removed": 0}, {"added": 0, "removed": 2}]


def test_a_span_with_a_side_unknown_has_no_count(
    served: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = served()
    lost = s.keep("a.txt", None, turn="r:0", reason="too_large")  # not kept
    binary = s.keep("a.txt", b"\xff\xfe", turn="r:1")
    ok = s.keep("a.txt", b"old", turn="r:2")
    stranger = Version(turn="r:3")  # no version of this chat
    body = _counts(
        s, ("a.txt", lost, None), ("a.txt", binary, None), ("a.txt", ok, stranger)
    )
    assert body == {"counts": [None, None, None], "uncounted": False}
    # Past the read budget: no count, and the reply says some went uncounted.
    monkeypatch.setattr(originals_module, "COUNT_BUDGET", 2)
    # A side with nothing to count spends none of it.
    assert _counts(s, ("a.txt", lost, None)) == {"counts": [None], "uncounted": False}
    (s.ws / "a.txt").write_text("new\n")
    assert _counts(s, ("a.txt", ok, None)) == {"counts": [None], "uncounted": True}


def test_a_tampered_copy_is_refused(served: Any) -> None:
    s = served()
    v = s.keep("a.txt", b"before")
    blob = s.store.root / s.chat / f"{v.sha}.gz"
    blob.write_bytes(gzip.compress(b"evil"))
    assert _code(s.get("content", "a.txt", v, download=True)) == "version_damaged"
    assert _code(s.restore("a.txt", v.id)) == "version_damaged"
    assert (s.ws / "a.txt").read_text() == "old"


def test_a_blob_cut_short_is_damaged_not_a_failure(served: Any) -> None:
    s = served()
    v = s.keep("a.txt", b"before" * 100)
    blob = s.store.root / s.chat / f"{v.sha}.gz"
    blob.write_bytes(blob.read_bytes()[:10])
    assert _code(s.get("content", "a.txt", v, download=True)) == "version_damaged"
    blob.write_bytes(b"not gzip at all")
    assert _code(s.get("content", "a.txt", v, download=True)) == "version_damaged"


# --------------------------------------------------------------------------- #
# restore
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("switch", [False, True])
def test_a_restore_keeps_what_it_overwrites_and_undoes(
    served: Any, switch: bool
) -> None:
    s = served(switch=switch)
    v = s.keep("a.txt", b"before")
    (s.ws / "a.txt").write_text("after")
    res = s.restore("a.txt", v.id)
    assert res.status_code == 200, res.text
    undo = res.json()["undo"]
    assert res.json()["path"] == "a.txt" and undo
    assert (s.ws / "a.txt").read_text() == "before"
    entry = s.client.portal.call(s.store.entry, s.chat, s.key("a.txt"))
    assert [x.kind for x in entry.versions] == ["before_turn", "before_restore"]
    # Undo: restore what it kept.
    back = s.restore("a.txt", undo)
    assert back.status_code == 200, back.text
    assert (s.ws / "a.txt").read_text() == "after"


def test_a_restore_to_what_the_file_holds_keeps_and_writes_nothing(
    served: Any,
) -> None:
    s = served()
    v = s.keep("a.txt", b"old")
    before = (s.ws / "a.txt").stat().st_mtime_ns
    res = s.restore("a.txt", v.id)
    assert res.json() == {"path": "a.txt", "undo": None}
    assert (s.ws / "a.txt").stat().st_mtime_ns == before
    entry = s.client.portal.call(s.store.entry, s.chat, s.key("a.txt"))
    assert [x.kind for x in entry.versions] == ["before_turn"]


def test_a_missing_file_is_made_again_with_no_undo(served: Any) -> None:
    s = served()
    v = s.keep("sub/b.txt", b"was here")
    res = s.restore("sub/b.txt", v.id)
    assert res.status_code == 200, res.text
    assert res.json() == {"path": "sub/b.txt", "undo": None}
    assert (s.ws / "sub" / "b.txt").read_text() == "was here"


def test_a_file_saved_during_the_restore_is_kept_too(
    served: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = served()
    v = s.keep("a.txt", b"before")
    add = s.store.add
    saves = iter(["saved meanwhile!"])

    async def add_then_save(*args: Any, **kw: Any) -> Any:
        added = await add(*args, **kw)
        for text in saves:
            (s.ws / "a.txt").write_text(text)
        return added

    monkeypatch.setattr(s.store, "add", add_then_save)
    res = s.restore("a.txt", v.id)
    assert res.status_code == 200, res.text
    entry = s.client.portal.call(s.store.entry, s.chat, s.key("a.txt"))
    kept = [
        s.client.portal.call(s.store.content, s.chat, x)
        for x in entry.versions
        if x.kind == "before_restore"
    ]
    assert kept == [b"old", b"saved meanwhile!"]
    assert entry.versions[-1].id == res.json()["undo"]
    assert (s.ws / "a.txt").read_text() == "before"


@pytest.mark.parametrize("spared", [True, False])
def test_a_batch_keeps_its_earlier_undos_past_the_quota(
    served: Any, monkeypatch: pytest.MonkeyPatch, spared: bool
) -> None:
    # Random bytes don't compress: three copies fit, a fourth must evict one.
    monkeypatch.setattr(originals_module, "MAX_CHAT_BYTES", 3500)
    s = served()
    olds = {p: os.urandom(1000) for p in ("a.txt", "b.txt")}
    nows = {p: os.urandom(1000) for p in ("a.txt", "b.txt")}
    base = {p: s.keep(p, olds[p]) for p in olds}
    for p, data in nows.items():
        (s.ws / p).write_bytes(data)

    def restore(path: str, version: str, spare: list[str]) -> str:
        res = s.client.post(
            "/api/originals/restore",
            json={
                "session_id": s.chat,
                "key": s.key(path),
                "version": version,
                "spare": spare,
            },
        )
        assert res.status_code == 200, res.text
        return res.json()["undo"]

    undo_a = restore("a.txt", base["a.txt"].id, [])
    restore("b.txt", base["b.txt"].id, [undo_a] if spared else [])
    entry = s.client.portal.call(s.store.entry, s.chat, s.key("a.txt"))
    kept = next(v for v in entry.versions if v.id == undo_a)
    # Unspared, the quota takes a.txt's undo first (newest, not a first version).
    assert kept.kept is spared
    if spared:  # Redo of the whole batch still has what a.txt held
        restore("a.txt", undo_a, [])
        assert (s.ws / "a.txt").read_bytes() == nows["a.txt"]


@pytest.mark.parametrize("state", ["running", "stopping"])
def test_no_restore_while_the_chat_or_a_task_runs(served: Any, state: str) -> None:
    s = served()
    v = s.keep("a.txt", b"before")
    sup = s.deps.supervisor
    if state == "running":
        sup._controllers[s.task] = object()
    else:
        sup._draining[s.task] = {object()}
    try:
        res = s.restore("a.txt", v.id)
    finally:
        sup._controllers.pop(s.task, None)
        sup._draining.pop(s.task, None)
    assert res.status_code == 409
    assert _code(res) == ("run_active" if state == "running" else "run_stopping")
    assert "hint" in res.json()["detail"]
    assert (s.ws / "a.txt").read_text() == "old"


def test_a_path_that_now_leads_elsewhere_is_refused(served: Any) -> None:
    s = served()
    v = s.keep("a.txt", b"before")
    (s.ws / "a.txt").unlink()
    (s.ws / "b.txt").write_text("someone else's")
    (s.ws / "a.txt").symlink_to(s.ws / "b.txt")
    res = s.restore("a.txt", v.id)
    assert res.status_code == 409 and _code(res) == "file_moved"
    assert "download" in res.json()["detail"]["hint"]
    assert (s.ws / "b.txt").read_text() == "someone else's"


def test_content_that_cannot_be_kept_refuses_the_restore(
    served: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = served()
    v = s.keep("a.txt", b"b")
    (s.ws / "a.txt").write_text("too long to keep")
    monkeypatch.setattr(originals_module, "MAX_FILE_BYTES", 4)
    res = s.restore("a.txt", v.id)
    assert res.status_code == 413 and _code(res) == "file_too_large"
    assert "download" in res.json()["detail"]["hint"]
    assert (s.ws / "a.txt").read_text() == "too long to keep"


def test_a_folder_gone_leaves_the_download(served: Any, tmp_path: Path) -> None:
    s = served()
    v = s.keep("a.txt", b"before")
    s.ws.rename(tmp_path / "moved")
    res = s.restore("a.txt", v.id)
    assert res.status_code == 409 and _code(res) == "workspace_missing"
    assert res.json()["detail"]["hint"] == "download this version instead"
    assert s.get("content", "a.txt", v, download=True).content == b"before"


@pytest.mark.parametrize("switch", [False, True])
def test_a_read_only_deployment_refuses(served: Any, switch: bool) -> None:
    s = served(readonly=True, switch=switch)
    v = s.keep("a.txt", b"before")
    res = s.restore("a.txt", v.id)
    assert res.status_code == 403 and _code(res) == "path_denied"
    assert "download" in res.json()["detail"]["hint"]
    assert (s.ws / "a.txt").read_text() == "old"


def test_a_path_the_agent_may_not_read_is_not_restored(served: Any) -> None:
    s = served()
    v = s.keep("a.txt", b"before")
    (agent,) = s.deps.agents.values()
    ws = workspace_of(agent)
    hidden = PathRule("a.txt", "deny", ops=frozenset({"read"}))
    policy = replace(ws.policy, path_rules=(hidden, *ws.policy.path_rules))
    s.deps.agents["lovia"] = with_workspace(agent, replace(ws, policy=policy))
    res = s.restore("a.txt", v.id)
    assert res.status_code == 403 and _code(res) == "path_denied"
    assert (s.ws / "a.txt").read_text() == "old"
    entry = s.client.portal.call(s.store.entry, s.chat, s.key("a.txt"))
    assert [x.kind for x in entry.versions] == ["before_turn"]


def test_restores_of_one_file_go_one_at_a_time(served: Any) -> None:
    s = served()
    v = s.keep("a.txt", b"before")

    async def both() -> list[int]:
        import httpx

        transport = httpx.ASGITransport(app=s.client.app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost"
        ) as ac:
            body = {"session_id": s.chat, "key": s.key("a.txt"), "version": v.id}
            res = await asyncio.gather(
                *(ac.post("/api/originals/restore", json=body) for _ in range(2))
            )
        return [r.status_code for r in res]

    assert s.client.portal.call(both) == [200, 200]
    entry = s.client.portal.call(s.store.entry, s.chat, s.key("a.txt"))
    kept = [
        s.client.portal.call(s.store.content, s.chat, x)
        for x in entry.versions
        if x.kind == "before_restore"
    ]
    # The second read what the first wrote — neither read under the other —
    # so it had nothing to keep or write.
    assert kept == [b"old"]


async def test_the_restore_session_reaches_the_one_file_alone(tmp_path: Path) -> None:
    (tmp_path / "a[1].txt").write_text("mine")
    (tmp_path / "a1.txt").write_text("other")
    (tmp_path / "secret.txt").write_text("no")
    base = Workspace.local(str(tmp_path), mode="trusted", denied_paths=("secret*",))
    target = (tmp_path / "a[1].txt").resolve().as_posix()
    session = await Workspace.local(
        str(tmp_path), policy=restore_policy(base.policy, target)
    ).open()
    try:
        assert (await session.read_bytes("a[1].txt")).data == b"mine"
        await session.write_bytes("a[1].txt", b"restored")
        for other in ("a1.txt", "secret.txt", str(tmp_path.parent / "x.txt")):
            with pytest.raises(PermissionDeniedError):
                await session.read_bytes(other)
            with pytest.raises(PermissionDeniedError):
                await session.write_bytes(other, b"x")
        assert session.decide_command("ls").action == "deny"
    finally:
        await session.close()
    assert (tmp_path / "a1.txt").read_text() == "other"
    denied = restore_policy(base.policy, (tmp_path / "secret.txt").as_posix())
    verdict = denied.decide_path(
        rel="secret.txt", abs_posix=(tmp_path / "secret.txt").as_posix(), op="write"
    )
    assert verdict.action == "deny"
