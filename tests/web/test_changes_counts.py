"""The change list's counts from a chat's kept versions
(``POST /api/workspace/changes`` with :class:`lovia.web.originals.Baselines`):
each file against what it held before the chat first changed it, in a plain
folder and a git one alike; HEAD only where no version was kept; a byte
budget per list, and a cache so a list that changed nothing reads nothing."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from lovia.web import originals as originals_module  # noqa: E402

from . import test_originals_api  # noqa: E402

served = test_originals_api.served  # the default assistant, with versions kept
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _changes(s: Any, paths: list[str]) -> dict[str, Any]:
    res = s.client.post(
        "/api/workspace/changes", params={"session_id": s.chat}, json={"paths": paths}
    )
    assert res.status_code == 200, res.text
    return res.json()


def _rows(body: dict[str, Any]) -> dict[str, tuple[Any, ...]]:
    return {
        f["path"]: (f["status"], f["added"], f["removed"], f["base"])
        for f in body["files"]
    }


def _git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", *ident, *args], cwd=repo, check=True, capture_output=True)


def test_a_plain_folder_counts_each_file_from_its_first_version(served: Any) -> None:
    s = served()
    s.keep("a.txt", b"one\ntwo\n")
    s.keep("a.txt", b"one\nTWO\n", turn="later")  # a later message's: not the baseline
    (s.ws / "a.txt").write_text("one\nthree\nfour\n")
    s.keep("new.txt", None, existed=False)
    (s.ws / "new.txt").write_text("1\n2\n")
    s.keep("gone.txt", b"x\ny\nz\n")
    s.keep("same.txt", b"same\n")
    (s.ws / "same.txt").write_text("same\n")
    s.keep("pic.bin", b"\xff\x00")
    (s.ws / "pic.bin").write_bytes(b"\xff\x01")
    (s.ws / "mine.txt").write_text("no version\n")
    paths = ["a.txt", "new.txt", "gone.txt", "same.txt", "pic.bin", "mine.txt"]
    body = _changes(s, paths)
    assert body["git"] is False and body["uncounted"] is False
    assert _rows(body) == {
        "a.txt": ("modified", 2, 1, "version"),
        "new.txt": ("added", 2, None, "version"),
        "gone.txt": ("deleted", None, 3, "version"),
        "same.txt": (None, None, None, "version"),
        # Not text, or no version: nothing to count from outside git.
        "pic.bin": (None, None, None, None),
        "mine.txt": (None, None, None, None),
    }


@needs_git
def test_in_git_the_same_baseline_wins_and_head_stands_in_without_one(
    served: Any,
) -> None:
    s = served()
    (s.ws / "b.txt").write_text("b\n")
    _git(s.ws, "init", "-q")
    _git(s.ws, "add", ".")
    _git(s.ws, "commit", "-q", "-m", "first")
    # The user's own line came before the chat: HEAD would count it too.
    s.keep("a.txt", b"old\nuser\n")
    (s.ws / "a.txt").write_text("new\nuser\n")
    (s.ws / "b.txt").write_text("b\nmore\n")
    rows = _rows(_changes(s, ["a.txt", "b.txt"]))
    assert rows["a.txt"] == ("modified", 1, 1, "version")
    assert rows["b.txt"] == ("modified", 1, 0, "head")


def test_past_the_budget_rows_go_uncounted_newest_first(
    served: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(originals_module, "COUNT_BUDGET", 30)
    s = served()
    for i, name in enumerate(("old.txt", "new.txt")):
        s.keep(name, b"0123456789\n")
        path = s.ws / name
        path.write_text("0123456789\nmore\n")
        stamp = 1_700_000_000 + i
        os.utime(path, (stamp, stamp))
    body = _changes(s, ["old.txt", "new.txt"])
    assert body["uncounted"] is True
    rows = _rows(body)
    assert rows["new.txt"] == ("modified", 1, 0, "version")  # the newest, counted
    assert rows["old.txt"] == ("modified", None, None, "version")  # past it


def test_a_list_that_changed_nothing_reads_nothing_again(
    served: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = served()
    s.keep("a.txt", b"one\n")
    (s.ws / "a.txt").write_text("two\n")
    reads: list[str] = []
    content = originals_module.Originals.content

    async def counted(self: Any, chat: str, version: Any) -> bytes:
        reads.append(version.id)
        return await content(self, chat, version)

    monkeypatch.setattr(originals_module.Originals, "content", counted)
    first = _rows(_changes(s, ["a.txt"]))
    assert first["a.txt"] == ("modified", 1, 1, "version") and len(reads) == 1
    assert _rows(_changes(s, ["a.txt"])) == first and len(reads) == 1
    (s.ws / "a.txt").write_text("two\nthree\n")  # a new size: counted afresh
    assert _rows(_changes(s, ["a.txt"]))["a.txt"] == ("modified", 2, 1, "version")
    assert len(reads) == 2


def test_the_diff_of_a_deleted_file_is_every_line_gone(served: Any) -> None:
    s = served()
    v = s.keep("gone.txt", b"x\ny\n")
    body = s.get("diff", "gone.txt", v).json()
    assert body["diff"].split("\n")[3:] == ["-x", "-y"], body


def test_line_counts_match_the_viewers_diff() -> None:
    old, new = b"a\nb\nc\n", b"a\nB\nc\nd"
    counts = originals_module.line_counts(old, new)
    diff = originals_module._unified("f", old, new).diff
    lines = diff.split("\n")[2:]
    added = sum(1 for line in lines if line.startswith("+"))
    removed = sum(1 for line in lines if line.startswith("-"))
    assert counts == (added, removed) == (2, 1)
    assert originals_module.line_counts(b"\xff", b"x") is None
    big = b"x\n" * (originals_module.MAX_DIFF_LINES + 1)
    assert originals_module.line_counts(big, b"") is None
    # The same bytes are no change, whatever they hold.
    assert originals_module.line_counts(b"\xff", b"\xff") == (0, 0)
    assert originals_module.line_counts(big, big) == (0, 0)


def test_a_file_only_commands_named_lists_once_it_changed(served: Any) -> None:
    s = served()
    exe = b"MZ\x90\x00\xff"
    old = 1_700_000_000
    # A program a command ran, its copy never judged (the command was stopped).
    (s.ws / "python.exe").write_bytes(exe)
    (s.ws / "read.txt").write_text("same\n")
    for name in ("python.exe", "read.txt"):
        os.utime(s.ws / name, (old, old))  # untouched since before the command
    s.keep("python.exe", exe, source="shell")
    s.keep("read.txt", b"same\n", source="shell")
    s.keep("out.txt", b"a\n", source="shell")
    (s.ws / "out.txt").write_text("a\nb\n")
    # A command deleted it, then the user undid that: back as it was, listed.
    s.keep("undone.md", b"s\n", source="shell", at=old)
    (s.ws / "undone.md").write_text("s\n")
    # A file tool's write lists even back as it was: the chat did write it.
    s.keep("tool.bin", exe)
    (s.ws / "tool.bin").write_bytes(exe)
    paths = ["python.exe", "read.txt", "out.txt", "undone.md", "tool.bin"]
    body = _changes(s, paths)
    assert _rows(body) == {
        "out.txt": ("modified", 1, 0, "version"),
        "undone.md": (None, None, None, "version"),
        "tool.bin": (None, None, None, "version"),
    }


@needs_git
def test_in_git_a_program_a_command_ran_leaves_its_folder_folded(
    served: Any,
) -> None:
    s = served()
    _git(s.ws, "init", "-q")
    _git(s.ws, "commit", "-q", "--allow-empty", "-m", "first")
    scripts = s.ws / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "python.exe").write_bytes(b"MZ\x00")
    (scripts / "pip.exe").write_bytes(b"MZ\x01")
    s.keep(".venv/Scripts/python.exe", b"MZ\x00", source="shell")
    body = _changes(s, [".venv/Scripts/python.exe"])
    # Git's own view of it, folded: not the chat's, nor every file inside.
    rows = [(f["path"], f["is_dir"], f["touched"]) for f in body["files"]]
    assert [r for r in rows if r[0].startswith(".venv")] == [(".venv", True, False)]
    assert not any(touched for *_, touched in rows)


def test_a_file_past_the_diffs_limit_costs_no_budget(
    served: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(originals_module, "COUNT_BUDGET", 30)
    s = served()
    s.keep("huge.txt", b"small\n")
    (s.ws / "huge.txt").write_bytes(b"x" * (originals_module.MAX_DIFF_BYTES + 1))
    body = _changes(s, ["huge.txt"])
    # Never comparable, so never "uncounted": it falls back (here, to nothing).
    assert body["uncounted"] is False
    assert _rows(body)["huge.txt"] == (None, None, None, None)


@pytest.mark.parametrize("spelled", ["./gone.txt", "{root}/gone.txt"])
def test_a_deleted_file_lists_however_the_chat_spelled_it(
    served: Any, spelled: str
) -> None:
    s = served()
    s.keep("gone.txt", b"x\n")
    body = _changes(s, [spelled.format(root=s.root)])
    assert _rows(body) == {"gone.txt": ("deleted", None, 1, "version")}


@needs_git
def test_head_says_whether_there_is_a_commit_and_base_where_counts_came_from(
    served: Any,
) -> None:
    s = served()
    _git(s.ws, "init", "-q")
    assert _changes(s, [])["head"] is False  # no commit yet
    _git(s.ws, "add", ".")
    _git(s.ws, "commit", "-q", "-m", "first")
    (s.ws / "staged.txt").write_text("1\n2\n")
    _git(s.ws, "add", "staged.txt")
    body = _changes(s, ["staged.txt"])
    assert body["head"] is True
    # A staged new file's counts are HEAD's, and say so.
    assert _rows(body)["staged.txt"] == ("added", 2, 0, "head")
