"""``restore_file``: the assistant puts a file back to a stored version —
through its own session and approvals, while its run is active, on the top
chat's versions from a task too — with the UI restore's core."""

# ruff: noqa: E402 — every import below waits for pytest.importorskip("fastapi")

from __future__ import annotations

import re
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

import pytest

pytest.importorskip("fastapi")

from lovia import Agent, Runner
from lovia.run_context import RunContext
from lovia.testing import ScriptedProvider
from lovia.transcript import ToolResultEntry
from lovia.web import originals as originals_module
from lovia.web.originals import (
    FileOriginals,
    Originals,
    RunFacts,
    file_key,
    run_facts,
)
from lovia.workspace import PathRule, Workspace, workspace_of
from lovia.workspace.tools import edit_file

from ..scripted_provider import call, text
from .test_interrupted_runs import _stream
from .test_originals import _contents, _write
from .test_supervisor import _client
from .test_web import _app


def _restore(**args: Any) -> Any:
    return call("restore_file", {"path": "a.txt", **args})


class _Model(ScriptedProvider):
    """A script whose turns may be made from what the model was sent."""

    def _pop(self, input: Any) -> Any:
        turn = super()._pop(input)
        return turn(input) if callable(turn) else turn


def _bot(
    tmp_path: Path, script: list[Any], mode: Any = "coding"
) -> tuple[Any, Originals, Path]:
    """A create_app bot keeping originals in ``tmp_path/ws``, which holds
    ``a.txt``: "old"."""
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
        model=_Model(script),
        plugins=[Workspace.local(str(ws), mode=mode), plugin],
    )
    app = _app(agent)
    deps.append(app.state.deps)
    return app, plugin.store, ws


async def _chat(app: Any, *messages: str) -> tuple[str, list[dict[str, Any]]]:
    """Send ``messages`` to one chat; its id and every tool result."""
    sid = uuid.uuid4().hex
    results = []
    async with _client(app) as ac:
        for message in messages:
            evs = await _stream(
                ac, "/api/chat/stream", json={"message": message, "session_id": sid}
            )
            results += [d for e, d in evs if e == "tool_call_completed"]
    return sid, results


def _key(ws: Path, path: str = "a.txt") -> str:
    return file_key(ws.resolve().as_posix(), path)


async def test_the_next_message_puts_back_what_the_edit_overwrote(
    tmp_path: Path,
) -> None:
    app, store, ws = _bot(
        tmp_path,
        [_write("a.txt", "new"), text("ok"), _restore(), text("put back")],
    )
    sid, results = await _chat(app, "make it new", "undo that")
    # During its own run: no "a run is active" refusal.
    restored = results[-1]
    assert not restored["is_error"], restored
    assert (ws / "a.txt").read_text() == "old"
    entry = await store.entry(sid, _key(ws))
    assert entry is not None
    assert [v.kind for v in entry.versions] == ["before_turn", "before_restore"]
    assert await _contents(store, sid, _key(ws)) == [b"old", b"new"]
    # Names the file, the version (time and name) and the copy kept.
    kept = entry.versions[1].id[:8]
    assert re.fullmatch(
        r"Restored a\.txt to the version from \S+ \S+ \(before “make it new”\)\. "
        rf"What it held just before is kept as version {kept}\.",
        restored["output"],
    ), restored["output"]


async def test_an_edit_earlier_in_the_same_turn_is_undone(tmp_path: Path) -> None:
    app, store, ws = _bot(
        tmp_path,
        [
            _write("a.txt", "first"),
            text("ok"),
            # A turn writes, edits again, then takes it back: the version
            # before this turn's first write, not the earlier turn's.
            _write("a.txt", "second"),
            call("edit_file", {"path": "a.txt", "old": "second", "new": "third"}),
            _restore(),
            # The session's baseline is the restore's write: an edit goes on.
            call("edit_file", {"path": "a.txt", "old": "first", "new": "fourth"}),
            text("done"),
        ],
    )
    sid, results = await _chat(app, "one", "two")
    assert not any(r["is_error"] for r in results), results
    assert "(before “two”)" in results[-2]["output"]
    assert (ws / "a.txt").read_text() == "fourth"
    # The restore made no before_turn of its own.
    entry = await store.entry(sid, _key(ws))
    assert entry is not None
    assert [v.kind for v in entry.versions] == [
        "before_turn",
        "before_turn",
        "before_restore",
    ]


