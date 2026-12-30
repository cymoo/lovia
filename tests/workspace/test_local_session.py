"""LocalWorkspaceSession behavior: path safety, files, search, shell."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import os
import platform
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import weakref
from dataclasses import replace
from pathlib import Path

import pytest

from lovia.approvals import Verdict
from lovia.exceptions import UserError
from lovia.workspace import local as local_module
from lovia.workspace.local import LocalWorkspaceSession
from lovia.workspace import (
    CommandRule,
    PathRule,
    PermissionDeniedError,
    Workspace,
    WorkspaceClosedError,
    WorkspaceError,
    WorkspaceLimits,
    WorkspacePolicy,
)
from lovia.workspace.types import RootFacts
from lovia.workspace.workspace import render_instructions


async def _session(tmp_path, **kwargs) -> LocalWorkspaceSession:
    return LocalWorkspaceSession(root=str(tmp_path), **kwargs)


def _asks_outside(**kwargs) -> WorkspacePolicy:
    """coding, but asking before reads outside the root (it allows them)."""
    return replace(WorkspacePolicy.coding(**kwargs), read_outside="ask")


# ---------------------------------------------------------------------------
# Path ACL enforcement
# ---------------------------------------------------------------------------


async def test_outside_paths_denied_by_default_policy(tmp_path) -> None:
    # The bare WorkspacePolicy() defaults are conservative: reads and writes
    # outside the root are denied (coding softens reads to "ask").
    session = await _session(tmp_path)
    with pytest.raises(PermissionDeniedError, match="outside the workspace"):
        await session.read_text("/etc/passwd")
    with pytest.raises(PermissionDeniedError):
        await session.read_text("../outside.txt")
    with pytest.raises(PermissionDeniedError):
        await session.write_text("a/../../escape.txt", "x")


async def test_absolute_path_inside_root_is_accepted(tmp_path) -> None:
    (tmp_path / "a.txt").write_text("hi", encoding="utf-8")
    session = await _session(tmp_path)
    result = await session.read_text(str(tmp_path / "a.txt"))
    assert result.content == "hi"
    assert result.path == "a.txt"  # reported workspace-relative


async def test_symlink_is_judged_by_its_target(tmp_path) -> None:
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (tmp_path / "link.txt").symlink_to(outside)

    # Default policy: the target is outside -> denied.
    session = await _session(tmp_path)
    with pytest.raises(PermissionDeniedError):
        await session.read_text("link.txt")

    # A policy that grants the target's location makes the same link readable.
    granted = await _session(
        tmp_path,
        policy=WorkspacePolicy(
            path_rules=(PathRule(outside.parent.as_posix(), "allow", ops=("read",)),)
        ),
    )
    assert (await granted.read_text("link.txt")).content == "secret"

    # trusted reads anywhere, so the link works there too.
    trusted = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    assert (await trusted.read_text("link.txt")).content == "secret"


async def test_session_decide_path_reports_ask_for_outside_reads(tmp_path) -> None:
    assert WorkspacePolicy.coding().read_outside == "allow"
    session = await _session(tmp_path, policy=_asks_outside())
    assert session.decide_path("/etc/hosts").action == "ask"
    assert session.decide_path("inside.txt").action == "allow"
    assert session.decide_path("/etc/hosts", write=True).action == "deny"
    # "ask" passes at the session level: approval is gated by the tool layer.
    (tmp_path.parent / "shared.txt").write_text("ok", encoding="utf-8")
    result = await session.read_text((tmp_path.parent / "shared.txt").as_posix())
    assert result.content == "ok"


async def test_trusted_runs_commands_that_write_outside_the_root(tmp_path) -> None:
    # "Full access" used to stop at every `> /outside/file` while `tee` wrote
    # the same file unasked.
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    for command in (
        "mkdir -p /etc/docker.d && printf 'x' > /etc/docker.d/proxy.conf",
        "openssl s_client </dev/null 2>/dev/null > /tmp/chain.txt; ls /tmp",
        "tee /etc/pip.conf",
    ):
        assert session.decide_command(command).action == "allow", command
    assert session.decide_path("/etc/pip.conf", write=True).action == "allow"
    # The baseline still holds out there.
    assert session.decide_command("echo k > ~/.ssh/authorized_keys").action == "deny"
    assert session.decide_command("cat ~/.lovia/config.json").action == "deny"


async def test_closed_session_refuses_operations(tmp_path) -> None:
    session = await _session(tmp_path)
    await session.close()
    with pytest.raises(WorkspaceClosedError):
        await session.read_text("x.txt")


# ---------------------------------------------------------------------------
# Policy enforcement at the session level
# ---------------------------------------------------------------------------


async def test_readonly_policy_blocks_writes_and_edits(tmp_path) -> None:
    (tmp_path / "a.txt").write_text("hi", encoding="utf-8")
    session = await _session(tmp_path, policy=WorkspacePolicy.readonly())
    assert (await session.read_text("a.txt")).content == "hi"
    with pytest.raises(PermissionDeniedError):
        await session.write_text("a.txt", "new")
    with pytest.raises(PermissionDeniedError):
        await session.edit_text("a.txt", "hi", "bye")


async def test_denied_paths_are_unreadable_and_hidden(tmp_path) -> None:
    (tmp_path / ".env").write_text("KEY=1", encoding="utf-8")
    (tmp_path / "app.py").write_text("print('SECRET_REF')", encoding="utf-8")
    policy = WorkspacePolicy(denied_paths=(".env",))
    session = await _session(tmp_path, policy=policy)
    with pytest.raises(PermissionDeniedError):
        await session.read_text(".env")
    listed = await session.list_files(".", include_hidden=True)
    assert ".env" not in [e.path for e in listed]
    matches = await session.grep("KEY", path=".")
    assert matches == []


async def test_session_run_refuses_denied_commands(tmp_path) -> None:
    session = await _session(
        tmp_path,
        policy=WorkspacePolicy.trusted(command_rules=(CommandRule("rm", "deny"),)),
    )
    with pytest.raises(PermissionDeniedError):
        await session.run("rm -rf .")


# ---------------------------------------------------------------------------
# Read / write / edit
# ---------------------------------------------------------------------------


async def test_read_with_line_ranges_and_truncation(tmp_path) -> None:
    (tmp_path / "big.txt").write_text(
        "\n".join(f"line{i}" for i in range(1, 101)), encoding="utf-8"
    )
    session = await _session(tmp_path, limits=WorkspaceLimits(max_file_read_chars=30))
    page = await session.read_text("big.txt", start=2, end=3)
    assert page.content == "line2\nline3\n"
    assert page.start == 2 and page.end == 3 and page.total_lines == 100
    assert page.truncated is True  # there are more lines after the range

    clipped = await session.read_text("big.txt")
    assert clipped.truncated is True
    assert "truncated" in clipped.content


async def test_read_guards_against_oversized_files(tmp_path) -> None:
    (tmp_path / "huge.txt").write_text(
        "\n".join(f"line{i}" for i in range(1, 2001)), encoding="utf-8"
    )
    # A tiny byte cap forces the oversized path without a real huge file.
    session = await _session(tmp_path, limits=WorkspaceLimits(max_file_read_bytes=200))
    result = await session.read_text("huge.txt")
    assert result.truncated is True
    # Only a bounded prefix was read, so far fewer than the 2000 real lines.
    assert 0 < result.total_lines < 2000


async def test_read_oversized_appends_note_when_not_char_clipped(tmp_path) -> None:
    # The byte cap cuts the file, but the prefix fits under the char cap so
    # clip_text adds nothing — read_text must still flag the partial read.
    (tmp_path / "huge.txt").write_text(
        "\n".join(f"line{i}" for i in range(1, 2001)), encoding="utf-8"
    )
    session = await _session(tmp_path, limits=WorkspaceLimits(max_file_read_bytes=200))
    result = await session.read_text("huge.txt")
    assert result.truncated is True
    assert "leading portion" in result.content


async def test_read_past_eof_is_empty_not_backwards(tmp_path) -> None:
    (tmp_path / "f.txt").write_text("a\nb\nc\n", encoding="utf-8")
    session = await _session(tmp_path)
    result = await session.read_text("f.txt", start=10)
    assert result.content == "" and result.total_lines == 3 and result.start == 10


async def test_read_empty_file(tmp_path) -> None:
    (tmp_path / "empty.txt").write_text("", encoding="utf-8")
    session = await _session(tmp_path)
    result = await session.read_text("empty.txt")
    assert result.content == "" and result.total_lines == 0


async def test_read_file_without_trailing_newline(tmp_path) -> None:
    (tmp_path / "f.txt").write_text("one\ntwo", encoding="utf-8")  # no final newline
    session = await _session(tmp_path)
    result = await session.read_text("f.txt")
    assert result.total_lines == 2 and result.content == "one\ntwo"
    assert result.truncated is False


async def test_read_end_beyond_total_clamps(tmp_path) -> None:
    (tmp_path / "f.txt").write_text("a\nb\nc\n", encoding="utf-8")
    session = await _session(tmp_path)
    result = await session.read_text("f.txt", start=1, end=999)
    assert result.content == "a\nb\nc\n" and result.end == 3
    assert result.truncated is False


async def test_read_invalid_ranges_raise(tmp_path) -> None:
    (tmp_path / "f.txt").write_text("a\nb\n", encoding="utf-8")
    session = await _session(tmp_path)
    for kwargs in ({"start": 0}, {"end": 0}, {"start": 3, "end": 2}):
        with pytest.raises(WorkspaceError):
            await session.read_text("f.txt", **kwargs)  # type: ignore[arg-type]


async def test_read_directory_raises(tmp_path) -> None:
    (tmp_path / "dir").mkdir()
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="Not a file"):
        await session.read_text("dir")


async def test_read_binary_file_is_refused(tmp_path) -> None:
    # SQLite-style header: text prefix, NUL within the sniff window.
    (tmp_path / "data.db").write_bytes(b"SQLite format 3\x00" + b"\x00\x01" * 64)
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="Binary file") as exc:
        await session.read_text("data.db")
    assert "shell" in str(exc.value)  # the hint names the escape hatch


async def test_read_utf16_is_refused_as_binary(tmp_path) -> None:
    # UTF-16 text is full of NULs — refused like grep/edit, not decoded to soup.
    (tmp_path / "f.txt").write_bytes("hello world".encode("utf-16"))
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="Binary file"):
        await session.read_text("f.txt")


async def test_read_legacy_encoding_is_refused(tmp_path) -> None:
    # GBK Chinese has no NULs; the replacement-ratio guard catches it.
    (tmp_path / "gbk.txt").write_bytes("中文内容,历史遗留编码。\n".encode("gbk") * 20)
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="Not UTF-8") as exc:
        await session.read_text("gbk.txt")
    assert "iconv" in str(exc.value)


async def test_read_mostly_utf8_with_stray_bytes_still_reads(tmp_path) -> None:
    # A few undecodable bytes must not trip the ratio guard — lenient decode
    # with isolated U+FFFD beats refusing a 99%-readable file.
    (tmp_path / "f.txt").write_bytes(b"ok line\n" * 100 + b"\xff\xfe\n")
    session = await _session(tmp_path)
    result = await session.read_text("f.txt")
    assert result.total_lines == 101 and "\ufffd" in result.content


async def test_read_binary_checked_before_paging(tmp_path) -> None:
    # start/end must not bypass the sniff — page 2 of a binary is still binary.
    (tmp_path / "blob.bin").write_bytes(b"a\nb\n\x00rest\n")
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="Binary file"):
        await session.read_text("blob.bin", start=1, end=2)


async def test_write_create_only_and_nested_dirs(tmp_path) -> None:
    session = await _session(tmp_path)
    created = await session.write_text("a/b/new.txt", "data", create_only=True)
    assert created.action == "created"
    blocked = await session.write_text("a/b/new.txt", "other", create_only=True)
    assert blocked.ok is False and blocked.action == "unchanged"


async def test_write_bytes_roundtrip_create_only_and_gate(tmp_path) -> None:
    raw = bytes(range(256))  # not valid UTF-8: must land untouched
    session = await _session(tmp_path, policy=WorkspacePolicy.coding())
    created = await session.write_bytes("out/blob.bin", raw, create_only=True)
    assert created.action == "created" and created.bytes_written == 256
    assert (tmp_path / "out" / "blob.bin").read_bytes() == raw

    blocked = await session.write_bytes("out/blob.bin", b"other", create_only=True)
    assert blocked.ok is False and blocked.action == "unchanged"
    assert (tmp_path / "out" / "blob.bin").read_bytes() == raw

    updated = await session.write_bytes("out/blob.bin", b"\x00\x01")
    assert updated.action == "updated"
    assert (tmp_path / "out" / "blob.bin").read_bytes() == b"\x00\x01"

    # Same gate as write_text.
    readonly = await _session(tmp_path, policy=WorkspacePolicy.readonly())
    with pytest.raises(PermissionDeniedError):
        await readonly.write_bytes("out/blob.bin", b"x")


async def test_edit_exact_replace_and_failures(tmp_path) -> None:
    (tmp_path / "code.py").write_text("x = 1\ny = 1\n", encoding="utf-8")
    session = await _session(tmp_path)

    missing = await session.edit_text("code.py", "z = 9", "z = 10")
    assert missing.ok is False and "not found" in (missing.message or "")

    ambiguous = await session.edit_text("code.py", "= 1", "= 2")
    assert ambiguous.ok is False and ambiguous.replacements == 2
    assert "replace_all" in (ambiguous.message or "")

    everywhere = await session.edit_text("code.py", "= 1", "= 2", replace_all=True)
    assert everywhere.ok is True and everywhere.replacements == 2
    assert (tmp_path / "code.py").read_text() == "x = 2\ny = 2\n"

    single = await session.edit_text("code.py", "x = 2", "x = 3")
    assert single.ok and single.changed and single.replacements == 1


async def test_edit_empty_old_is_rejected(tmp_path) -> None:
    (tmp_path / "a.txt").write_text("hi", encoding="utf-8")
    session = await _session(tmp_path)
    result = await session.edit_text("a.txt", "", "new")
    assert result.ok is False and "must not be empty" in (result.message or "")


async def test_edit_noop_when_old_equals_new(tmp_path) -> None:
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    session = await _session(tmp_path)
    result = await session.edit_text("a.txt", "hello", "hello")
    assert result.ok is True and result.changed is False and result.replacements == 1


async def test_edit_refuses_non_utf8_and_leaves_bytes_intact(tmp_path) -> None:
    raw = b"caf\xe9 = 1\n"  # lone 0xe9 is not valid UTF-8
    (tmp_path / "bin.txt").write_bytes(raw)
    session = await _session(tmp_path)
    result = await session.edit_text("bin.txt", "= 1", "= 2")
    assert result.ok is False and "UTF-8" in (result.message or "")
    # The original bytes must be untouched, not rewritten with U+FFFD.
    assert (tmp_path / "bin.txt").read_bytes() == raw


async def test_write_to_root_is_rejected(tmp_path) -> None:
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="root as a file"):
        await session.write_text(".", "data")


async def test_write_overwrite_and_unicode_roundtrip(tmp_path) -> None:
    session = await _session(tmp_path)
    first = await session.write_text("f.txt", "one")
    assert first.action == "created"
    second = await session.write_text("f.txt", "二 🚀")
    assert second.action == "updated"
    assert (await session.read_text("f.txt")).content == "二 🚀"


# ---------------------------------------------------------------------------
# Stale-edit check
# ---------------------------------------------------------------------------


def _touch_later(p) -> None:
    """Change ``p`` behind the session's back without changing its size, so
    only the mtime can tell."""
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


async def test_an_edit_after_an_outside_change_is_refused_until_reread(
    tmp_path,
) -> None:
    f = tmp_path / "f.py"
    f.write_text("a = 1\nb = 2\n", encoding="utf-8")
    session = await _session(tmp_path)
    await session.read_text("f.py")
    f.write_text("a = 1\nb = 20\n", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="changed after it was last read") as e:
        await session.edit_text("f.py", "a = 1", "a = 10")
    assert e.value.hint and "Read it again" in e.value.hint
    assert f.read_text(encoding="utf-8") == "a = 1\nb = 20\n"

    await session.read_text("f.py")
    assert (await session.edit_text("f.py", "a = 1", "a = 10")).ok
    assert f.read_text(encoding="utf-8") == "a = 10\nb = 20\n"


async def test_a_write_after_an_outside_change_is_refused(tmp_path) -> None:
    f = tmp_path / "f.txt"
    f.write_text("mine", encoding="utf-8")
    session = await _session(tmp_path)
    await session.read_text("f.txt")
    _touch_later(f)  # same size: the mtime alone gives it away
    with pytest.raises(WorkspaceError, match="changed after it was last read"):
        await session.write_text("f.txt", "over")
    assert f.read_text(encoding="utf-8") == "mine"


async def test_a_read_file_deleted_outside_is_not_written_back(tmp_path) -> None:
    f = tmp_path / "f.txt"
    f.write_text("x", encoding="utf-8")
    session = await _session(tmp_path)
    await session.read_text("f.txt")
    f.unlink()
    with pytest.raises(WorkspaceError, match="deleted after it was last read") as e:
        await session.write_text("f.txt", "back")
    assert e.value.hint
    with pytest.raises(WorkspaceError, match="deleted"):
        await session.write_text("f.txt", "back", create_only=True)
    assert not f.exists()

    # Reading it again sees it gone; then it may be created anew.
    with pytest.raises(WorkspaceError, match="Not a file"):
        await session.read_text("f.txt")
    assert (await session.write_text("f.txt", "new")).action == "created"


async def test_a_file_never_read_is_written_and_edited_freely(tmp_path) -> None:
    f = tmp_path / "f.txt"
    f.write_text("one two", encoding="utf-8")
    session = await _session(tmp_path)
    assert (await session.edit_text("f.txt", "one", "1")).ok
    f.write_text("1 two three", encoding="utf-8")  # after the session's edit…
    session2 = await _session(tmp_path)
    # … a session that never saw it has no baseline to be stale against.
    assert (await session2.write_text("f.txt", "fresh")).action == "updated"
    f.unlink()
    assert (await session2.write_text("g.txt", "g")).action == "created"


async def test_own_writes_and_edits_move_the_baseline(tmp_path) -> None:
    (tmp_path / "f.txt").write_text("a b c", encoding="utf-8")
    session = await _session(tmp_path)
    await session.read_text("f.txt")
    assert (await session.edit_text("f.txt", "a", "A")).ok
    assert (await session.edit_text("f.txt", "b", "B")).ok
    await session.write_text("f.txt", "x y")
    assert (await session.edit_text("f.txt", "x", "X")).ok
    await session.write_text("new.txt", "n", create_only=True)
    assert (await session.edit_text("new.txt", "n", "N")).ok
    assert (tmp_path / "f.txt").read_text(encoding="utf-8") == "X y"


async def test_a_paged_read_guards_the_whole_file(tmp_path) -> None:
    f = tmp_path / "f.txt"
    f.write_text("one\ntwo\nthree\n", encoding="utf-8")
    session = await _session(tmp_path)
    page = await session.read_text("f.txt", start=1, end=1)
    assert page.content == "one\n" and page.truncated
    f.write_text("one\ntwo\nTHREE!\n", encoding="utf-8")  # past the page read
    with pytest.raises(WorkspaceError, match="changed"):
        await session.edit_text("f.txt", "one", "1")


async def test_every_spelling_of_a_file_shares_one_baseline(tmp_path) -> None:
    f = tmp_path / "real.txt"
    f.write_text("v1", encoding="utf-8")
    (tmp_path / "link.txt").symlink_to(f)
    session = await _session(tmp_path)
    spellings = ["link.txt", str(f), "./sub/../real.txt"]
    if (tmp_path / "REAL.TXT").exists():  # a case-insensitive volume
        spellings.append("REAL.TXT")
    for spelling in spellings:
        await session.read_text(spelling)
        _touch_later(f)
        with pytest.raises(WorkspaceError, match="changed"):
            await session.edit_text("real.txt", "v1", "v2")
        await session.read_text("real.txt")
        _touch_later(f)
        with pytest.raises(WorkspaceError, match="changed"):
            await session.write_text(spelling, "v2")
        await session.read_text(spelling)
    assert f.read_text(encoding="utf-8") == "v1"


@pytest.fixture
def case_sensitive_dir(tmp_path):
    """A directory on a case-sensitive volume: tmp_path where it already is
    (Linux), a throwaway disk image on macOS."""
    (tmp_path / "probe").touch()
    if not (tmp_path / "PROBE").exists():
        yield tmp_path
        return
    if sys.platform != "darwin" or not shutil.which("hdiutil"):
        pytest.skip("no case-sensitive volume to test on")
    image, mnt = tmp_path / "cs.dmg", tmp_path / "mnt"
    made = subprocess.run(
        ["hdiutil", "create", "-quiet", "-size", "8m", "-fs", "Case-sensitive APFS"]
        + ["-volname", "lovia-cs", str(image)],
        capture_output=True,
    )
    attached = made.returncode == 0 and (
        subprocess.run(
            ["hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", str(mnt)]
            + [str(image)],
            capture_output=True,
        ).returncode
        == 0
    )
    if not attached:
        pytest.skip("could not mount a case-sensitive disk image")
    try:
        yield mnt
    finally:
        subprocess.run(["hdiutil", "detach", "-quiet", "-force", str(mnt)])


async def test_case_spellings_stay_apart_where_the_volume_minds_case(
    case_sensitive_dir,
) -> None:
    # Foo.txt and foo.txt are two files here: reading the missing one must
    # not clear the other's baseline.
    f = case_sensitive_dir / "Foo.txt"
    f.write_text("v1", encoding="utf-8")
    session = await _session(case_sensitive_dir)
    await session.read_text("Foo.txt")
    f.write_text("outside", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="Not a file"):
        await session.read_text("foo.txt")
    with pytest.raises(WorkspaceError, match="changed after it was last read"):
        await session.write_text("Foo.txt", "over")
    assert f.read_text(encoding="utf-8") == "outside"
    # … and the other file, never read, is its own.
    assert (await session.write_text("foo.txt", "new")).action == "created"


async def test_a_new_session_does_not_inherit_baselines(tmp_path) -> None:
    # A restarted server, a resumed run: nothing read yet, nothing stale.
    f = tmp_path / "f.txt"
    f.write_text("a", encoding="utf-8")
    first = await _session(tmp_path)
    await first.read_text("f.txt")
    await first.close()
    f.write_text("ab", encoding="utf-8")
    second = await _session(tmp_path)
    assert (await second.edit_text("f.txt", "ab", "abc")).ok


# ---------------------------------------------------------------------------
# list_files: plain listing and glob mode
# ---------------------------------------------------------------------------


async def test_list_children_sorted_dirs_first(tmp_path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")
    (tmp_path / ".hidden").write_text("h", encoding="utf-8")
    session = await _session(tmp_path)
    entries = await session.list_files(".")
    assert [(e.path, e.is_dir) for e in entries] == [("src", True), ("b.txt", False)]
    with_hidden = await session.list_files(".", include_hidden=True)
    assert ".hidden" in [e.path for e in with_hidden]


async def test_list_with_glob_pattern(tmp_path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a", encoding="utf-8")
    (tmp_path / "src" / "b.txt").write_text("b", encoding="utf-8")
    (tmp_path / "top.py").write_text("t", encoding="utf-8")
    session = await _session(tmp_path)
    entries = await session.list_files(".", pattern="**/*.py")
    assert [e.path for e in entries] == ["src/a.py", "top.py"]


async def test_list_glob_too_many_matches_truncates(tmp_path) -> None:
    for i in range(5):
        (tmp_path / f"f{i}.txt").write_text("x", encoding="utf-8")
    session = await _session(tmp_path)
    matched = await session.list_files(".", pattern="*.txt", max_results=3)
    # Truncate-and-flag rather than raising, so the model still gets results.
    assert len(matched) == 3
    assert getattr(matched, "truncated", False) is True


# ---------------------------------------------------------------------------
# grep
# ---------------------------------------------------------------------------


async def test_grep_finds_lines_with_metadata(tmp_path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        "def foo():\n    return 42\n", encoding="utf-8"
    )
    (tmp_path / "notes.md").write_text("Returns nothing.\n", encoding="utf-8")
    session = await _session(tmp_path)

    matches = await session.grep("return", ignore_case=False)
    assert [(m.path, m.line) for m in matches] == [("src/app.py", 2)]

    ci = await session.grep("return", ignore_case=True)
    assert {m.path for m in ci} == {"src/app.py", "notes.md"}

    only_md = await session.grep("return", glob="*.md", ignore_case=True)
    assert [m.path for m in only_md] == ["notes.md"]


async def test_grep_skips_binary_and_caps_matches(tmp_path) -> None:
    (tmp_path / "blob.bin").write_bytes(b"return\0binary")
    (tmp_path / "many.txt").write_text("hit\n" * 50, encoding="utf-8")
    session = await _session(tmp_path)
    assert await session.grep("return") == []
    capped = await session.grep("hit", max_matches=10)
    assert len(capped) == 10


async def test_grep_invalid_regex_raises(tmp_path) -> None:
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="Invalid regular expression"):
        await session.grep("(unclosed")


async def test_list_truncates_instead_of_raising(tmp_path) -> None:
    for i in range(10):
        (tmp_path / f"f{i}.txt").write_text("x", encoding="utf-8")
    session = await _session(tmp_path, limits=WorkspaceLimits(max_list_results=4))
    children = await session.list_files(".")
    assert len(children) == 4  # capped, not an error
    assert getattr(children, "truncated", False) is True
    matched = await session.list_files(".", pattern="*.txt")
    assert len(matched) == 4
    assert getattr(matched, "truncated", False) is True


async def test_grep_include_hidden_and_skips_escaping_symlink(tmp_path) -> None:
    (tmp_path / ".secret.txt").write_text("token", encoding="utf-8")
    (tmp_path / "visible.txt").write_text("token", encoding="utf-8")
    session = await _session(tmp_path)
    assert [m.path for m in await session.grep("token")] == ["visible.txt"]
    incl = await session.grep("token", include_hidden=True)
    assert {m.path for m in incl} == {".secret.txt", "visible.txt"}

    # A symlinked file pointing outside the root is not searched through.
    outside = tmp_path.parent / "outside_secret.txt"
    outside.write_text("token", encoding="utf-8")
    (tmp_path / "link.txt").symlink_to(outside)
    assert "link.txt" not in {m.path for m in await session.grep("token")}


async def test_grep_skips_oversized_files(tmp_path) -> None:
    (tmp_path / "big.txt").write_text("needle\n" + "x\n" * 1000, encoding="utf-8")
    (tmp_path / "small.txt").write_text("needle\n", encoding="utf-8")
    session = await _session(tmp_path, limits=WorkspaceLimits(max_grep_file_bytes=50))
    assert [m.path for m in await session.grep("needle")] == ["small.txt"]


async def test_grep_clips_long_lines(tmp_path) -> None:
    (tmp_path / "f.txt").write_text("needle " + "z" * 1000 + "\n", encoding="utf-8")
    session = await _session(tmp_path, limits=WorkspaceLimits(max_grep_line_chars=20))
    matches = await session.grep("needle")
    assert len(matches) == 1 and len(matches[0].text) <= 20


async def test_grep_reports_nested_relative_paths(tmp_path) -> None:
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b" / "deep.txt").write_text("needle\n", encoding="utf-8")
    session = await _session(tmp_path)
    assert [m.path for m in await session.grep("needle")] == ["a/b/deep.txt"]


async def test_bulk_walks_skip_ask_gated_files(tmp_path) -> None:
    # A rule's ``ask`` cannot be answered mid-walk, so list / glob / grep leave
    # the entry out — hidden or not, nested or not, through a symlink or not —
    # while reading the file by name still asks.
    (tmp_path / ".env").write_text("TOKEN=synthetic\n", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / ".env.local").write_text("TOKEN=nested\n", encoding="utf-8")
    (tmp_path / "ok.txt").write_text("TOKEN=visible\n", encoding="utf-8")
    (tmp_path / "alias.txt").symlink_to(tmp_path / ".env")
    session = await _session(tmp_path, policy=WorkspacePolicy.coding())
    assert session.decide_path(".env").action == "ask"
    assert {m.path for m in await session.grep("TOKEN", include_hidden=True)} == {
        "ok.txt"
    }
    listed = {e.path for e in await session.list_files(".", include_hidden=True)}
    assert ".env" not in listed and "alias.txt" not in listed and "ok.txt" in listed
    globbed = {e.path for e in await session.list_files(".", pattern="**/.env*")}
    assert globbed == set()


async def test_listing_an_approved_outside_directory_shows_its_entries(
    tmp_path,
) -> None:
    # The outside directory itself was the approved subject: its entries are
    # covered by that approval (the same default ask), but a rule-gated file
    # inside it is still skipped.
    outside = tmp_path.parent / "shared_dir"
    outside.mkdir(exist_ok=True)
    (outside / "notes.txt").write_text("needle\n", encoding="utf-8")
    # A credential store (baseline deny) and a .env (baseline ask, inside the
    # root or out): both stay hidden.
    (outside / "id_rsa").write_text("needle\n", encoding="utf-8")
    (outside / ".env").write_text("needle\n", encoding="utf-8")
    session = await _session(tmp_path, policy=_asks_outside())
    assert session.decide_path(str(outside)).action == "ask"  # the tool asks once
    names = {
        e.path.rsplit("/", 1)[-1]
        for e in await session.list_files(str(outside), include_hidden=True)
    }
    assert "notes.txt" in names and not {"id_rsa", ".env"} & names
    found = {
        m.path.rsplit("/", 1)[-1]
        for m in await session.grep("needle", path=str(outside), include_hidden=True)
    }
    assert found == {"notes.txt"}


async def test_allowed_commands_still_meet_the_path_rules(tmp_path) -> None:
    # With the optional allow bundles enabled, the guard still holds the
    # baseline for them: a credential named bare is denied even for a
    # name-only command, a protected config named by an output option asks,
    # and content readers (`cat`) ask on their own — read_file is the reader.
    from lovia.workspace import DEV_TOOLS, READ_ONLY

    (tmp_path / "id_rsa").write_text("secret", encoding="utf-8")
    session = await _session(
        tmp_path,
        policy=WorkspacePolicy.coding(command_rules=READ_ONLY + DEV_TOOLS),
    )
    assert session.decide_command("ls -l id_rsa").action == "deny"
    assert session.decide_command("cat id_rsa").action == "deny"
    assert session.decide_command("ls -la").action == "allow"
    assert session.decide_command("cat README").action == "ask"
    # Every spelling of "write through an option" stops at the session too.
    for cmd in (
        "tree -o .git/config .",
        "tree '-o.git/config' .",
        "ls -lo .git/config",
        "tree in#1 -o .git/config",
        "git log --output=.git/config",
        # Reads the guard cannot see: a tree walked by the tool, a glob.
        "grep -R TOKEN .",
        "git diff --no-index . /tmp",
        "ls *",
    ):
        assert session.decide_command(cmd).action == "ask", cmd
    assert session.decide_command("git log --stat").action == "allow"


async def test_coding_reads_outside_but_an_allowed_command_naming_it_asks(
    tmp_path,
) -> None:
    # coding reads outside the root unasked (file tools, gray commands), but
    # a path argument may be a write the guard cannot tell from a read: a
    # command that would run unasked asks when it names one, with the
    # directory as the grant. One that asks anyway gets no reason added.
    from lovia.workspace import DEV_TOOLS, READ_ONLY

    outside = tmp_path.parent / "elsewhere"
    outside.mkdir(exist_ok=True)
    where = os.path.realpath(outside)
    session = await _session(
        tmp_path, policy=WorkspacePolicy.coding(command_rules=READ_ONLY + DEV_TOOLS)
    )
    assert session.decide_path(str(outside / "a.conf")).action == "allow"
    for cmd in (
        f"ruff format {outside}",
        f"pytest --basetemp={outside}/t",
        f"ls {outside}",
    ):
        verdict = session.decide_command(cmd)
        assert verdict.action == "ask" and "outside the workspace" in verdict.reason, (
            cmd
        )
        assert verdict.scopes == (f"read:{where}",), cmd
    assert session.decide_command(f"curl -o /dev/null {outside}") == Verdict(
        "ask", "", ("shell:curl",)
    )
    # The working directory is where a bare `pytest` / `ruff format` writes.
    for cmd in ("pytest", "pytest --cache-clear", "ruff format"):
        verdict = session.decide_command(cmd, cwd=str(outside))
        assert verdict.action == "ask" and verdict.scopes == (f"read:{where}",), cmd
    assert session.decide_command("pytest").action == "allow"
    # Streams are no paths; trusted writes outside anyway.
    assert session.decide_command("ls 2>/dev/null").action == "allow"
    trusted = await _session(
        tmp_path, policy=WorkspacePolicy.trusted(command_rules=READ_ONLY)
    )
    assert trusted.decide_command(f"ls {outside}").action == "allow"


async def test_grep_follows_symlinks_within_an_approved_outside_directory(
    tmp_path,
) -> None:
    outside = tmp_path.parent / "shared_links"
    outside.mkdir(exist_ok=True)
    (outside / "notes.txt").write_text("needle\n", encoding="utf-8")
    link = outside / "alias.txt"
    if not link.exists():
        link.symlink_to(outside / "notes.txt")
    escaping = outside / "escape.txt"
    if not escaping.exists():
        escaping.symlink_to(tmp_path.parent / "elsewhere_needle.txt")
    (tmp_path.parent / "elsewhere_needle.txt").write_text("needle\n", encoding="utf-8")
    session = await _session(tmp_path, policy=_asks_outside())
    # The link stays within the approved directory: covered. The one that
    # escapes it does not ride on that approval.
    found = {
        m.path.rsplit("/", 1)[-1]
        for m in await session.grep("needle", path=str(outside))
    }
    assert found == {"notes.txt", "alias.txt"}
    assert [
        m.path.rsplit("/", 1)[-1]
        for m in await session.grep("needle", path=str(outside), glob="alias.txt")
    ] == ["alias.txt"]


async def test_grep_skips_denied_directories(tmp_path) -> None:
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "k.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / "ok.txt").write_text("needle\n", encoding="utf-8")
    session = await _session(
        tmp_path, policy=WorkspacePolicy(denied_paths=("secrets",))
    )
    assert [m.path for m in await session.grep("needle")] == ["ok.txt"]


async def test_grep_glob_matches_by_path(tmp_path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("needle\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text("needle\n", encoding="utf-8")
    session = await _session(tmp_path)
    only_src = await session.grep("needle", glob="src/*.py")
    assert [m.path for m in only_src] == ["src/app.py"]


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root bypasses file permissions",
)
async def test_grep_skips_unreadable_file(tmp_path) -> None:
    bad = tmp_path / "locked.txt"
    bad.write_text("needle\n", encoding="utf-8")
    (tmp_path / "ok.txt").write_text("needle\n", encoding="utf-8")
    bad.chmod(0o000)
    try:
        session = await _session(tmp_path)
        # The unreadable file is skipped (logged at debug), not a crash.
        assert [m.path for m in await session.grep("needle")] == ["ok.txt"]
    finally:
        bad.chmod(0o644)


# ---------------------------------------------------------------------------
# concurrency & lock lifecycle
# ---------------------------------------------------------------------------


async def test_concurrent_edits_do_not_corrupt(tmp_path) -> None:
    (tmp_path / "f.txt").write_text("a\nb\nc\n", encoding="utf-8")
    session = await _session(tmp_path)
    # Each edit is an atomic read-modify-write under the per-path lock, so three
    # concurrent edits to distinct lines all land (no lost update).
    await asyncio.gather(
        session.edit_text("f.txt", "a", "A"),
        session.edit_text("f.txt", "b", "B"),
        session.edit_text("f.txt", "c", "C"),
    )
    assert (tmp_path / "f.txt").read_text() == "A\nB\nC\n"


async def test_concurrent_read_during_writes_is_never_torn(tmp_path) -> None:
    (tmp_path / "f.txt").write_text("A" * 5000, encoding="utf-8")
    session = await _session(tmp_path)
    valid = {"A" * 5000, "B" * 5000}

    async def writer() -> None:
        for i in range(40):
            await session.write_text("f.txt", ("B" if i % 2 else "A") * 5000)

    async def reader() -> None:
        for _ in range(40):
            # Read shares the write lock, so it sees a complete old-or-new file.
            assert (await session.read_text("f.txt")).content in valid

    await asyncio.gather(writer(), reader(), reader())


async def test_a_cancelled_write_finishes_before_the_next_one(
    tmp_path, monkeypatch
) -> None:
    # The thread can't be stopped: a write cancelled mid-thread must hold the
    # path's lock until it ends, or a later write lands first and is then
    # overwritten by the stale one.
    session = await _session(tmp_path)
    entered, gate = threading.Event(), threading.Event()
    real = local_module._atomic_write
    calls = 0

    def slow_first(p, data):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            gate.wait(10)
        return real(p, data)

    monkeypatch.setattr(local_module, "_atomic_write", slow_first)
    first = asyncio.create_task(session.write_text("f.txt", "first"))
    await asyncio.to_thread(entered.wait, 10)
    first.cancel()
    await asyncio.sleep(0)
    first.cancel()  # a second cancellation (teardown) is held off too
    second = asyncio.create_task(session.write_text("f.txt", "second"))
    await asyncio.sleep(0.05)
    assert not first.done() and not second.done()  # both wait on the thread
    gate.set()
    await second
    with pytest.raises(asyncio.CancelledError):
        await first
    assert (tmp_path / "f.txt").read_text() == "second"


async def test_lock_map_evicts_after_use(tmp_path) -> None:
    session = await _session(tmp_path)
    for i in range(20):
        await session.write_text(f"f{i}.txt", "x")
    gc.collect()
    # Weak-valued map: no entry survives once its op is done — no unbounded growth.
    assert len(session._locks) == 0


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


async def test_run_in_relative_cwd(tmp_path) -> None:
    (tmp_path / "sub").mkdir()
    session = await _session(tmp_path)
    result = await session.run("pwd", cwd="sub")
    assert result.ok
    assert result.stdout.strip().endswith("/sub")


async def test_run_gives_the_command_no_stdin(tmp_path) -> None:
    # The host's stdin must not reach the command: here fd 0 is a pipe nobody
    # writes to, which `cat` would block on until the timeout. (pytest itself
    # points fd 0 at /dev/null, which would hide an inherited stdin.)
    read_fd, write_fd = os.pipe()
    saved = os.dup(0)
    os.dup2(read_fd, 0)
    try:
        session = await _session(tmp_path)
        result = await session.run("cat; echo done", timeout=5)
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_fd, write_fd):
            os.close(fd)
    assert result.timed_out is False
    assert result.stdout.strip() == "done"


async def test_run_timeout_kills_process(tmp_path) -> None:
    session = await _session(tmp_path)
    result = await session.run("sleep 5", timeout=0.2)
    assert result.timed_out is True and result.exit_code is None


async def test_run_output_clipped_head_and_tail(tmp_path) -> None:
    session = await _session(
        tmp_path, limits=WorkspaceLimits(max_shell_output_chars=200)
    )
    result = await session.run("seq 1 2000")
    assert result.truncated is True
    assert "truncated" in result.stdout
    assert result.stdout.startswith("1\n")  # head kept
    assert result.stdout.rstrip().endswith("2000")  # tail kept


async def test_shell_env_excludes_host_secrets_by_default(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("SUPER_SECRET_TOKEN", "leaked-value-123")
    session = await _session(tmp_path)  # inherit_env defaults to False
    result = await session.run('echo "[$SUPER_SECRET_TOKEN]"')
    assert "leaked-value-123" not in result.stdout
    # ...but a working PATH is still present, so commands run.
    assert (await session.run("echo hi")).stdout.strip() == "hi"


async def test_shell_inherit_env_passes_host_env(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SUPER_SECRET_TOKEN", "leaked-value-123")
    session = await _session(tmp_path, inherit_env=True)
    result = await session.run('echo "[$SUPER_SECRET_TOKEN]"')
    assert "leaked-value-123" in result.stdout


async def test_shell_env_explicit_passthrough(tmp_path) -> None:
    session = await _session(tmp_path, env={"MY_VAR": "hello-env"})
    result = await session.run('echo "[$MY_VAR]"')
    assert "hello-env" in result.stdout


# ---------------------------------------------------------------------------
# Virtualenv auto-activation
# ---------------------------------------------------------------------------


def _make_venv(root, name: str = ".venv") -> None:
    """A minimal directory that passes the is-a-venv check (bin/python)."""
    (root / name / "bin").mkdir(parents=True)
    (root / name / "bin" / "python").touch()


async def test_shell_activates_root_venv(tmp_path) -> None:
    _make_venv(tmp_path)
    session = await _session(tmp_path)
    result = await session.run('echo "$PATH|$VIRTUAL_ENV"')
    path, _, venv = result.stdout.strip().partition("|")
    root = tmp_path.resolve()
    assert path.startswith(str(root / ".venv" / "bin") + os.pathsep)
    assert venv == str(root / ".venv")


async def test_venv_dot_form_preferred_over_plain(tmp_path) -> None:
    _make_venv(tmp_path, ".venv")
    _make_venv(tmp_path, "venv")
    session = await _session(tmp_path)
    result = await session.run('echo "$VIRTUAL_ENV"')
    assert result.stdout.strip().endswith("/.venv")


async def test_venv_plain_name_recognized(tmp_path) -> None:
    _make_venv(tmp_path, "venv")
    session = await _session(tmp_path)
    result = await session.run('echo "$VIRTUAL_ENV"')
    assert result.stdout.strip().endswith("/venv")


def test_venv_bin_dir_selects_windows_layout_on_windows(tmp_path, monkeypatch) -> None:
    # A unit test for the host-OS branch: on Windows the Scripts/python.exe
    # layout is the one that counts. (Faking os.name through a real session is
    # impossible — pathlib would switch Path to an uninstantiable WindowsPath —
    # but _venv_bin_dir never calls the Path factory, so it can be poked here.)
    (tmp_path / ".venv" / "Scripts").mkdir(parents=True)
    (tmp_path / ".venv" / "Scripts" / "python.exe").touch()
    monkeypatch.setattr(local_module.os, "name", "nt")
    found = local_module._venv_bin_dir(tmp_path)
    assert found is not None
    assert found[1] == tmp_path / ".venv" / "Scripts"


async def test_foreign_os_venv_layout_not_activated(tmp_path) -> None:
    # A venv carrying only the *other* OS's layout can't run here, so it must
    # not half-activate — VIRTUAL_ENV set around a bin dir python never enters.
    other = ("bin", "python") if os.name == "nt" else ("Scripts", "python.exe")
    (tmp_path / ".venv" / other[0]).mkdir(parents=True)
    (tmp_path / ".venv" / other[0] / other[1]).touch()
    session = await _session(tmp_path)
    result = await session.run('echo "[$VIRTUAL_ENV]"')
    assert result.stdout.strip() == "[]"


async def test_directory_merely_named_venv_is_not_activated(tmp_path) -> None:
    (tmp_path / ".venv").mkdir()  # no interpreter inside
    (tmp_path / "venv" / "bin").mkdir(parents=True)  # bin/ but no python
    session = await _session(tmp_path)
    result = await session.run('echo "[$VIRTUAL_ENV]"')
    assert result.stdout.strip() == "[]"


async def test_venv_created_mid_session_takes_effect(tmp_path) -> None:
    # The model's own flow: create the venv, then install into it — the very
    # next command must already resolve python/pip there (fresh process per
    # run; nothing to "keep activated").
    session = await _session(tmp_path)
    assert (await session.run('echo "[$VIRTUAL_ENV]"')).stdout.strip() == "[]"
    _make_venv(tmp_path)
    result = await session.run('echo "[$VIRTUAL_ENV]"')
    assert result.stdout.strip() == f"[{tmp_path.resolve() / '.venv'}]"


async def test_venv_yields_to_explicit_env_overrides(tmp_path) -> None:
    # env= merges after activation: an explicit PATH/VIRTUAL_ENV stays the
    # user's escape hatch (echo is a shell builtin, so the bogus PATH is fine).
    _make_venv(tmp_path)
    session = await _session(
        tmp_path, env={"PATH": "/custom-bin", "VIRTUAL_ENV": "/elsewhere"}
    )
    result = await session.run('echo "$PATH|$VIRTUAL_ENV"')
    assert result.stdout.strip() == "/custom-bin|/elsewhere"


async def test_venv_drops_inherited_pythonhome(tmp_path, monkeypatch) -> None:
    # activate's behavior: a lingering host PYTHONHOME would override the
    # venv's interpreter paths.
    monkeypatch.setenv("PYTHONHOME", "/somewhere")
    _make_venv(tmp_path)
    session = await _session(tmp_path, inherit_env=True)
    result = await session.run('echo "[$PYTHONHOME]"')
    assert result.stdout.strip() == "[]"


# ---------------------------------------------------------------------------
# Workspace config
# ---------------------------------------------------------------------------


async def test_workspace_local_mode_presets_and_overrides(tmp_path) -> None:
    ws = Workspace.local(str(tmp_path), mode="readonly")
    assert ws.policy.write == "deny"
    tool_names = [t.name for t in ws.tools()]
    assert tool_names == ["read_file", "view_image", "list_files", "grep_files"]

    coding = Workspace.local(str(tmp_path), mode="coding")
    assert {t.name for t in coding.tools()} == {
        "read_file",
        "view_image",
        "list_files",
        "grep_files",
        "write_file",
        "edit_file",
        "shell",
        "read_process_output",
        "kill_process",
    }


async def test_read_bytes_roundtrip_and_cap(tmp_path) -> None:
    from lovia.workspace.errors import FileTooLargeError

    (tmp_path / "blob.bin").write_bytes(b"\x00\x01hello")
    session = await _session(tmp_path)

    fb = await session.read_bytes("blob.bin")
    assert fb.path == "blob.bin"
    assert fb.data == b"\x00\x01hello"

    # Sized before reading: the cap refuses without loading the file.
    with pytest.raises(FileTooLargeError, match="limit 3"):
        await session.read_bytes("blob.bin", max_bytes=3)


async def test_read_bytes_takes_a_file_a_piece_at_a_time(tmp_path) -> None:
    (tmp_path / "blob.bin").write_bytes(b"0123456789")
    session = await _session(tmp_path)

    assert (await session.read_bytes("blob.bin", length=4)).data == b"0123"
    assert (await session.read_bytes("blob.bin", offset=4, length=4)).data == b"4567"
    # Past what is there: fewer bytes, then none — never an error.
    assert (await session.read_bytes("blob.bin", offset=8, length=4)).data == b"89"
    assert (await session.read_bytes("blob.bin", offset=10, length=4)).data == b""
    assert (await session.read_bytes("blob.bin", offset=7)).data == b"789"
    with pytest.raises(WorkspaceError, match=">= 0"):
        await session.read_bytes("blob.bin", offset=-1)


async def test_stat_says_what_a_path_is_without_reading_it(tmp_path) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.txt").write_text("hello")
    (tmp_path / "link").symlink_to(tmp_path / "sub" / "a.txt")
    (tmp_path / ".env").write_text("SECRET=1")
    session = await _session(
        tmp_path, policy=WorkspacePolicy.readonly(denied_paths=(".env",))
    )

    entry = await session.stat("sub/a.txt")
    assert (entry.path, entry.is_dir, entry.size) == ("sub/a.txt", False, 5)
    assert entry.mtime == (tmp_path / "sub" / "a.txt").stat().st_mtime
    assert (await session.stat("sub")).is_dir
    # A link is what it leads to, named as such.
    assert (await session.stat("link")).path == "sub/a.txt"
    with pytest.raises(FileNotFoundError):
        await session.stat("nope.txt")
    # Gated like a read: what may not be read may not be sized up either.
    with pytest.raises(PermissionDeniedError):
        await session.stat(".env")
    with pytest.raises(PermissionDeniedError):
        await session.stat("/etc/hosts")


async def test_workspace_local_rejects_conflicting_policy_kwargs(tmp_path) -> None:
    with pytest.raises(Exception, match="not both"):
        Workspace.local(
            str(tmp_path),
            policy=WorkspacePolicy.coding(),
            denied_paths=(".env",),
        )


async def test_workspace_instructions_reflect_policy(tmp_path) -> None:
    ws = Workspace.local(str(tmp_path), mode="readonly", denied_paths=(".env*",))
    text = ws.instructions()
    assert "read-only" in text
    assert ".env*" in text
    # Read-only has no write tools and no shell: nothing names them, and no
    # rule about writes asks the user anything.
    for absent in ("edit_file", "write_file", "shell", "Writes to"):
        assert absent not in text

    trusted = Workspace.local(str(tmp_path), mode="trusted").instructions()
    # Only the default: a rule can still make a command wait for the user.
    assert "without approval by default" in trusted
    assert "may still ask first" in trusted
    assert "reading and writing are allowed" in trusted
    # The shell judges the paths a command names, nothing wider.
    assert "so does the shell for a command that names them" in trusted
    assert "every tool and command" not in trusted

    # An allowlist-only shell refuses what no rule covers: nothing waits.
    allowlist = render_instructions(
        replace(WorkspacePolicy.coding(), shell_default="deny"), RootFacts(name="ws")
    )
    assert "a command no rule covers is refused" in allowlist
    assert "waits for the user's approval" not in allowlist


async def test_workspace_instructions_state_no_venv_that_is_not_there(
    tmp_path,
) -> None:
    # No venv yet: the prompt says how one is picked up, never that python
    # and pip already resolve to it.
    text = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert "already resolve" not in text
    assert "one you just created included" in text
    # A directory merely named .venv is not picked up: the prompt says so.
    assert "with this host's interpreter inside" in text


async def test_workspace_instructions_state_the_root_path(tmp_path) -> None:
    # Unsaid, a model spends a step on `pwd` to learn where '.' is.
    root = tmp_path.resolve().as_posix()
    workspace = Workspace.local(str(tmp_path), mode="coding")
    text = workspace.instructions()
    assert f"Its root directory, '.', is '{root}' — address files" in text
    assert "preferred) or absolute ones, never with the workspace name" in text
    assert text.count(f"'{root}'") == 1
    assert workspace.instructions() == text  # byte-stable across runs
    assert local_module.root_facts(tmp_path.resolve(), writes=False).path == root

    # Not known (a remote root nothing has opened yet): nothing is guessed.
    unknown = render_instructions(WorkspacePolicy.coding(), RootFacts(name="ws"))
    assert "Its root directory is '.' — address files" in unknown
    # A Windows root is written as the scratch folder is: forward slashes.
    windows = render_instructions(
        WorkspacePolicy.coding(),
        RootFacts(name="ws", path="C:/Users/me/ws", system="Windows"),
    )
    assert "Its root directory, '.', is 'C:/Users/me/ws' — " in windows


@pytest.mark.skipif(platform.system() == "Windows", reason="reads the shell's pwd")
async def test_workspace_instructions_root_path_is_the_shells(tmp_path) -> None:
    # Through a symlinked root the prompt names the link's target, which is
    # where the shell starts and what the file tools resolve against.
    (real := tmp_path / "real").mkdir()
    (link := tmp_path / "link").symlink_to(real, target_is_directory=True)
    text = Workspace.local(str(link), mode="coding").instructions()
    session = LocalWorkspaceSession(link, policy=WorkspacePolicy.coding())
    for command in ("pwd", "pwd -P"):
        cwd = (await session.run(command)).stdout.strip()
        assert cwd == real.resolve().as_posix()
        assert f"Its root directory, '.', is '{cwd}'" in text
    assert link.as_posix() not in text


async def test_workspace_instructions_layout_needs_writes(tmp_path) -> None:
    # Writable workspaces carry the tidiness convention (scratch in a folder
    # outside the root, no unsolicited files); read-only ones have nothing
    # to keep tidy. No name in the user's tree is claimed: `tmp/` is theirs.
    scratch = local_module.scratch_dir(tmp_path.resolve())
    assert scratch is not None
    text = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert f"'{scratch.as_posix()}'" in text
    assert "nobody asked for" in text
    assert "'tmp/'" not in text
    # The outside-access sentence names it as the exception.
    assert "Except for the scratch folder: outside the workspace root" in text
    readonly = Workspace.local(str(tmp_path), mode="readonly").instructions()
    assert scratch.as_posix() not in readonly
    # A read-only workspace never makes one.
    (fresh := tmp_path / "fresh").mkdir()
    made = set(scratch.parent.iterdir())
    Workspace.local(str(fresh), mode="readonly").instructions()
    assert set(scratch.parent.iterdir()) == made
    # No folder to give: scratch files are deleted once done instead.
    facts = RootFacts(name="ws")
    assert "delete scratch files" in render_instructions(
        WorkspacePolicy.coding(), facts
    )


async def test_scratch_is_outside_the_root_and_writable_as_the_root(
    tmp_path: Path,
) -> None:
    root = tmp_path.resolve()
    scratch = local_module.scratch_dir(root)
    assert scratch is not None and scratch.is_dir()
    assert not scratch.is_relative_to(root)
    assert scratch.is_relative_to(local_module.private_temp_dir())
    assert local_module.scratch_dir(root) == scratch  # one per root
    script = scratch / "fix.py"
    session = LocalWorkspaceSession(root, policy=WorkspacePolicy.coding())
    try:
        await session.write_text(str(script), "print(1)\n")
        assert script.read_text() == "print(1)\n"
        assert session.decide_path(str(script)).action == "allow"
        # Removed by the system's temp cleaning mid-session: made again
        # privately, not by the write's own mkdir with the umask's modes.
        shutil.rmtree(local_module.private_temp_base())
        await session.write_text(str(scratch / "new.py"), "print(2)\n")
        assert (scratch / "new.py").read_text() == "print(2)\n"
        if os.name == "posix":
            assert local_module.private_temp_base().stat().st_mode & 0o077 == 0
        # A command naming it runs as one inside the root would; one naming
        # another outside path still asks.
        session.set_policy(replace(WorkspacePolicy.coding(), shell_default="allow"))
        assert session.decide_command(f"python {script}").action == "allow"
        assert session.decide_command(f"echo 1 > {scratch}/out.txt").action == "allow"
        outside = session.decide_command(f"cat {tmp_path.parent / 'x.txt'}")
        assert outside.action == "ask"
        # Anywhere else outside the root is as before.
        other = tmp_path.parent / "elsewhere.txt"
        assert session.decide_path(str(other), write=True).action == "deny"
        # Writable as the root is: asks when root writes ask, none when read-only.
        session.set_policy(replace(WorkspacePolicy.coding(), write="ask"))
        assert session.decide_path(str(script), write=True).action == "ask"
        session.set_policy(replace(WorkspacePolicy.coding(), write="deny"))
        assert session.decide_path(str(script), write=True).action == "deny"
        # A deployer's rule naming the folder still wins.
        held = PathRule(str(scratch), "deny")
        session.set_policy(replace(WorkspacePolicy.coding(), path_rules=(held,)))
        assert session.decide_path(str(script), write=True).action == "deny"
    finally:
        await session.close()


def test_no_scratch_when_the_temp_directory_is_in_the_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A project's own TMPDIR: a folder there would land in the user's tree.
    (inside := tmp_path / "tmp").mkdir()
    monkeypatch.setattr(local_module.tempfile, "tempdir", str(inside))
    assert local_module.scratch_dir(tmp_path.resolve()) is None
    assert not any(inside.iterdir())


async def test_workspace_instructions_follow_the_effective_rules(tmp_path) -> None:
    # Derived from the policy: the baseline's protections are stated, and an
    # override that lifts the preset's .env rule removes its sentence instead
    # of leaving a claim the policy no longer enforces.
    text = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert "Credential stores" in text and "'~/.ssh'" in text
    assert "Writes to '.git'" in text
    assert "'.env*' ask the user before being read" in text

    # Protections are baseline; a baseline composed without one drops its
    # sentence. (User path rules are not described: they are the user's.)
    from lovia.workspace.rules import (
        CREDENTIAL_PATHS,
        DANGEROUS_COMMANDS,
        PROTECTED_CONFIG,
    )

    text = Workspace.local(
        str(tmp_path),
        mode="coding",
        baseline=DANGEROUS_COMMANDS + CREDENTIAL_PATHS + PROTECTED_CONFIG,
    ).instructions()
    assert ".env*' ask" not in text and "Credential stores" in text

    bare = Workspace.local(str(tmp_path), mode="coding", baseline=()).instructions()
    assert "Credential stores" not in bare and "Writes to '.git'" not in bare

    # A write-only deny is stated as one, not filed with the credential
    # stores: a model told a folder is off-limits won't read from it.
    from lovia.workspace import PathRule

    text = Workspace.local(
        str(tmp_path),
        mode="trusted",
        baseline=(
            *CREDENTIAL_PATHS,
            PathRule("/data/in", "deny", ops={"write"}, reason="Copy it out first."),
        ),
    ).instructions()
    stores = next(line for line in text.splitlines() if "Credential stores" in line)
    assert "/data/in" not in stores
    assert "Writes to '/data/in' are refused. Copy it out first." in text


async def test_workspace_instructions_layout_follows_root_kind(tmp_path) -> None:
    # Non-repo roots get the generic placement rule; a .git entry — a dir, or
    # a *file* as in worktrees — switches to the repo's own conventions.
    text = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert "topical subdirectory" in text
    assert "git repository" not in text

    (tmp_path / ".git").write_text("gitdir: /elsewhere/.git/worktrees/x\n")
    text = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert "git repository" in text
    assert "Commit only when the user asks" in text
    assert "topical subdirectory" not in text

    # A workspace below the repository's root is in that repository too.
    (tmp_path / "pkg").mkdir()
    text = Workspace.local(str(tmp_path / "pkg"), mode="coding").instructions()
    assert "Commit only when the user asks" in text


async def test_workspace_instructions_venv_guidance_follows_shell(tmp_path) -> None:
    # The venv convention only matters where commands can run: present with a
    # shell, absent for readonly (which has none — nothing to install with).
    assert ".venv" in Workspace.local(str(tmp_path), mode="coding").instructions()
    assert ".venv" not in Workspace.local(str(tmp_path), mode="readonly").instructions()


def test_workspace_instructions_name_cmd_exe_where_it_runs_commands() -> None:
    # Told nothing, a model writes POSIX shell, multi-line `python -c` and all.
    coding = WorkspacePolicy.coding()

    def text(policy: WorkspacePolicy, system: str) -> str:
        return render_instructions(policy, RootFacts(name="ws", system=system))

    assert "cmd.exe" not in text(coding, "Linux")
    assert "cmd.exe" in text(coding, "Windows")
    assert "write it to a file" in text(coding, "Windows")
    # A script runs; it is not how other files are changed (the panel and
    # its undo see only what the file tools write).
    assert "not from a script" in text(coding, "Windows")
    # Nowhere to put the script: no advice to write one.
    readonly = replace(coding, write="deny")
    assert "write it to a file" not in text(readonly, "Windows")
    # Elsewhere the OS is named, so the model picks GNU or BSD flags.
    assert "/bin/sh on macOS" in text(coding, "Darwin")
    assert "/bin/sh on Linux" in text(coding, "Linux")
    assert "/bin/sh" not in text(coding, "")  # a remote host not opened yet
    assert local_module.root_facts(Path.cwd()).system == platform.system()


def test_workspace_instructions_say_the_shell_env_is_minimal(tmp_path) -> None:
    # Unsaid, a missing JAVA_HOME reads as a broken install, not as lovia's
    # scrubbed environment; with inherit_env it would be untrue.
    scrubbed = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert "minimal environment" in scrubbed
    assert "JAVA_HOME=" in scrubbed or platform.system() == "Windows"
    full = Workspace.local(str(tmp_path), mode="coding", inherit_env=True)
    assert "minimal environment" not in full.instructions()
    # No shell, nothing to say; on Windows no POSIX inline assignment.
    assert (
        "minimal environment"
        not in Workspace.local(str(tmp_path), mode="readonly").instructions()
    )
    windows = render_instructions(
        WorkspacePolicy.coding(),
        RootFacts(name="ws", system="Windows"),
        minimal_env=True,
    )
    assert "minimal environment" in windows and "JAVA_HOME=" not in windows


async def test_workspace_instructions_default_to_pip_guidance(tmp_path) -> None:
    # No lockfile/marker: the plain pip + 'python -m venv' story, and neither
    # the uv nor the poetry guidance block.
    text = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert "python -m venv" in text
    assert "uv-managed" not in text
    assert "poetry-managed" not in text


async def test_workspace_instructions_ignore_lookalike_markers(tmp_path) -> None:
    # A '[tool.uvicorn]' table and a commented mention of the marker must not be
    # read as uv — detection is line-anchored on the real table header.
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'x'\n\n"
        "# we don't use [tool.uv] here\n"
        "[tool.uvicorn]\nhost = '0.0.0.0'\n"
    )
    text = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert "uv-managed" not in text
    assert "python -m venv" in text


async def test_workspace_instructions_detect_uv_subtable(tmp_path) -> None:
    # Only a '[tool.uv.sources]' sub-table, no bare '[tool.uv]' — still uv.
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'x'\n\n[tool.uv.sources]\nfoo = { path = '.' }\n"
    )
    text = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert "uv pip install" in text


async def test_workspace_instructions_detect_uv(tmp_path) -> None:
    # A uv lockfile flips the guidance to uv's installers and warns off pip,
    # which uv venvs omit — the whole point of the flavor split.
    (tmp_path / "uv.lock").write_text("")
    text = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert "uv pip install" in text
    assert "uv-managed" in text
    # The pip/stdlib-venv story that would dead-end here must be gone.
    assert "python -m venv" not in text
    assert "poetry" not in text


async def test_workspace_instructions_detect_uv_via_pyproject_marker(tmp_path) -> None:
    # No lockfile yet, but a [tool.uv] table is enough to know the flavor.
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'x'\n\n[tool.uv]\ndev-dependencies = []\n"
    )
    text = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert "uv pip install" in text
    assert "python -m venv" not in text


async def test_workspace_instructions_detect_poetry(tmp_path) -> None:
    (tmp_path / "poetry.lock").write_text("")
    text = Workspace.local(str(tmp_path), mode="coding").instructions()
    assert "poetry-managed" in text
    assert "poetry add" in text
    assert "python -m venv" not in text
    assert "uv pip install" not in text


async def test_workspace_inherit_env_defaults_off(tmp_path) -> None:
    # Every mode defaults to the minimal allowlist; inheriting the host env is
    # opt-in (even for trusted) so host secrets never leak unless asked for.
    assert Workspace.local(str(tmp_path), mode="trusted").inherit_env is False
    assert Workspace.local(str(tmp_path), mode="coding").inherit_env is False
    # ...but it is overridable either way.
    forced = Workspace.local(str(tmp_path), mode="coding", inherit_env=True)
    assert forced.inherit_env is True
    trusted_on = Workspace.local(str(tmp_path), mode="trusted", inherit_env=True)
    assert trusted_on.inherit_env is True


async def test_workspace_factory_guards() -> None:
    # Workspace is a factory facade, not a backend you instantiate.
    with pytest.raises(UserError):
        Workspace()


# ---------------------------------------------------------------------------
# Bootstrap / lifecycle edges
# ---------------------------------------------------------------------------


async def test_nonexistent_root_is_rejected(tmp_path) -> None:
    with pytest.raises(UserError, match="does not exist"):
        LocalWorkspaceSession(root=str(tmp_path / "ghost"))


async def test_async_context_manager_closes_on_exit(tmp_path) -> None:
    async with LocalWorkspaceSession(root=str(tmp_path)) as s:
        await s.list_files()
    with pytest.raises(WorkspaceClosedError):
        await s.read_text("anything")


# ---------------------------------------------------------------------------
# File-op argument guards
# ---------------------------------------------------------------------------


async def test_edit_text_on_missing_file_raises(tmp_path) -> None:
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="Not a file"):
        await session.edit_text("ghost.txt", "a", "b")


async def test_list_files_on_a_file_raises(tmp_path) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="Not a directory"):
        await session.list_files("a.txt")


async def test_list_files_invalid_glob_pattern(tmp_path) -> None:
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="Invalid glob"):
        await session.list_files(".", pattern=".")


# ---------------------------------------------------------------------------
# Listing / grep filters (hidden + policy-denied)
# ---------------------------------------------------------------------------


async def test_glob_skips_hidden_unless_requested(tmp_path) -> None:
    # A plain dotfile: `.env` would be hidden by the baseline regardless.
    (tmp_path / ".editorconfig").write_text("root = true", encoding="utf-8")
    session = await _session(tmp_path)
    assert await session.list_files(".", pattern=".*", include_hidden=False) == []
    shown = await session.list_files(".", pattern=".*", include_hidden=True)
    assert any(e.path == ".editorconfig" for e in shown)


async def test_glob_skips_denied_paths(tmp_path) -> None:
    (tmp_path / "secret.txt").write_text("x", encoding="utf-8")
    (tmp_path / "ok.txt").write_text("y", encoding="utf-8")
    session = await _session(
        tmp_path, policy=WorkspacePolicy(denied_paths=("secret.txt",))
    )
    paths = {e.path for e in await session.list_files(".", pattern="*")}
    assert "ok.txt" in paths
    assert "secret.txt" not in paths


async def test_paths_are_placed_against_the_root_as_relative_to_would(
    tmp_path,
) -> None:
    """The prefix shortcut gives what ``Path.relative_to`` gives — a sibling
    that merely shares the root's name as a prefix is outside, the root
    itself is "." — under an ordinary root and under "/"."""
    root = (tmp_path / "ws").resolve()
    root.mkdir()
    for base in (root, Path("/")):
        session = LocalWorkspaceSession(root=str(base))
        for p in (
            base,
            base / "a.txt",
            base / "d" / "e.txt",
            base.parent / (base.name + "x") / "f.txt",
            base.parent / (base.name + "x"),
            Path("/elsewhere/g.txt"),
        ):
            try:
                want: str | None = p.relative_to(base).as_posix()
            except ValueError:
                want = None
            assert session._display_and_rel(p) == (want or p.as_posix(), want), p


async def test_glob_excludes_symlinks_escaping_root(tmp_path) -> None:
    # Security: a glob that traverses a symlink pointing outside the workspace
    # must not surface paths from outside the root.
    outside = tmp_path.parent / "escape_target"
    outside.mkdir(exist_ok=True)
    (outside / "secret.txt").write_text("leak", encoding="utf-8")
    (tmp_path / "escape").symlink_to(outside, target_is_directory=True)

    session = await _session(tmp_path)
    entries = await session.list_files(".", pattern="escape/*", include_hidden=True)
    assert entries == []


async def test_grep_skips_denied_files(tmp_path) -> None:
    (tmp_path / "secret.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / "ok.txt").write_text("needle\n", encoding="utf-8")
    session = await _session(
        tmp_path, policy=WorkspacePolicy(denied_paths=("secret.txt",))
    )
    hits = await session.grep("needle")
    assert {m.path for m in hits} == {"ok.txt"}


# ---------------------------------------------------------------------------
# Shell cwd + env
# ---------------------------------------------------------------------------


async def test_run_rejects_non_directory_cwd(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    with pytest.raises(WorkspaceError, match="Not a directory"):
        await session.run("echo hi", cwd="ghostdir")


async def test_run_applies_env_override(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    result = await session.run('echo "$MYVAR"', env={"MYVAR": "from-test"})
    assert "from-test" in result.stdout


# ---------------------------------------------------------------------------
# Line-ending fidelity
# ---------------------------------------------------------------------------


async def test_read_preserves_crlf(tmp_path) -> None:
    (tmp_path / "f.txt").write_bytes(b"one\r\ntwo\r\n")
    session = await _session(tmp_path)
    result = await session.read_text("f.txt")
    # No universal-newline translation: the model sees what is on disk.
    assert result.content == "one\r\ntwo\r\n"
    assert result.total_lines == 2  # splitlines still counts CRLF lines


async def test_edit_preserves_crlf_line_endings(tmp_path) -> None:
    p = tmp_path / "f.txt"
    p.write_bytes(b"one\r\ntwo\r\nthree\r\n")
    session = await _session(tmp_path)
    result = await session.edit_text("f.txt", "two", "2")
    assert result.ok
    # Only the edited span changed; the rest of the bytes are identical.
    assert p.read_bytes() == b"one\r\n2\r\nthree\r\n"


async def test_edit_upconverts_lf_span_for_crlf_file(tmp_path) -> None:
    # Models typically quote spans with plain \n; a CRLF file must still be
    # editable, and the replacement must stay CRLF so the file is consistent.
    p = tmp_path / "f.txt"
    p.write_bytes(b"alpha\r\nbeta\r\ngamma\r\n")
    session = await _session(tmp_path)
    result = await session.edit_text("f.txt", "alpha\nbeta", "ALPHA\nBETA")
    assert result.ok
    assert p.read_bytes() == b"ALPHA\r\nBETA\r\ngamma\r\n"


# ---------------------------------------------------------------------------
# Write durability
# ---------------------------------------------------------------------------


async def test_write_preserves_file_mode(tmp_path) -> None:
    p = tmp_path / "script.sh"
    p.write_text("#!/bin/sh\n", encoding="utf-8")
    p.chmod(0o755)
    session = await _session(tmp_path)
    await session.write_text("script.sh", "#!/bin/sh\necho hi\n")
    assert (p.stat().st_mode & 0o777) == 0o755
    await session.edit_text("script.sh", "echo hi", "echo bye")
    assert (p.stat().st_mode & 0o777) == 0o755


async def test_write_to_directory_path_raises(tmp_path) -> None:
    (tmp_path / "d").mkdir()
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="directory"):
        await session.write_text("d", "content")


# ---------------------------------------------------------------------------
# grep on a single file
# ---------------------------------------------------------------------------


async def test_grep_accepts_a_file_path(tmp_path) -> None:
    (tmp_path / "app.py").write_text("needle = 1\nother\n", encoding="utf-8")
    (tmp_path / "other.py").write_text("needle = 2\n", encoding="utf-8")
    session = await _session(tmp_path)
    matches = await session.grep("needle", path="app.py")
    assert [(m.path, m.line) for m in matches] == [("app.py", 1)]


async def test_grep_missing_path_raises(tmp_path) -> None:
    session = await _session(tmp_path)
    with pytest.raises(WorkspaceError, match="Not a file or directory"):
        await session.grep("x", path="ghost")


# ---------------------------------------------------------------------------
# Process lifecycle
# ---------------------------------------------------------------------------


async def test_cancelled_run_kills_the_process(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    marker = tmp_path / "marker"
    task = asyncio.create_task(session.run(f"sleep 1 && touch {marker}", timeout=30))
    await asyncio.sleep(0.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(1.2)
    # The child was killed with its process group; no orphan ran to completion.
    assert not marker.exists()


@pytest.fixture
async def escaping_command(tmp_path):
    """Build commands whose child leaves the process group, keeping its pipes.

    ``escaping_command(name)`` returns ``(command, pid_file)``; the pid file
    appears (atomically) only once the child has escaped.
    """
    (tmp_path / "escape.py").write_text(
        "import os, sys, time\n"
        "os.setsid()\n"
        "with open(sys.argv[1] + '.tmp', 'w') as f:\n"
        "    f.write(str(os.getpid()))\n"
        "os.replace(sys.argv[1] + '.tmp', sys.argv[1])\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    pid_files = []

    def build(name: str = "escaped"):
        pid_files.append(tmp_path / f"{name}.pid")
        # `&& echo` keeps the shell from exec'ing python in its place.
        command = f"{shlex.quote(sys.executable)} escape.py {name}.pid && echo done"
        return command, pid_files[-1]

    yield build
    # The kill cannot reach them, so the test must.
    for pid_file in pid_files:
        if pid_file.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid_file.read_text()), signal.SIGKILL)
    await asyncio.sleep(0.1)  # let the loop see their pipes close


async def _await_escape(pid_file, task: asyncio.Task, timeout: float = 10) -> None:
    """Wait until the child behind ``task`` has escaped, failing fast if the
    run ends first or the child never starts."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not pid_file.exists():
        if task.done():
            pytest.fail(f"run ended before its child escaped: {task.result()!r}")
        if loop.time() > deadline:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
            pytest.fail(f"child never escaped within {timeout}s")
        await asyncio.sleep(0.05)


