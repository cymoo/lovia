"""File originals from ``shell`` commands (design "分期" step 2, a trial):
before a command runs, a copy of each existing file its text names; once it
has ended, the copies of the files it left as they were are dropped.

``test_the_measurement`` is the trial's yardstick: realistic commands, each
with what it really modifies, against what the capture kept. Run it with
``-s`` to print the table."""

# ruff: noqa: E402 — every import below waits for pytest.importorskip("fastapi")

from __future__ import annotations

import os
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia.approvals import Verdict
from lovia.events import ToolCallCompleted, ToolCallStarted
from lovia.hooks import dispatch
from lovia.messages import ToolCall
from lovia.run_context import RunContext
from lovia.transcript import InputEntry
from lovia.web import originals as originals_module
from lovia.web.originals import (
    FileOriginals,
    Originals,
    RunFacts,
    Version,
    _shell_paths,
    run_facts,
)
from lovia.workspace import Workspace
from lovia.workspace.types import DirEntry, FileBytes

from ..scripted_provider import call, text
from .test_interrupted_runs import _stream
from .test_originals import CHAT, _contents, _key, _served_bot, _write
from .test_supervisor import _client

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the commands are POSIX shell"
)

RUN = RunFacts(CHAT, "/ws", 0)


async def _run(
    root: Path, command: str, cwd: str = ".", ran: Any = None
) -> tuple[set[str], set[str]]:
    """Capture before ``command`` in ``root``, ``ran()`` standing in for the
    command itself, then the prune after it: the files kept before it and
    after."""
    store = Originals(root.parent / f"{root.name}.originals")
    plugin = FileOriginals(store, run_facts(lambda: None))
    session = await Workspace.local(str(root)).open()
    try:
        paths = _shell_paths({"command": command, "cwd": cwd})
        version = Version(turn="r:0", source="shell")
        kept = await plugin._capture_shell(session, RUN, paths, version)
        before = {e.path for e in (await store.entries(CHAT)).values()}
        if ran is not None:
            ran()
        await plugin._prune(session, RUN, kept)
    finally:
        await session.close()
    return before, {e.path for e in (await store.entries(CHAT)).values()}


# --------------------------------------------------------------------------- #
# the measurement
# --------------------------------------------------------------------------- #


@dataclass
class Case:
    command: str
    files: tuple[str, ...]
    """Present before the command runs."""
    modified: set[str]
    """What the command really changes: rewritten, or removed (``removed``)."""
    kept: set[str]
    """What survives the prune — recorded from a run, pinned here."""
    cwd: str = "."
    removed: set[str] = field(default_factory=set)