async def test_a_second_restore_changes_nothing(tmp_path: Path) -> None:
    def touched_later(entries: Any) -> Any:
        mtimes.append((ws / "a.txt").stat().st_mtime_ns)
        return _restore()

    mtimes: list[int] = []
    app, store, ws = _bot(
        tmp_path, [_write("a.txt", "new"), _restore(), touched_later, text("x")]
    )
    sid, results = await _chat(app, "go")
    assert results[-1]["output"].startswith("a.txt already held the version from")
    assert results[-1]["output"].endswith("; nothing changed.")
    assert (ws / "a.txt").read_text() == "old"
    # Neither kept nor written: no record, the same mtime.
    assert (ws / "a.txt").stat().st_mtime_ns == mtimes[0]
    entry = await store.entry(sid, _key(ws))
    assert entry is not None
    assert [v.kind for v in entry.versions] == ["before_turn", "before_restore"]


async def test_a_file_gone_is_made_again(tmp_path: Path) -> None:
    def deleted(entries: Any) -> Any:
        (ws / "a.txt").unlink()
        return _restore()

    # Changed by a command, so the session holds no baseline a delete trips.
    app, _, ws = _bot(
        tmp_path,
        [call("shell", {"command": "printf new > a.txt"}), deleted, text("x")],
        mode="trusted",
    )
    _, results = await _chat(app, "go")
    # changed-files.js reads this form (and "Restored …") as a write.
    assert results[-1]["output"].startswith(
        "a.txt was missing; made again as the version from "
    )
    assert (ws / "a.txt").read_text() == "old"


async def test_no_workspace_no_tool(tmp_path: Path) -> None:
    plugin = FileOriginals(Originals(tmp_path / "o"), run_facts(lambda: None))
    ctx = RunContext(deps=None, entries=[], agent=Agent(name="a"))
    instance = await plugin.setup(ctx)
    assert instance.tools == [] and instance.instructions is None


async def test_a_file_changed_after_a_read_is_read_again_first(
    tmp_path: Path,
) -> None:
    def saved_meanwhile(entries: Any) -> Any:
        (tmp_path / "ws" / "a.txt").write_text("the user's own")
        return _restore()

    app, store, ws = _bot(
        tmp_path,
        [
            _write("a.txt", "new"),
            call("read_file", {"path": "a.txt"}),
            saved_meanwhile,
            # The engine's stale check, as for an edit: read, then again.
            call("read_file", {"path": "a.txt"}),
            _restore(),
            text("x"),
        ],
    )
    sid, results = await _chat(app, "go")
    refused, restored = results[2], results[4]
    assert refused["is_error"] and "changed after it was last read" in refused["output"]
    assert not restored["is_error"], restored
    assert (ws / "a.txt").read_text() == "old"
    # Nothing lost: the refused try had kept the user's save already.
    assert await _contents(store, sid, _key(ws)) == [
        b"old",
        b"the user's own",
        b"the user's own",
    ]


def _pick(name: str) -> Callable[[Any], Any]:
    """The model's next turn: restore the version the listing calls ``name``."""

    def turn(entries: Any) -> Any:
        listing = [e for e in entries if isinstance(e, ToolResultEntry)][-1].output
        (line,) = [x for x in listing.splitlines() if name in x]
        return _restore(version=line.removeprefix("- ").split(" · ")[0])

    return turn


async def test_an_older_version_is_picked_from_the_listing(tmp_path: Path) -> None:
    app, store, ws = _bot(
        tmp_path,
        [
            _write("a.txt", "v1"),
            text("ok"),
            _write("a.txt", "v2"),
            text("ok"),
            _restore(list_versions=True),
            _pick("before “one”"),
            text("done"),
        ],
    )
    sid, results = await _chat(app, "one", "two", "back to the start")
    listing, restored = results[-2]["output"], results[-1]["output"]
    lines = listing.splitlines()
    assert lines[0] == "Versions of a.txt, newest first:"
    assert "before “two” · the default" in lines[1]
    assert "before “one”" in lines[2]
    assert "(before “one”)" in restored
    assert (ws / "a.txt").read_text() == "old"