_needs_setsid = pytest.mark.skipif(
    not hasattr(os, "setsid"), reason="Windows kills the whole tree via taskkill"
)


@_needs_setsid
async def test_run_timeout_is_not_held_by_escaped_descendant(
    tmp_path, escaping_command
) -> None:
    command, pid_file = escaping_command()
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    loop = asyncio.get_running_loop()
    start = loop.time()
    result = await asyncio.wait_for(session.run(command, timeout=2), 10)
    assert result.timed_out is True
    assert loop.time() - start < 2 + local_module._REAP_GRACE + 2
    # Otherwise the shell died before the child escaped: nothing was tested.
    assert pid_file.exists()


@_needs_setsid
async def test_cancelled_run_is_not_held_by_escaped_descendant(
    tmp_path, escaping_command
) -> None:
    command, pid_file = escaping_command()
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    task = asyncio.create_task(session.run(command, timeout=60))
    await _await_escape(pid_file, task)
    loop = asyncio.get_running_loop()
    start = loop.time()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert loop.time() - start < local_module._REAP_GRACE + 2


@_needs_setsid
async def test_close_is_not_held_by_escaped_stragglers(
    tmp_path, escaping_command
) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    tasks = []
    for name in ("a", "b"):
        command, pid_file = escaping_command(name)
        tasks.append(asyncio.create_task(session.run(command, timeout=60)))
        await _await_escape(pid_file, tasks[-1])
        # The child can be up before run() has noted the shell.
        await _until(lambda: len(session._procs) == len(tasks))
    loop = asyncio.get_running_loop()
    start = loop.time()
    await asyncio.wait_for(session.close(), 10)
    # One grace period for both, not one each.
    assert loop.time() - start < 2 * local_module._REAP_GRACE
    # Their run() calls stop reading too, though the stragglers hold the pipes.
    results = await asyncio.wait_for(asyncio.gather(*tasks), 10)
    assert loop.time() - start < 2 * local_module._REAP_GRACE
    assert not any(result.ok for result in results)


