"""File originals from ``shell`` commands (design "分期" step 2, a trial):
before a command runs, a copy of each existing file its text names.

``test_the_measurement`` is the trial's yardstick: realistic commands, each
with what it really modifies, against what the capture kept. Run it with
``-s`` to print the table."""

from __future__ import annotations

import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia.approvals import Verdict  # noqa: E402
from lovia.web import originals as originals_module  # noqa: E402
from lovia.web.originals import (  # noqa: E402
    FileOriginals,
    Originals,
    RunFacts,
    Version,
    _shell_paths,
    run_facts,
)
from lovia.workspace import Workspace  # noqa: E402
from lovia.workspace.types import DirEntry, FileBytes  # noqa: E402

from ..scripted_provider import call, text  # noqa: E402
from .test_interrupted_runs import _stream  # noqa: E402
from .test_originals import (  # noqa: E402
    CHAT,
    _contents,
    _key,
    _served_bot,
    _write,
)
from .test_supervisor import _client  # noqa: E402

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the commands are POSIX shell"
)


async def _kept(root: Path, command: str, cwd: str = ".") -> set[str]:
    """The files a capture before ``command`` keeps, run in ``root``."""
    store = Originals(root.parent / f"{root.name}.originals")
    plugin = FileOriginals(store, run_facts(lambda: None))
    session = await Workspace.local(str(root)).open()
    try:
        paths = _shell_paths({"command": command, "cwd": cwd})
        version = Version(turn="r:0", source="shell")
        await plugin._capture_shell(session, RunFacts(CHAT, "/ws", 0), paths, version)
    finally:
        await session.close()
    entries = await store.entries(CHAT)
    assert all(v.source == "shell" for e in entries.values() for v in e.versions)
    return {e.path for e in entries.values()}


# --------------------------------------------------------------------------- #
# the measurement
# --------------------------------------------------------------------------- #


@dataclass
class Case:
    command: str
    files: tuple[str, ...]
    """Present before the command runs."""
    modified: set[str]
    """What the command really changes (writes, replaces or removes)."""
    kept: set[str]
    """What the capture keeps — recorded from a run, pinned here."""
    cwd: str = "."


CASES = [
    Case(
        "python fix.py 报告.docx",
        ("fix.py", "报告.docx"),
        {"报告.docx"},
        {"fix.py", "报告.docx"},
    ),
    Case(
        "python3 scripts/make_slides.py --in deck.pptx --out deck.pptx",
        ("scripts/make_slides.py", "deck.pptx"),
        {"deck.pptx"},
        {"scripts/make_slides.py", "deck.pptx"},
    ),
    Case("sed -i 's/a/b/' notes.md", ("notes.md",), {"notes.md"}, {"notes.md"}),
    Case("sed -i '' 's/a/b/' notes.md", ("notes.md",), {"notes.md"}, {"notes.md"}),
    Case(
        'python fix.py "Q3 report.docx"',
        ("fix.py", "Q3 report.docx"),
        {"Q3 report.docx"},
        {"fix.py", "Q3 report.docx"},
    ),
    Case(
        "pandoc 'my notes.md' -o 'my notes.docx'",
        ("my notes.md", "my notes.docx"),
        {"my notes.docx"},
        {"my notes.md", "my notes.docx"},
    ),
    Case(
        "python convert.py data.csv report.xlsx",
        ("convert.py", "data.csv", "report.xlsx"),
        {"report.xlsx"},
        {"convert.py", "data.csv", "report.xlsx"},
    ),
    Case(
        "python fix.py --file=report.docx",
        ("fix.py", "report.docx"),
        {"report.docx"},
        {"fix.py", "report.docx"},
    ),
    Case(
        "sort data.txt > out.txt",
        ("data.txt", "out.txt"),
        {"out.txt"},
        {"data.txt", "out.txt"},
    ),
    Case("echo done >> log.txt", ("log.txt",), {"log.txt"}, {"log.txt"}),
    Case(
        "cat a.md | tee out.txt", ("a.md", "out.txt"), {"out.txt"}, {"a.md", "out.txt"}
    ),
    Case("mv a.md b.md", ("a.md", "b.md"), {"a.md", "b.md"}, {"a.md", "b.md"}),
    Case("cp a.md b.md", ("a.md", "b.md"), {"b.md"}, {"a.md", "b.md"}),
    Case("rm old.md", ("old.md",), {"old.md"}, {"old.md"}),
    Case(
        "grep -v draft notes.md | sort > clean.md",
        ("notes.md", "clean.md"),
        {"clean.md"},
        {"notes.md", "clean.md"},
    ),
    Case(
        "python fix.py a.docx && python fix.py b.docx",
        ("fix.py", "a.docx", "b.docx"),
        {"a.docx", "b.docx"},
        {"fix.py", "a.docx", "b.docx"},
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
        {"sub/fix.py", "sub/data.xlsx"},
        cwd="sub",
    ),
    Case(
        "python {root}/fix.py {root}/report.docx",
        ("fix.py", "report.docx"),
        {"report.docx"},
        {"fix.py", "report.docx"},
    ),
    # Expected misses: no name the command line shows.
    Case("python fix.py", ("fix.py", "report.docx"), {"report.docx"}, {"fix.py"}),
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
        {"fix.py"},
    ),
    Case(
        "soffice --headless --convert-to pdf report.docx",
        ("report.docx", "report.pdf"),
        {"report.pdf"},
        {"report.docx"},
    ),
]