CASES = [
    Case(
        "python fix.py 报告.docx",
        ("fix.py", "报告.docx"),
        {"报告.docx"},
        {"报告.docx"},
    ),
    Case(
        "python3 scripts/make_slides.py --in deck.pptx --out deck.pptx",
        ("scripts/make_slides.py", "deck.pptx"),
        {"deck.pptx"},
        {"deck.pptx"},
    ),
    Case("sed -i 's/a/b/' notes.md", ("notes.md",), {"notes.md"}, {"notes.md"}),
    Case("sed -i '' 's/a/b/' notes.md", ("notes.md",), {"notes.md"}, {"notes.md"}),
    Case(
        'python fix.py "Q3 report.docx"',
        ("fix.py", "Q3 report.docx"),
        {"Q3 report.docx"},
        {"Q3 report.docx"},
    ),
    Case(
        "pandoc 'my notes.md' -o 'my notes.docx'",
        ("my notes.md", "my notes.docx"),
        {"my notes.docx"},
        {"my notes.docx"},
    ),
    Case(
        "python convert.py data.csv report.xlsx",
        ("convert.py", "data.csv", "report.xlsx"),
        {"report.xlsx"},
        {"report.xlsx"},
    ),
    Case(
        "python fix.py --file=report.docx",
        ("fix.py", "report.docx"),
        {"report.docx"},
        {"report.docx"},
    ),
    Case("sort data.txt > out.txt", ("data.txt", "out.txt"), {"out.txt"}, {"out.txt"}),
    Case("echo done >> log.txt", ("log.txt",), {"log.txt"}, {"log.txt"}),
    Case("cat a.md | tee out.txt", ("a.md", "out.txt"), {"out.txt"}, {"out.txt"}),
    Case(
        "mv a.md b.md",
        ("a.md", "b.md"),
        {"a.md", "b.md"},
        {"a.md", "b.md"},
        removed={"a.md"},
    ),
    Case("cp a.md b.md", ("a.md", "b.md"), {"b.md"}, {"b.md"}),
    Case("rm old.md", ("old.md",), {"old.md"}, {"old.md"}, removed={"old.md"}),
    Case(
        "grep -v draft notes.md | sort > clean.md",
        ("notes.md", "clean.md"),
        {"clean.md"},
        {"clean.md"},
    ),
    Case(
        "python fix.py a.docx && python fix.py b.docx",
        ("fix.py", "a.docx", "b.docx"),
        {"a.docx", "b.docx"},
        {"a.docx", "b.docx"},
    ),
    # The extractor doesn't follow `cd`: both names resolve in the root.
    Case(
        "cd sub && python fix.py data.xlsx",
        ("sub/fix.py", "sub/data.xlsx"),
        {"sub/data.xlsx"},
        set(),
    ),
    Case(
        "python fix.py data.xlsx",
        ("sub/fix.py", "sub/data.xlsx"),
        {"sub/data.xlsx"},
        {"sub/data.xlsx"},
        cwd="sub",
    ),
    Case(
        "python {root}/fix.py {root}/report.docx",
        ("fix.py", "report.docx"),
        {"report.docx"},
        {"report.docx"},
    ),
    # Expected misses: no name the command line shows.
    Case("python fix.py", ("fix.py", "report.docx"), {"report.docx"}, set()),
    Case(
        "python - <<'EOF'\nopen('a.txt', 'w').write('x')\nEOF",
        ("a.txt",),
        {"a.txt"},
        set(),
    ),
    Case(
        "python -c \"open('a.txt', 'w').write('x')\"",
        ("a.txt",),
        {"a.txt"},
        set(),
    ),
    Case(
        "python fix.py reports/*.docx",
        ("fix.py", "reports/q1.docx", "reports/q2.docx"),
        {"reports/q1.docx", "reports/q2.docx"},
        set(),
    ),
    Case(
        "soffice --headless --convert-to pdf report.docx",
        ("report.docx", "report.pdf"),
        {"report.pdf"},
        set(),
    ),
]


@dataclass
class Row:
    case: Case
    before: set[str]
    """Kept before the command ran."""
    after: set[str]
    """Left after the prune."""


async def measure(tmp_path: Path) -> list[Row]:
    """Each case in a folder of its own. The commands don't run: between the
    two hooks each case's ``modified`` files are rewritten (``removed`` ones
    deleted) on disk, which is all the prune can see of a command."""
    rows = []
    for i, case in enumerate(CASES):
        root = (tmp_path / f"w{i}").resolve()
        for name in case.files:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(f"{name} before")

        def ran(root: Path = root, case: Case = case) -> None:
            for name in case.modified:
                if name in case.removed:
                    (root / name).unlink()
                else:
                    (root / name).write_text(f"{name} after the command")

        command = case.command.replace("{root}", root.as_posix())
        rows.append(Row(case, *await _run(root, command, case.cwd, ran)))
    return rows