async def test_run_reports_exit_code_when_eof_beats_exit_status(
    tmp_path, monkeypatch
) -> None:
    # Slower child watchers (Linux on 3.10/3.11) can deliver the exit status
    # after the pipes reach EOF; run() must still wait for it.
    from asyncio import base_subprocess

    transport = base_subprocess.BaseSubprocessTransport
    real = transport._process_exited

    def late(self, returncode):
        self._loop.call_later(0.3, real, self, returncode)

    monkeypatch.setattr(transport, "_process_exited", late)
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    result = await session.run("echo hi")
    assert result.exit_code == 0 and result.stdout == "hi\n"


async def test_run_returns_when_shell_exits_and_kills_leftovers(tmp_path) -> None:
    # `&` leaves a child holding the output pipes after the shell exits; the
    # call must not wait for it, and the child must not outlive the call.
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    marker = tmp_path / "marker"
    loop = asyncio.get_running_loop()
    start = loop.time()
    result = await session.run(f"(sleep 3; touch {marker}) & echo hi", timeout=60)
    assert loop.time() - start < local_module._REAP_GRACE + 1
    assert result.exit_code == 0 and result.stdout == "hi\n"
    assert "background=true" in result.stderr
    await asyncio.sleep(1.5)
    assert not marker.exists()