async def measure(tmp_path: Path) -> list[tuple[Case, set[str]]]:
    rows = []
    for i, case in enumerate(CASES):
        root = (tmp_path / f"w{i}").resolve()
        for name in case.files:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(f"{name} before")
        command = case.command.replace("{root}", root.as_posix())
        rows.append((case, await _kept(root, command, case.cwd)))
    return rows


def _table(rows: list[tuple[Case, set[str]]]) -> str:
    out = ["| command | hits | misses | extra copies |", "| --- | --- | --- | --- |"]
    totals = [0, 0, 0]
    for case, kept in rows:
        cells = [kept & case.modified, case.modified - kept, kept - case.modified]
        for j, c in enumerate(cells):
            totals[j] += len(c)
        shown = case.command.replace("\n", "⏎").replace("|", "\\|")
        if case.cwd != ".":
            shown += f" (cwd={case.cwd})"
        out.append(
            f"| `{shown}` | "
            + " | ".join(", ".join(sorted(c)) or "–" for c in cells)
            + " |"
        )
    out.append(f"| **total** | **{totals[0]}** | **{totals[1]}** | **{totals[2]}** |")
    return "\n".join(out)


async def test_the_measurement(tmp_path: Path) -> None:
    rows = await measure(tmp_path)
    print("\n" + _table(rows))
    assert [kept for _, kept in rows] == [case.kept for case in CASES]


# --------------------------------------------------------------------------- #
# the rules
# --------------------------------------------------------------------------- #


async def test_a_command_keeps_what_the_files_it_names_held(tmp_path: Path) -> None:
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


@pytest.mark.parametrize("shell_first", [True, False])
async def test_a_turn_keeps_one_version_whichever_tool_came_first(
    tmp_path: Path, shell_first: bool
) -> None:
    shell = call("shell", {"command": "wc -c a.txt"})
    steps = [shell, _write("a.txt", "new")]
    app, store = _served_bot(
        tmp_path,
        [*(steps if shell_first else steps[::-1]), shell, text("ok")],
        mode="trusted",
    )
    sid = uuid.uuid4().hex
    async with _client(app) as ac:
        await _stream(ac, "/api/chat/stream", json={"message": "go", "session_id": sid})
    (entry,) = (await store.entries(sid)).values()
    (version,) = entry.versions
    assert version.source == ("shell" if shell_first else "tool")
    assert await _contents(store, sid, _key(app, "a.txt")) == [b"old"]


def test_a_background_command_keeps_nothing() -> None:
    assert _shell_paths({"command": "python fix.py a.txt", "background": True}) == []
    assert _shell_paths({"command": "python fix.py a.txt"}) == ["fix.py", "a.txt"]


class _Files:
    """A session naming ``n``-byte files ``f0``, ``f1``, … readable when
    ``action`` is "allow"."""

    def __init__(self, action: str = "allow", n: int = 3) -> None:
        self.action, self.n = action, n
        self.reads = 0

    def decide_path(self, path: str, *, write: bool = False) -> Verdict:
        return Verdict(self.action)  # type: ignore[arg-type]

    async def stat(self, path: str) -> DirEntry:
        return DirEntry(path=path, is_dir=False, size=self.n)

    async def read_bytes(self, path: str, **_kw: Any) -> FileBytes:
        self.reads += 1
        return FileBytes(path=path, data=path.encode().ljust(self.n, b"."))


async def _capture(tmp_path: Path, session: _Files, paths: list[str]) -> dict[str, Any]:
    store = Originals(tmp_path / "o")
    plugin = FileOriginals(store, run_facts(lambda: None))
    version = Version(turn="r:0", source="shell")
    await plugin._capture_shell(session, RunFacts(CHAT, "/ws", 0), paths, version)  # type: ignore[arg-type]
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


async def test_directories_missing_and_oversized_files_leave_no_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "ws"
    (root / "sub").mkdir(parents=True)
    (root / "big.bin").write_bytes(b"x" * 11)
    (root / "small.txt").write_text("s")
    monkeypatch.setattr(originals_module, "MAX_FILE_BYTES", 10)
    kept = await _kept(root, "python fix.py sub big.bin gone.txt small.txt")
    assert kept == {"small.txt"}