async def test_a_file_with_no_versions_says_which_have(tmp_path: Path) -> None:
    app, _, _ = _bot(
        tmp_path,
        [_write("a.txt", "new"), call("restore_file", {"path": "b.txt"}), text("x")],
    )
    _, results = await _chat(app, "go")
    assert results[-1]["is_error"]
    assert "no versions of b.txt are kept" in results[-1]["output"]
    assert "files with versions: a.txt" in results[-1]["output"]


async def test_a_version_without_content_is_not_restored(tmp_path: Path) -> None:
    app, store, ws = _bot(
        tmp_path,
        [
            _write("new.txt", "made"),
            call("restore_file", {"path": "new.txt"}),
            _write("a.txt", "new"),
            _restore(),
            text("x"),
        ],
    )
    sid = uuid.uuid4().hex

    async def cleaned(*args: Any, **kw: Any) -> Any:
        version = args[3]
        version.kept, version.reason = False, "cleaned"
        return await add(*args[:4], **kw)

    add = store.add
    store.add = cleaned  # type: ignore[method-assign]
    async with _client(app) as ac:
        evs = await _stream(
            ac, "/api/chat/stream", json={"message": "go", "session_id": sid}
        )
    created, gone = [
        d for e, d in evs if e == "tool_call_completed" and d["name"] == "restore_file"
    ]
    assert created["is_error"] and "did not exist" in created["output"]
    assert "never deletes" in created["output"]
    assert gone["is_error"] and "removed to make room" in gone["output"]
    assert "list_versions=true" in gone["output"]
    assert (ws / "new.txt").read_text() == "made"
    assert (ws / "a.txt").read_text() == "new"


async def test_the_approval_is_the_one_an_edit_would_get(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "held.txt").write_text("old")
    store = Originals(tmp_path / "o")
    chat = uuid.uuid4().hex
    root = ws.resolve().as_posix()
    v = await store.add(chat, root, "held.txt", originals_module.Version(), b"orig")
    assert v is not None

    async def facts(ctx: RunContext[Any]) -> RunFacts:
        return RunFacts(chat, root, 0)

    asked: list[Any] = []

    def deny(request: Any, ctx: RunContext[Any]) -> str:
        asked.append((request.call.name, request.scopes))
        return "deny"

    held = PathRule("held.txt", "ask", ops=frozenset({"write"}))
    workspace = Workspace.local(str(ws), mode="coding", denied_paths=("secret*",))
    policy = replace(workspace.policy, path_rules=(held, *workspace.policy.path_rules))
    plugin = FileOriginals(store, facts)
    agent = Agent(
        name="a",
        model=ScriptedProvider([call("restore_file", {"path": "held.txt"}), text("x")]),
        plugins=[replace(workspace, policy=policy), plugin],
        approval_handler=deny,
    )
    await Runner.run(agent, "put it back")
    session = await workspace_of(agent).open()  # type: ignore[union-attr]
    try:
        ctx = RunContext(deps=None, entries=[], agent=agent, workspace=session)
        instance = await plugin.setup(ctx)
        (tool,) = instance.tools
        # Edits made by a script the shell runs are neither listed nor kept.
        assert "not by running a script" in (instance.instructions or "")
        verdicts = {}
        for path in ("a.txt", "secret.txt", "held.txt"):
            verdicts[path] = tool.decide({"path": path}, ctx)
            assert verdicts[path] == edit_file.decide({"path": path}, ctx)
        # A listing reads, which the rule leaves alone.
        # The flag read as the tool reads it; a bad one judged as a restore.
        listings = [
            tool.decide({"path": "held.txt", "list_versions": flag}, ctx)
            for flag in (True, "true", 1, "maybe")
        ]
    finally:
        await session.close()
    actions = [v.action for v in verdicts.values()]  # type: ignore[union-attr]
    assert actions == ["allow", "deny", "ask"]
    assert [v.action for v in listings] == ["allow"] * 3 + ["ask"]  # type: ignore[union-attr]
    # The person was asked, for the scopes an edit's verdict names, and said
    # no: nothing written.
    scopes = verdicts["held.txt"].scopes  # type: ignore[union-attr]
    assert asked == [("restore_file", scopes)]
    assert (ws / "held.txt").read_text() == "old"