async def test_close_kills_inflight_processes(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    marker = tmp_path / "marker"
    task = asyncio.create_task(session.run(f"sleep 1 && touch {marker}", timeout=30))
    await asyncio.sleep(0.3)
    await session.close()
    result = await task  # the killed command surfaces as a failed result
    assert result.ok is False
    await asyncio.sleep(1.2)
    assert not marker.exists()


async def test_exit_code_reports_signal_death(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    result = await session.run("kill -9 $$")
    assert result.exit_code == -9
    assert result.ok is False


async def test_run_started_during_close_self_reaps(tmp_path) -> None:
    # Race: close() runs while run() is awaiting create_subprocess_shell, so
    # the child registers into an already-snapshotted set. run() must observe
    # _closed after registering and reap its own child rather than orphan it.
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    marker = tmp_path / "marker"

    real_create = asyncio.create_subprocess_shell

    async def _closing_create(*args, **kwargs):
        proc = await real_create(*args, **kwargs)
        await session.close()  # close() snapshots _procs before the add
        return proc

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(asyncio, "create_subprocess_shell", _closing_create)
        with pytest.raises(WorkspaceClosedError):
            await session.run(f"sleep 1 && touch {marker}", timeout=30)
    await asyncio.sleep(1.2)
    assert not marker.exists()  # the child was killed, not orphaned


# ---------------------------------------------------------------------------
# Background processes (spawn / read_process_output / kill_process)
# ---------------------------------------------------------------------------


async def _drain(session, process_id: str, timeout: float = 10.0):
    """Poll until the process leaves "running"; return (final read, all text,
    whether any read reported dropped output)."""
    deadline = asyncio.get_running_loop().time() + timeout
    text, truncated = "", False
    while True:
        out = await session.read_process_output(process_id)
        text += out.output
        truncated = truncated or out.truncated
        if out.status != "running":
            return out, text, truncated
        assert asyncio.get_running_loop().time() < deadline, "no exit in time"
        await asyncio.sleep(0.05)


async def test_spawn_streams_output_incrementally(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    start = await session.spawn("echo one; echo two >&2; sleep 0.4; echo three")
    assert start.process_id.startswith("bg-") and start.pid > 0
    await asyncio.sleep(0.2)
    first = await session.read_process_output(start.process_id)
    assert first.status == "running"
    assert "one" in first.output and "two" in first.output  # stderr merged in
    final, rest, _ = await _drain(session, start.process_id)
    assert final.status == "exited" and final.exit_code == 0
    assert "three" in rest
    assert "one" not in rest  # incremental: delivered output is not repeated
    # Reading after the exit was reported stays a clean status, not an error.
    again = await session.read_process_output(start.process_id)
    assert again.status == "exited" and again.output == ""


async def test_spawn_buffer_keeps_newest_tail(tmp_path) -> None:
    session = await _session(
        tmp_path,
        policy=WorkspacePolicy.trusted(),
        limits=WorkspaceLimits(max_shell_output_chars=100),
    )
    start = await session.spawn("seq 1 500")
    final, text, truncated = await _drain(session, start.process_id)
    assert final.exit_code == 0
    assert truncated is True  # the burst overflowed the buffer between reads
    assert text.rstrip().endswith("500")  # the newest output survives


async def test_kill_process_kills_the_whole_group(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    marker = tmp_path / "marker"
    start = await session.spawn(f"(sleep 1 && touch {marker}) & echo started; wait")
    for _ in range(100):
        out = await session.read_process_output(start.process_id)
        if "started" in out.output:
            break
        await asyncio.sleep(0.05)
    result = await session.kill_process(start.process_id)
    assert result.status == "killed"
    assert result.exit_code == -9  # SIGKILL
    await asyncio.sleep(1.2)
    assert not marker.exists()  # the grandchild died with the group


async def test_kill_after_natural_exit_reports_exited(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    start = await session.spawn("echo done")
    await _drain(session, start.process_id)
    result = await session.kill_process(start.process_id)
    assert result.status == "exited" and result.exit_code == 0


async def test_stop_process_leaves_the_exit_and_the_tail_to_the_reader(
    tmp_path,
) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    start = await session.spawn("echo tail; touch ready; sleep 30")
    while not (tmp_path / "ready").exists():
        await asyncio.sleep(0.02)
    stopped = await session.stop_process(start.process_id)
    assert (stopped.status, stopped.exit_code) == ("killed", -9)
    assert stopped.exit_seen is False
    # Stopping again changes nothing.
    assert await session.stop_process(start.process_id) == stopped
    out = await session.read_process_output(start.process_id)
    assert (out.status, out.exit_code, out.output) == ("killed", -9, "tail\n")
    (status,) = session.background_processes()
    assert status.exit_seen is True
    with pytest.raises(WorkspaceError, match="Unknown process id"):
        await session.stop_process("bg-zzzzzz")
    await session.close()


async def test_stop_process_kills_what_an_exited_shell_left_behind(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    marker = tmp_path / "marker"
    start = await session.spawn(f"(sleep 1 && touch {marker}) & exit 0")
    while session.background_processes()[0].status == "running":
        await asyncio.sleep(0.02)
    stopped = await session.stop_process(start.process_id)
    assert (stopped.status, stopped.exit_code) == ("exited", 0)
    await asyncio.sleep(1.2)
    assert not marker.exists()
    await session.close()


async def test_close_kills_background_processes(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    marker = tmp_path / "marker"
    start = await session.spawn(f"sleep 1 && touch {marker}")
    await asyncio.sleep(0.2)
    await session.close()
    await asyncio.sleep(1.2)
    assert not marker.exists()
    with pytest.raises(WorkspaceClosedError):
        await session.read_process_output(start.process_id)


async def test_close_after_kill_process_is_idempotent(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    start = await session.spawn("sleep 30")
    killed = await session.kill_process(start.process_id)
    assert killed.status == "killed"
    await session.close()  # double-kill on close must be a no-op


async def test_unknown_process_id_errors_teach_the_retry(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    # Empty registry (the state after a checkpoint resume): the error says
    # processes are ephemeral and to re-run the command.
    with pytest.raises(WorkspaceError, match="no background processes"):
        await session.read_process_output("bg-zzzzzz")
    with pytest.raises(WorkspaceError, match="restart"):
        await session.kill_process("bg-zzzzzz")
    # With live processes, the error lists them (no separate list tool).
    start = await session.spawn("sleep 5")
    with pytest.raises(WorkspaceError, match=start.process_id):
        await session.read_process_output("bg-zzzzzz")
    await session.close()


async def test_spawn_refuses_denied_commands(tmp_path) -> None:
    session = await _session(
        tmp_path,
        policy=WorkspacePolicy.trusted(command_rules=(CommandRule("npm", "deny"),)),
    )
    with pytest.raises(PermissionDeniedError):
        await session.spawn("npm run dev")


async def test_spawn_refuses_custom_executor(tmp_path) -> None:
    class _Executor:
        async def run(self, command, *, cwd, env, timeout, policy, root):
            raise AssertionError("never reached")

    session = await _session(
        tmp_path, policy=WorkspacePolicy.trusted(), executor=_Executor()
    )
    with pytest.raises(WorkspaceError, match="executor"):
        await session.spawn("echo hi")


async def test_spawn_gets_no_stdin(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    # cat with a live stdin would sit forever; /dev/null stdin means EOF now.
    start = await session.spawn("cat")
    final, _, _ = await _drain(session, start.process_id)
    assert final.status == "exited" and final.exit_code == 0


async def test_spawn_applies_env_and_cwd(tmp_path) -> None:
    (tmp_path / "sub").mkdir()
    session = await _session(
        tmp_path, policy=WorkspacePolicy.trusted(), env={"MY_VAR": "bg-env"}
    )
    start = await session.spawn('echo "$MY_VAR in $(pwd)"', cwd="sub")
    _, text, _ = await _drain(session, start.process_id)
    assert "bg-env in" in text and text.strip().endswith("/sub")


async def test_spawn_during_close_self_reaps(tmp_path) -> None:
    # Same race as run(): close() snapshots the registry while spawn() awaits
    # the subprocess; spawn must observe _closed and reap its own child.
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    marker = tmp_path / "marker"

    real_create = asyncio.create_subprocess_shell

    async def _closing_create(*args, **kwargs):
        proc = await real_create(*args, **kwargs)
        await session.close()
        return proc

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(asyncio, "create_subprocess_shell", _closing_create)
        with pytest.raises(WorkspaceClosedError):
            await session.spawn(f"sleep 1 && touch {marker}")
    await asyncio.sleep(1.2)
    assert not marker.exists()


async def test_background_processes_lists_status_passively(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    assert session.background_processes() == []
    start = await session.spawn("echo done")
    for _ in range(100):
        (status,) = session.background_processes()
        if status.status != "running":
            break
        await asyncio.sleep(0.05)
    # Passive listing observes the exit without consuming it: exit_seen stays
    # False until a read/kill delivers the outcome to its caller.
    assert status.process_id == start.process_id
    assert status.status == "exited" and status.exit_code == 0
    assert status.exit_seen is False
    await session.read_process_output(start.process_id)
    (status,) = session.background_processes()
    assert status.exit_seen is True
    await session.close()
    assert session.background_processes() == []


def _ring(cap: int, *chunks: str):
    ring = local_module._OutputRing(cap)
    for chunk in chunks:
        ring.append(chunk)
    return ring


def _held(ring) -> int:
    return sum(len(part) for part in ring._parts)


def _pages(ring, limit: int, after: int = 0) -> list[str]:
    out = []
    while after < ring.end:
        text, after = ring.read(after, limit)
        out.append(text)
    return out


def test_output_ring_takes_the_newest_unread() -> None:
    ring = _ring(10, "abcde")
    assert ring.take(10) == ("abcde", False)
    ring.append("0123456789ABCDE")  # 15 chars -> only the newest 10 held
    assert ring.take(10) == ("56789ABCDE", True)
    assert ring.take(10) == ("", False)
    for chunk in ("aaaa", "bbbb", "cccc"):
        ring.append(chunk)
    assert ring.take(10) == ("aabbbbcccc", True)
    # One take returns less than the ring holds: the rest counts as read.
    ring.append("0123456789")
    assert ring.take(4) == ("6789", True)
    assert ring.take(4) == ("", False)


def test_output_ring_reads_by_absolute_offset() -> None:
    ring = _ring(10, "abcde")
    assert ring.read(0, 3) == ("abc", 3)
    assert ring.read(3, 100) == ("de", 5)
    assert ring.read(5, 100) == ("", 5)
    assert ring.read(99, 100) == ("", 5)  # past the end
    ring.append("0123456789ABCDE")
    assert (ring.base, ring.end) == (10, 20)
    assert ring.read(0, 4) == ("5678", 14)  # what is gone is skipped
    assert ring.read(14, 4) == ("9ABC", 18)
    # Reading moves no cursor: the model still gets all it can.
    assert ring.take(100) == ("56789ABCDE", True)


def test_output_ring_counts_characters_not_bytes() -> None:
    text = "日志🎉é" * 50  # 200 characters of 1 to 4 bytes each
    ring = _ring(1000, *text)  # one character per chunk
    assert ring.end == len(text)
    assert "".join(_pages(ring, 7)) == text
    small = _ring(33, *(text[i : i + 5] for i in range(0, len(text), 5)))
    assert small.base == len(text) - 33
    assert "".join(_pages(small, 7)) == text[-33:]
    assert small.take(10) == (text[-10:], True)


def test_output_ring_bounds_its_strings_and_its_memory() -> None:
    ring = _ring(50_000, *(f"line {i}\n" for i in range(20_000)))
    assert len(ring._parts) < 30  # merged, not one per line
    assert _held(ring) <= 50_000 + local_module._RING_MERGE_CHARS
    assert "".join(_pages(ring, 1000))[-11:] == "line 19999\n"
    assert len("".join(_pages(ring, 1000))) == 50_000
    ring.append("x" * 200_000)  # one chunk larger than the whole ring
    assert ring.read(0, 10**6) == ("x" * 50_000, ring.end)


def test_output_ring_shrinks_to_what_is_unread() -> None:
    ring = _ring(1000, "a" * 500)
    ring.take(1000)
    ring.append("0123456789")
    ring.keep_unread(6)
    assert _held(ring) == 6 and ring.base == 504
    # What is left out still shows as dropped, and once read nothing is held.
    assert ring.take(1000) == ("456789", True)
    assert _held(ring) == 0 and (ring.base, ring.end) == (510, 510)
    assert ring.read(0, 10) == ("", 510)


def test_output_ring_last_line() -> None:
    assert _ring(100).last_line() == ""
    assert _ring(100, "one\ntwo\n\n  \n").last_line() == "two"
    assert _ring(100, " 10%\r 20%\r 30%").last_line() == "30%"
    long = _ring(100_000, "x" * 50_000).last_line()
    assert long == "x" * local_module._LAST_LINE_CHARS


async def _until(check, timeout: float = 10.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not (value := check()):
        assert asyncio.get_running_loop().time() < deadline, "not in time"
        await asyncio.sleep(0.02)
    return value


async def test_peeking_consumes_nothing(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    start = await session.spawn("printf '日志🎉\\nend\\n'", cwd=".")
    await _until(lambda: session.background_processes()[0].output_closed)
    await _until(lambda: session.background_processes()[0].ended_at)

    first = await session.peek_process_output(start.process_id, limit=3)
    assert (first.text, first.base, first.next, first.eof) == ("日志🎉", 0, 3, False)
    rest = await session.peek_process_output(
        start.process_id, after=first.next, limit=100
    )
    assert (rest.text, rest.next, rest.eof) == ("\nend\n", 8, True)

    (status,) = session.background_processes()
    assert status.exit_seen is False
    assert status.cwd == tmp_path.resolve().as_posix()
    assert (status.output_chars, status.last_line) == (8, "end")
    assert status.started_at <= status.ended_at <= time.time()
    # The model's own read still gets everything.
    out = await session.read_process_output(start.process_id)
    assert out.output == "日志🎉\nend\n" and not out.truncated
    with pytest.raises(WorkspaceError, match="Unknown process id"):
        await session.peek_process_output("bg-zzzzzz", limit=1)
    await session.close()


async def test_peek_ends_with_the_output_not_the_process(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    start = await session.spawn(
        "(while [ ! -e go ]; do sleep 0.05; done; echo late) & echo early"
    )
    status = await _until(
        lambda: next(
            (p for p in session.background_processes() if p.status == "exited"), None
        )
    )
    assert status.output_closed is False
    ended_at = status.ended_at
    assert ended_at is not None
    await _until(lambda: session.background_processes()[0].output_chars >= 6)
    chunk = await session.peek_process_output(start.process_id, limit=100)
    assert (chunk.text, chunk.eof) == ("early\n", False)

    (tmp_path / "go").touch()
    await _until(lambda: session.background_processes()[0].output_closed)
    chunk = await session.peek_process_output(
        start.process_id, after=chunk.next, limit=100
    )
    assert (chunk.text, chunk.eof) == ("late\n", True)
    (status,) = session.background_processes()
    assert status.ended_at == ended_at  # the exit's time, not the output's
    await session.close()


async def test_peek_ends_when_a_running_process_closes_its_output(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    start = await session.spawn("echo done; exec >/dev/null 2>&1; sleep 30")
    await _until(lambda: session.background_processes()[0].output_closed)
    chunk = await session.peek_process_output(start.process_id, limit=100)
    assert (chunk.text, chunk.eof) == ("done\n", True)
    (bp,) = session._bg.values()
    # Still running, so still worth looking at: the buffer stays whole.
    assert bp.status == "running" and bp.shrink is None
    await session.close()


async def test_a_burst_before_the_exit_is_all_there_to_page_through(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    start = await session.spawn("echo first; seq 1 60000")
    await _until(lambda: session.background_processes()[0].output_closed)
    text, after = "", 0
    while True:
        chunk = await session.peek_process_output(
            start.process_id, after=after, limit=100_000
        )
        text, after = text + chunk.text, chunk.next
        if chunk.eof:
            break
    assert text == "first\n" + "".join(f"{i}\n" for i in range(1, 60_001))
    # The model reads at most one read's worth of it.
    out = await session.read_process_output(start.process_id)
    assert out.truncated and out.output == text[-30_000:]
    await session.close()


async def test_finished_processes_shrink_to_what_the_model_has_not_read(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(local_module, "_SHRINK_DELAY", 0.2)
    session = await _session(
        tmp_path,
        policy=WorkspacePolicy.trusted(),
        limits=WorkspaceLimits(max_shell_output_chars=50),
    )
    starts = [await session.spawn(f"seq 1 400; echo end{i}") for i in range(100)]
    await _until(
        lambda: all(p.output_closed for p in session.background_processes()), 60
    )
    read = await session.read_process_output(starts[0].process_id)
    assert read.output.endswith("end0\n")
    held = [bp.buffer for bp in session._bg.values()]
    await _until(lambda: sum(_held(ring) for ring in held) <= 99 * 50)
    assert _held(held[0]) == 0  # read: nothing but its status is left
    out = await session.read_process_output(starts[1].process_id)
    assert out.truncated and out.output.endswith("end1\n") and len(out.output) == 50
    await session.close()


async def test_an_open_output_does_not_shrink(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(local_module, "_SHRINK_DELAY", 0.05)
    session = await _session(
        tmp_path,
        policy=WorkspacePolicy.trusted(),
        limits=WorkspaceLimits(max_shell_output_chars=5),
    )
    start = await session.spawn("(sleep 30) & echo early-output")
    await _until(lambda: session.background_processes()[0].ended_at)
    await asyncio.sleep(0.3)
    chunk = await session.peek_process_output(start.process_id, limit=100)
    assert chunk.text == "early-output\n"
    await session.close()


async def test_closing_cancels_a_pending_shrink(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    await session.spawn("echo done")
    (bp,) = session._bg.values()
    await _until(lambda: bp.shrink)
    await session.close()
    assert bp.shrink.cancelled()


# ---------------------------------------------------------------------------
# Shell path guard (decide_command at the session)
# ---------------------------------------------------------------------------


async def test_shell_cannot_read_denied_paths(tmp_path) -> None:
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    session = await _session(
        tmp_path, policy=WorkspacePolicy.trusted(denied_paths=(".env*",))
    )
    assert session.decide_command("cat .env").action == "deny"
    with pytest.raises(PermissionDeniedError):
        await session.run("cat .env")
    # Unrelated commands still run freely under trusted.
    assert (await session.run("echo ok")).ok


async def test_shell_redirect_to_outside_is_gated(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.coding())
    # write_outside="deny" -> a redirect target outside the root is denied.
    assert session.decide_command("echo x > ../evil.txt").action == "deny"
    with pytest.raises(PermissionDeniedError):
        await session.run("echo x > ../evil.txt")
    assert not (tmp_path.parent / "evil.txt").exists()


async def test_shell_outside_read_claims_escalate_to_ask(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    # trusted reads anywhere -> stays allow.
    assert session.decide_command("cat /etc/hosts").action == "allow"
    from lovia.workspace import READ_ONLY

    coding = await _session(tmp_path, policy=_asks_outside(command_rules=READ_ONLY))
    # A policy asking for outside reads; the shell tool routes this to approval.
    # ``ls`` itself is on the (opted-in) allow list, so the outside read is
    # the one condition: its reason and directory scope ride along.
    verdict = coding.decide_command("ls /etc/hosts")
    etc = os.path.realpath("/etc")  # macOS: /private/etc
    assert verdict.action == "ask" and verdict.scopes == (f"read:{etc}",)
    assert "Outside the workspace root" in verdict.reason


async def test_listing_hides_symlink_to_denied_path(tmp_path) -> None:
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    (tmp_path / "alias.txt").symlink_to(tmp_path / ".env")
    session = await _session(tmp_path, policy=WorkspacePolicy(denied_paths=(".env*",)))
    listed = await session.list_files(".", include_hidden=True)
    assert "alias.txt" not in [e.path for e in listed]


async def test_grep_single_file_through_approved_symlink(tmp_path) -> None:
    # A single-file grep target was already gated as the operation's subject
    # (ask resolved at the tool layer), so the mid-walk symlink re-check must
    # not silently drop it.
    outside = tmp_path.parent / "shared_notes.txt"
    outside.write_text("needle here\n", encoding="utf-8")
    (tmp_path / "notes.txt").symlink_to(outside)
    session = await _session(tmp_path, policy=WorkspacePolicy.coding())
    matches = await session.grep("needle", path="notes.txt")
    assert len(matches) == 1


async def test_readonly_write_error_mentions_write_policy(tmp_path) -> None:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    session = await _session(tmp_path, policy=WorkspacePolicy.readonly())
    with pytest.raises(PermissionDeniedError, match="denies writing"):
        await session.write_text("a.txt", "y")


async def test_shell_cwd_is_part_of_the_decision(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    # cwd resolving outside the root counts as an outside read claim.
    assert session.decide_command("ls", cwd="..").action in ("allow", "ask")
    coding = await _session(tmp_path, policy=WorkspacePolicy.coding())
    assert coding.decide_command("ls", cwd="..").action == "ask"


async def test_dev_null_plumbing_never_escalates(tmp_path) -> None:
    # `2>/dev/null` is ubiquitous; write_outside="deny" must not make an
    # allowed command fail because of it.
    session = await _session(
        tmp_path,
        policy=WorkspacePolicy.coding(command_rules=(CommandRule("pytest", "allow"),)),
    )
    assert session.decide_command("pytest -q 2>/dev/null").action == "allow"
    assert session.decide_command("pytest -q > /dev/null 2>&1").action == "allow"


async def test_writable_grant_allows_outside_writes(tmp_path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    out_dir = tmp_path / "exports"
    out_dir.mkdir()
    session = LocalWorkspaceSession(
        root=str(root),
        policy=WorkspacePolicy(
            path_rules=(PathRule(out_dir.as_posix(), "allow"),),
        ),
    )
    result = await session.write_text(str(out_dir / "report.md"), "# out\n")
    assert result.action == "created"
    assert (out_dir / "report.md").read_text() == "# out\n"
    # The granted scope is readable too; unrelated outside paths stay denied.
    assert (await session.read_text(str(out_dir / "report.md"))).content == "# out\n"
    with pytest.raises(PermissionDeniedError):
        await session.write_text(str(tmp_path / "elsewhere.md"), "x")


async def test_glob_inside_explicit_dotdir_lists_entries(tmp_path) -> None:
    # Hidden filtering is relative to the listed directory: explicitly
    # listing ".config" must show its (non-hidden) contents.
    cfg = tmp_path / ".config"
    cfg.mkdir()
    (cfg / "settings.toml").write_text("x = 1\n", encoding="utf-8")
    (cfg / ".hidden.toml").write_text("h = 1\n", encoding="utf-8")
    session = await _session(tmp_path)
    entries = await session.list_files(".config", pattern="*")
    assert [e.path for e in entries] == [".config/settings.toml"]


async def test_edit_accepts_crlf_span_verbatim(tmp_path) -> None:
    # A model that echoes read_file content exactly supplies \r\n itself.
    p = tmp_path / "f.txt"
    p.write_bytes(b"a\r\nb\r\n")
    session = await _session(tmp_path)
    result = await session.edit_text("f.txt", "a\r\nb", "A\r\nB")
    assert result.ok
    assert p.read_bytes() == b"A\r\nB\r\n"


class _UppercaseExecutor:
    """Fake ShellExecutor: proves the seam is consulted and clipped."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def run(self, command, *, cwd, env, timeout, policy, root):
        from lovia.workspace.types import CommandResult

        self.calls.append(command)
        return CommandResult(exit_code=0, stdout="X" * 100, stderr="")


async def test_custom_executor_is_used_and_output_clipped(tmp_path) -> None:
    executor = _UppercaseExecutor()
    session = LocalWorkspaceSession(
        root=str(tmp_path),
        policy=WorkspacePolicy.trusted(),
        executor=executor,
        limits=WorkspaceLimits(max_shell_output_chars=40),
    )
    result = await session.run("echo hi")
    assert executor.calls == ["echo hi"]
    assert result.truncated is True
    assert len(result.stdout) < 100 + 60  # clipped with a notice, not raw
    # Policy still gates before the executor: a denied command never reaches it.
    denied = LocalWorkspaceSession(
        root=str(tmp_path),
        policy=WorkspacePolicy.trusted(command_rules=(CommandRule("rm", "deny"),)),
        executor=executor,
    )
    with pytest.raises(PermissionDeniedError):
        await denied.run("rm -rf .")
    assert executor.calls == ["echo hi"]


# ---------------------------------------------------------------------------
# run(on_timeout="background"): a command that outlives its timeout goes on
# as a background process
# ---------------------------------------------------------------------------

_posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


@_posix
async def test_a_command_past_its_timeout_goes_on_in_the_background(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    before = time.time()
    result = await session.run(
        "echo early && sleep 30", timeout=1, on_timeout="background"
    )
    assert result.timed_out and result.exit_code is None and result.timeout == 1
    assert result.stdout.strip() == "early" and result.stderr == ""
    (status,) = session.background_processes()
    assert status.process_id == result.process_id and status.status == "running"
    # The launch, not the move: what a panel counts the run time from.
    assert before <= status.started_at <= before + 0.9
    assert not session._procs
    # What the result carried counts as read.
    assert (await session.read_process_output(status.process_id)).output == ""
    killed = await session.kill_process(status.process_id)
    assert killed.status == "killed"
    await session.close()


@_posix
async def test_a_timeout_kills_unless_asked_otherwise(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    result = await session.run("echo early && sleep 30", timeout=0.5)
    assert result.timed_out and result.process_id is None and result.pid is None
    assert (result.stdout, result.stderr) == ("", "[timeout after 0.5s]")
    assert session.background_processes() == []
    # No timeout, nothing to move: the command is waited for.
    session.shell_timeout = None
    done = await session.run("sleep 0.3 && echo done", on_timeout="background")
    assert (done.exit_code, done.stdout.strip(), done.process_id) == (0, "done", None)


@_posix
async def test_a_moved_command_is_the_same_process_with_all_its_output(
    tmp_path,
) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    result = await session.run(
        "echo $$; echo warn >&2; sleep 0.8; echo late; echo done >&2; exit 4",
        timeout=0.3,
        on_timeout="background",
    )
    pid = int(result.stdout.splitlines()[0])
    assert result.pid == pid and "warn" in result.stdout
    final, later, _ = await _drain(session, result.process_id)
    assert (final.status, final.exit_code) == ("exited", 4)
    assert sorted(later.split()) == ["done", "late"]
    whole = await session.peek_process_output(result.process_id, limit=1000)
    assert whole.text == result.stdout + later and whole.eof


@_posix
async def test_a_character_split_by_the_move_arrives_whole(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    # 中 is e4 b8 ad: two bytes before the move, one after.
    result = await session.run(
        r"printf 'a\344\270'; sleep 0.8; printf '\255b\n'",
        timeout=0.3,
        on_timeout="background",
    )
    assert result.stdout == "a"
    _, later, _ = await _drain(session, result.process_id)
    assert later == "中b\n"


@_posix
async def test_a_shell_that_exited_by_the_deadline_is_not_moved(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    marker = tmp_path / "marker"
    # The shell is gone at once; what it left holds the output past the
    # timeout, which falls inside the wait for it. That wait is finished and
    # the leftover killed, as with no timeout near.
    result = await session.run(
        f"echo hi; (sleep 3 && touch {marker}) &",
        timeout=1,
        on_timeout="background",
    )
    assert (result.exit_code, result.stdout, result.timed_out) == (0, "hi\n", False)
    assert result.process_id is None and "background=true" in result.stderr
    assert session.background_processes() == [] and not session._procs
    await asyncio.sleep(2.5)
    assert not marker.exists()


@_posix
async def test_a_timeout_that_kills_covers_what_the_shell_left(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    marker = tmp_path / "marker"
    # The shell is gone at once; its leftover would finish inside the grace
    # that follows, but past the timeout: it is a timeout, and nothing lands.
    result = await session.run(f"echo hi; (sleep 0.6 && touch {marker}) &", timeout=0.3)
    assert result.timed_out and result.exit_code is None
    await asyncio.sleep(0.8)
    assert not marker.exists()


@_posix
async def test_a_cancel_after_the_wait_still_kills_what_held_the_output(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(local_module, "_REAP_GRACE", 0.3)
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    stop = local_module._Capture.stop

    async def cancelled_on_the_way_out(self) -> None:
        task.cancel()
        await asyncio.sleep(0)  # where the cancel lands
        await stop(self)

    monkeypatch.setattr(local_module._Capture, "stop", cancelled_on_the_way_out)
    task = asyncio.create_task(session.run("sh -c 'echo $$ > child; exec sleep 30' &"))
    with pytest.raises(asyncio.CancelledError):
        await task
    await _until(lambda: not _alive(int((tmp_path / "child").read_text())))


@_posix
async def test_output_closed_by_a_running_shell_does_not_end_the_wait(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    result = await session.run(
        "echo $$; exec >/dev/null 2>&1; sleep 30", timeout=0.5, on_timeout="background"
    )
    assert result.process_id and result.stdout.strip() == str(result.pid)
    await session.close()
    await _until(lambda: not _alive(result.pid))


@_posix
async def test_a_close_before_the_move_leaves_nothing_behind(
    tmp_path, monkeypatch
) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    closing: list[asyncio.Task[None]] = []
    wait = local_module._Capture.wait

    async def closed_at_the_deadline(self, timeout):
        held = await wait(self, timeout)
        # close() as far as its first await: closed, registries emptied.
        closing.append(asyncio.create_task(session.close()))
        await asyncio.sleep(0)
        return held

    monkeypatch.setattr(local_module._Capture, "wait", closed_at_the_deadline)
    task = asyncio.create_task(
        session.run(
            "echo $$ > pid; exec sleep 30", timeout=0.3, on_timeout="background"
        )
    )
    with pytest.raises(WorkspaceClosedError):
        await task
    await closing[0]
    assert not session._bg and not session._procs
    await _until(lambda: not _alive(int((tmp_path / "pid").read_text())))


@_posix
async def test_a_close_after_the_move_kills_the_command(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    result = await session.run("sleep 30", timeout=0.3, on_timeout="background")
    bp = session._bg[result.process_id]
    await session.close()
    await _until(lambda: not _alive(result.pid))
    assert bp.reader.done() and all(pump.done() for pump in bp.pumps)


@_posix
@pytest.mark.parametrize("when", ["before", "at"])
async def test_a_cancel_up_to_the_move_kills_the_command(
    tmp_path, monkeypatch, when
) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    wait = local_module._Capture.wait

    async def cancelled_at_the_deadline(self, timeout):
        held = await wait(self, timeout)
        task.cancel()
        await asyncio.sleep(0)  # where the cancel lands: the last await
        return held

    if when == "at":
        monkeypatch.setattr(local_module._Capture, "wait", cancelled_at_the_deadline)
    task = asyncio.create_task(
        session.run(
            "echo $$ > pid; exec sleep 30", timeout=0.4, on_timeout="background"
        )
    )
    if when == "before":
        await _until(lambda: (tmp_path / "pid").exists() and session._procs)
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not session._bg and not session._procs
    await _until(lambda: not _alive(int((tmp_path / "pid").read_text())))


@_posix
async def test_a_cancel_after_the_move_leaves_a_process_the_session_owns(
    tmp_path,
) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())

    async def caller() -> None:
        await session.run("sleep 30", timeout=0.3, on_timeout="background")
        await asyncio.sleep(30)

    task = asyncio.create_task(caller())
    (status,) = await _until(session.background_processes)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Listed (the per-turn reminder names it), and gone with the session.
    assert session.background_processes()[0].status == "running"
    pid = session._bg[status.process_id].proc.pid
    await session.close()
    await _until(lambda: not _alive(pid))


async def test_an_executor_keeps_its_own_timeout(tmp_path) -> None:
    executor = _UppercaseExecutor()
    session = LocalWorkspaceSession(
        root=str(tmp_path), policy=WorkspacePolicy.trusted(), executor=executor
    )
    result = await session.run("echo hi", timeout=1, on_timeout="background")
    assert executor.calls == ["echo hi"] and result.process_id is None


# ---------------------------------------------------------------------------
# run(on_output=...): what a command writes, shown while it runs
# ---------------------------------------------------------------------------


@_posix
async def test_output_is_handed_over_while_the_command_runs(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    seen: list[str] = []
    task = asyncio.create_task(
        session.run(
            "echo one; sleep 0.3; echo two >&2; sleep 0.3; echo three",
            on_output=seen.append,
        )
    )
    await _until(lambda: "one" in "".join(seen))
    assert not task.done()
    result = await task
    assert (result.stdout, result.stderr) == ("one\nthree\n", "two\n")
    # Both streams, each in its own order, and nothing empty.
    assert "".join(seen) == "one\ntwo\nthree\n" and all(seen)
    await session.close()


@_posix
@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
async def test_a_failing_output_hook_leaves_the_result_whole(tmp_path, error) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())

    def broken(text: str) -> None:
        raise error("display failed")

    result = await session.run("echo a; echo b >&2", on_output=broken)
    assert (result.exit_code, result.stdout, result.stderr) == (0, "a\n", "b\n")
    await session.close()


@_posix
async def test_a_moved_command_lets_go_of_the_output_hook(tmp_path) -> None:
    session = await _session(tmp_path, policy=WorkspacePolicy.trusted())
    seen: list[str] = []

    class Hook:
        def __call__(self, text: str) -> None:
            seen.append(text)

    hook = Hook()
    alive = weakref.ref(hook)
    result = await session.run(
        "echo early; sleep 0.4; echo late; sleep 30",
        timeout=0.2,
        on_timeout="background",
        on_output=hook,
    )
    assert result.process_id and "".join(seen) == "early\n"
    del hook
    gc.collect()
    # The readers go on with the process; the call's hook does not.
    assert alive() is None
    await asyncio.sleep(0.5)
    assert "".join(seen) == "early\n"
    peek = await session.peek_process_output(result.process_id, limit=100)
    assert peek.text == "early\nlate\n"
    await session.close()


async def test_an_executor_does_not_stream(tmp_path) -> None:
    executor = _UppercaseExecutor()
    session = LocalWorkspaceSession(
        root=str(tmp_path), policy=WorkspacePolicy.trusted(), executor=executor
    )
    seen: list[str] = []
    result = await session.run("echo hi", on_output=seen.append)
    assert result.exit_code == 0 and seen == []