def _table(rows: list[Row]) -> str:
    out = [
        "| command | hits | misses | extra copies | dropped |",
        "| --- | --- | --- | --- | --- |",
    ]
    totals = [0, 0, 0, 0]
    for row in rows:
        m, kept = row.case.modified, row.after
        cells = [kept & m, m - kept, kept - m, row.before - kept]
        for j, c in enumerate(cells):
            totals[j] += len(c)
        shown = row.case.command.replace("\n", "⏎").replace("|", "\\|")
        if row.case.cwd != ".":
            shown += f" (cwd={row.case.cwd})"
        out.append(
            f"| `{shown}` | "
            + " | ".join(", ".join(sorted(c)) or "–" for c in cells)
            + " |"
        )
    out.append("| **total** | " + " | ".join(f"**{t}**" for t in totals) + " |")
    return "\n".join(out)


async def test_the_measurement(tmp_path: Path) -> None:
    rows = await measure(tmp_path)
    print("\n" + _table(rows))
    assert [row.after for row in rows] == [case.kept for case in CASES]


# --------------------------------------------------------------------------- #
# the rules
# --------------------------------------------------------------------------- #


async def test_a_command_keeps_what_the_files_it_changes_held(tmp_path: Path) -> None:
    app, store = _served_bot(
        tmp_path,
        [call("shell", {"command": "printf new > a.txt"}), text("ok")],
        mode="trusted",
    )
    sid = uuid.uuid4().hex
    async with _client(app) as ac:
        await _stream(ac, "/api/chat/stream", json={"message": "go", "session_id": sid})
    # The hook ran before the command: the old content, not the new.
    assert (tmp_path / "ws" / "a.txt").read_text() == "new"
    (entry,) = (await store.entries(sid)).values()
    assert entry.path == "a.txt"
    assert [(v.source, v.label) for v in entry.versions] == [("shell", "go")]
    assert await _contents(store, sid, _key(app, "a.txt")) == [b"old"]


async def test_a_command_that_only_read_a_file_keeps_nothing(tmp_path: Path) -> None:
    app, store = _served_bot(
        tmp_path,
        [call("shell", {"command": "wc -c a.txt"}), text("ok")],
        mode="trusted",
    )
    sid = uuid.uuid4().hex
    async with _client(app) as ac:
        await _stream(ac, "/api/chat/stream", json={"message": "go", "session_id": sid})
    assert await store.entries(sid) == {}
    assert not list((tmp_path / "db.originals" / sid).glob("*.gz"))


@pytest.mark.parametrize(
    ("first", "source"),
    [
        # Only read: dropped, so the edit after it keeps its own.
        ("wc -c a.txt", "tool"),
        ("printf mid > a.txt", "shell"),
        (None, "tool"),
    ],
)
async def test_a_turn_keeps_one_version_whichever_tool_came_first(
    tmp_path: Path, first: str | None, source: str
) -> None:
    edit = _write("a.txt", "new")
    shell = call("shell", {"command": first or "printf late > a.txt"})
    steps = [shell, edit] if first else [edit, shell]
    app, store = _served_bot(tmp_path, [*steps, text("ok")], mode="trusted")
    sid = uuid.uuid4().hex
    async with _client(app) as ac:
        await _stream(ac, "/api/chat/stream", json={"message": "go", "session_id": sid})
    (entry,) = (await store.entries(sid)).values()
    (version,) = entry.versions
    assert version.source == source
    assert await _contents(store, sid, _key(app, "a.txt")) == [b"old"]


def test_a_background_command_keeps_nothing() -> None:
    for background in (True, "true", 1):
        args = {"command": "python fix.py a.txt", "background": background}
        assert _shell_paths(args) == []
    # The tool reads "false" as false, and so does the capture.
    for background in (False, "false"):
        args = {"command": "python fix.py a.txt", "background": background}
        assert _shell_paths(args) == ["fix.py", "a.txt"]
    assert _shell_paths({"command": "python fix.py a.txt"}) == ["fix.py", "a.txt"]


# --------------------------------------------------------------------------- #
# the prune
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("written", "kept"), [("bbb", True), ("aaa", False)])
async def test_a_same_size_edit_is_told_by_its_bytes_whatever_the_time(
    tmp_path: Path, written: str, kept: bool
) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    f = root / "a.txt"
    f.write_text("aaa")
    t = f.stat().st_mtime_ns

    def edit() -> None:
        f.write_text(written)
        os.utime(f, ns=(t, t))  # a coarse clock: the same tick

    _, after = await _run(root, "python fix.py a.txt", ran=edit)
    assert after == ({"a.txt"} if kept else set())


async def test_a_touched_file_keeps_no_copy(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    f = root / "a.txt"
    f.write_text("a")
    os.utime(f, ns=(0, 0))
    _, after = await _run(root, "touch a.txt", ran=f.touch)
    assert after == set()


@pytest.mark.parametrize("changes", [False, True])
async def test_a_copy_pushes_out_no_version_unless_it_stays(
    tmp_path: Path, changes: bool
) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    f = root / "a.txt"
    f.write_text("now")
    store = Originals(tmp_path / "ws.originals")  # the one _run uses
    full = originals_module.MAX_VERSIONS
    for i in range(full):
        await store.add(CHAT, "/ws", "a.txt", Version(turn=f"old:{i}"), b"v%d" % i)
    (entry,) = (await store.entries(CHAT)).values()
    ids = [v.id for v in entry.versions]

    await _run(
        root, "cat a.txt", ran=(lambda: f.write_text("new")) if changes else None
    )
    (entry,) = (await store.entries(CHAT)).values()
    if changes:
        # The command's version stays, and the oldest after the first goes.
        assert [v.id for v in entry.versions][:-1] == [ids[0], *ids[2:]]
        assert entry.versions[-1].source == "shell"
    else:
        assert [v.id for v in entry.versions] == ids
    assert {p.stem for p in (tmp_path / "ws.originals" / CHAT).glob("*.gz")} == {
        v.sha for v in entry.versions
    }


async def test_a_file_the_command_deleted_keeps_its_version(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("a")
    _, after = await _run(root, "rm a.txt", ran=(root / "a.txt").unlink)
    assert after == {"a.txt"}


class _Ctx:
    """What the hooks read of a run: a run id, the session, a message."""

    def __init__(self, session: Any) -> None:
        self.ctx = RunContext(
            deps=None,
            entries=[InputEntry(role="user", content="go", origin="user")],
            agent=None,  # type: ignore[arg-type]
            run_id="r",
            workspace=session,
        )


@pytest.mark.parametrize("ended", ["cancelled", "other call", "failed"])
async def test_only_the_commands_own_end_drops_its_versions(
    tmp_path: Path, ended: str
) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("a")
    store = Originals(tmp_path / "o")

    async def facts(_ctx: Any) -> RunFacts:
        return RUN

    session = await Workspace.local(str(root)).open()
    ctx = _Ctx(session).ctx
    instance = await FileOriginals(store, facts).setup(ctx)
    cmd = ToolCall(id="c1", name="shell", arguments='{"command": "cat a.txt"}')
    try:
        await dispatch(instance.hooks, ToolCallStarted(call=cmd), ctx)
        if ended == "other call":
            other = ToolCall(id="c2", name="shell", arguments="{}")
            await dispatch(
                instance.hooks, ToolCallCompleted(call=other, result=""), ctx
            )
        elif ended == "failed":
            # A failed command still ends: the file is the same, so it goes.
            done = ToolCallCompleted(call=cmd, result="x", is_error=True)
            await dispatch(instance.hooks, done, ctx)
    finally:
        await session.close()
    left = await store.entries(CHAT)
    assert (left == {}) is (ended == "failed")


@pytest.mark.parametrize("interrupted", [False, True])
@pytest.mark.parametrize("changed", [False, True])
async def test_a_command_stopped_midway_is_judged_when_the_run_ends(
    tmp_path: Path, changed: bool, interrupted: bool
) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("a")
    store = Originals(tmp_path / "o")

    async def facts(_ctx: Any) -> RunFacts:
        return RUN

    session = await Workspace.local(str(root)).open()
    ctx = _Ctx(session).ctx
    instance = await FileOriginals(store, facts).setup(ctx)
    cmd = ToolCall(
        id="c1", name="shell", arguments='{"command": "python app.py a.txt"}'
    )
    try:
        await dispatch(instance.hooks, ToolCallStarted(call=cmd), ctx)
        assert await store.entries(CHAT)  # kept while it runs
        if interrupted:
            # Mailbox.interrupt(): the call completes, cut, but its command
            # may still write (a remote one is not waited for).
            done = ToolCallCompleted(
                call=cmd, result="cut", is_error=True, interrupted=True
            )
            await dispatch(instance.hooks, done, ctx)
            assert await store.entries(CHAT)
        if changed:
            (root / "a.txt").write_text("b")
        # A stop: the call never completes, and the run ends.
        await instance.aclose()
    finally:
        await session.close()
    assert bool(await store.entries(CHAT)) is changed


# --------------------------------------------------------------------------- #
# what a capture looks at
# --------------------------------------------------------------------------- #


class _Files:
    """A session naming ``n``-byte files, readable when ``action`` is
    "allow"; ``missing`` of them are not there."""

    def __init__(self, action: str = "allow", n: int = 3, missing: int = 0) -> None:
        self.action, self.n, self.missing = action, n, missing
        self.reads = self.stats = 0

    def decide_path(self, path: str, *, write: bool = False) -> Verdict:
        return Verdict(self.action)  # type: ignore[arg-type]

    async def stat(self, path: str) -> DirEntry:
        self.stats += 1
        if self.stats <= self.missing:
            raise FileNotFoundError(path)
        return DirEntry(path=path, is_dir=False, size=self.n)

    async def read_bytes(self, path: str, **_kw: Any) -> FileBytes:
        self.reads += 1
        return FileBytes(path=path, data=path.encode().ljust(self.n, b"."))


async def _capture(tmp_path: Path, session: _Files, paths: list[str]) -> dict[str, Any]:
    store = Originals(tmp_path / "o")
    plugin = FileOriginals(store, run_facts(lambda: None))
    version = Version(turn="r:0", source="shell")
    await plugin._capture_shell(session, RUN, paths, version)  # type: ignore[arg-type]
    return {e.path: e for e in (await store.entries(CHAT)).values()}


async def test_a_file_not_plainly_readable_is_neither_read_nor_recorded(
    tmp_path: Path,
) -> None:
    session = _Files("ask")
    assert await _capture(tmp_path, session, ["a", "b"]) == {}
    assert session.reads == 0


async def test_one_command_keeps_a_few_files_and_bytes_at_most(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = [f"f{i}" for i in range(originals_module.MAX_SHELL_FILES + 3)]
    kept = await _capture(tmp_path / "1", _Files(), names)
    assert sorted(kept) == sorted(names[: originals_module.MAX_SHELL_FILES])
    # A file past the bytes left is passed over, unread.
    monkeypatch.setattr(originals_module, "MAX_SHELL_BYTES", 10)
    session = _Files(n=4)
    kept = await _capture(tmp_path / "2", session, ["a", "b", "c"])
    assert sorted(kept) == ["a", "b"] and session.reads == 2


async def test_one_command_looks_at_a_few_names_at_most(tmp_path: Path) -> None:
    limit = originals_module.MAX_SHELL_CLAIMS
    session = _Files(missing=limit - 1)
    names = [f"f{i}" for i in range(limit + 5)]
    kept = await _capture(tmp_path, session, names)
    assert session.stats == limit and list(kept) == [names[limit - 1]]


async def test_directories_missing_and_oversized_files_leave_no_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "ws"
    (root / "sub").mkdir(parents=True)
    (root / "big.bin").write_bytes(b"x" * 11)
    (root / "small.txt").write_text("s")
    monkeypatch.setattr(originals_module, "MAX_FILE_BYTES", 10)
    before, _ = await _run(root, "python fix.py sub big.bin gone.txt small.txt")
    assert before == {"small.txt"}
