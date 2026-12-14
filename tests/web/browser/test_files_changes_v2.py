"""The Files panel's change, second version (docs/design/web-files-changes.md):
one baseline — the file before this chat first changed it — for the list's
counts, the tab's total, the viewer's counts, its diff and Undo, in a plain
folder and a git one alike; HEAD only where no version was kept, said so.

A real ``lovia web`` with Chromium; no model is ever called. Skipped without
``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator

# 32 hex, as the page mints them: any other id keeps no versions.
PLAIN, REPO, BUDGET = "1" * 32, "2" * 32, "3" * 32
TASK = "4" * 32  # a task of REPO's
NOHEAD = "5" * 32
QUIET = "6" * 32  # another chat in PLAIN's folder, which changed nothing
TWICE = "7" * 32  # two messages, each changing t.md, in a folder of its own
# t.md before each of TWICE's messages, then now: +1, then +1 −1.
TWICE_TEXTS = ("a\nb\n", "a\nb\nc\n", "a\nB\nc\n")

# path: (what the chat first saw — None: not there —, what it holds now — None: gone)
PLAIN_FILES = {
    "notes.md": ("a\nb\nc\n", "a\nB\nc\nd\n"),  # +2 −1
    "made.txt": (None, "1\n2\n3\n"),  # new: +3
    "gone.md": ("x\ny\n", None),  # deleted: −2
    # Past the 20,000 lines the server compares: no counts, nothing to diff.
    "long.txt": ("x\n" * 20_001, "x\n" * 20_001 + "y\n"),
}
# HEAD has app.py "x = 1\n"; the user's own uncommitted line came before the chat.
REPO_FILES = {
    "app.py": ("x = 1\nuser = 1\n", "x = 2\nuser = 1\n"),  # +1 −1 (HEAD: +2 −1)
    "fresh.txt": (None, "fresh\n"),
}
# Written by REPO's task alone: no call of REPO's own names it.
TASK_FILES = {"task.md": ("t\n", "t\nu\n")}  # +1
# Deleted by PLAIN's shell command (`rm shelled.md`), which kept it first.
# Changed by PLAIN's shell commands, which kept them first: the later
# command's file is listed first, whatever the files' times.
SHELL_FILES = {
    "shelled.md": ("s\n", None),  # deleted: −1
    "shell2.md": ("p\n", "p\nq\n"),  # +1, changed later
}
SHELL_AT = {"shelled.md": 1_700_000_000.0, "shell2.md": 1_700_000_100.0}
# Each about 0.9 MB (within the viewer's 1 MB and 20,000 lines), as is its
# version: two fit a list's 4 MB budget.
BIG = [f"big{i:02}.txt" for i in range(1, 13)]
BIG_TEXT = ("0123456789abcdef" * 6 + "\n") * 9_000


def seed(home: str, plain: str, repo: str, big: str) -> None:
    """The chats, each having written its files (so they list as its own),
    with the versions kept before it first did. Runs under the server's
    interpreter."""
    import asyncio

    from lovia.transcript import (
        AssistantTextEntry,
        InputEntry,
        ToolCallEntry,
        ToolResultEntry,
    )
    from lovia.web.originals import Originals, Version, originals_root
    from lovia.web.store import ChatStore

    async def write() -> None:
        store = ChatStore.sqlite(str(Path(home) / "lovia.db"))
        root = originals_root(store)
        assert root is not None
        kept = Originals(root)
        chats = {
            PLAIN: (plain, {**PLAIN_FILES, "plain.txt": ("", "")}),
            REPO: (repo, {**REPO_FILES, "head.txt": ("", "")}),
            BUDGET: (big, {name: (BIG_TEXT, "") for name in BIG}),
            # A git repository with no commit yet, beside `big`.
            NOHEAD: (str(Path(big).with_name("nohead")), {"n.txt": ("n\n", "")}),
            QUIET: (plain, {}),
        }
        for sid, (where, files) in chats.items():
            entries: list[Any] = [InputEntry(role="user", content="Edit them")]
            for i, path in enumerate(files):
                args = json.dumps({"path": path, "content": "x"})
                entries.append(
                    ToolCallEntry(call_id=f"c{i}", name="write_file", arguments=args)
                )
                done = f"updated {path} (1 bytes)"  # what write_file says
                entries.append(ToolResultEntry(call_id=f"c{i}", output=done))
            entries.append(AssistantTextEntry(content="Done."))
            await store.session.append(sid, entries, run_id=f"run-{sid}")
            await store.upsert(sid, agent="lovia", title=sid, workspace_root=where)
            ws = Path(where).resolve().as_posix()
            for path, (before, _) in files.items():
                if path in ("plain.txt", "head.txt"):
                    continue  # no version kept: the fallback
                version = Version(
                    turn=f"run-{sid}:0", label="Edit them", existed=before is not None
                )
                data = before.encode() if before is not None else None
                assert await kept.add(sid, ws, path, version, data) is not None
        for path, (before, _) in SHELL_FILES.items():
            version = Version(
                turn=f"run-{PLAIN}:0",
                label="Edit them",
                source="shell",
                at=SHELL_AT[path],
            )
            where = Path(plain).resolve().as_posix()
            assert await kept.add(PLAIN, where, path, version, before.encode())
        twice = Path(big).with_name("twice").resolve().as_posix()
        for i, (words, before) in enumerate(
            zip(("Add a line", "Shout b"), TWICE_TEXTS)
        ):
            args = json.dumps({"path": "t.md", "content": "x"})
            turn = [
                InputEntry(role="user", content=words),
                ToolCallEntry(call_id=f"t{i}", name="write_file", arguments=args),
                ToolResultEntry(call_id=f"t{i}", output="updated t.md (1 bytes)"),
                AssistantTextEntry(content="Done."),
            ]
            await store.session.append(TWICE, turn, run_id=f"run-{TWICE}-{i}")
            version = Version(turn=f"run-{TWICE}-{i}:0", label=words, at=1.7e9 + i)
            assert await kept.add(TWICE, twice, "t.md", version, before.encode())
        await store.upsert(TWICE, agent="lovia", title="Twice", workspace_root=twice)
        await store.upsert(TASK, agent="lovia", title="A task", parent_id=REPO)
        for path, (before, _) in TASK_FILES.items():
            version = Version(turn=f"run-{TASK}:0", label="A task", task=True)
            where = Path(repo).resolve().as_posix()
            assert await kept.add(REPO, where, path, version, before.encode())

    asyncio.run(write())


if __name__ == "__main__":  # the seeding half, under the server's interpreter
    seed(*sys.argv[2:6])
    sys.exit(0)


import pytest  # noqa: E402  (not needed by the seeding half)

from ._harness import (  # noqa: E402
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
    more_action,
    new_page,
    server_python,
    serving,
)

pytestmark = pytest.mark.browser

TOGGLE, UNDO, HISTORY = "#files-diff-toggle", ".lv-files-undo", ".lv-files-history"
COUNTS, BASE, BODY = (
    "#files-viewer-counts",
    ".lv-files-viewer-base",
    "#files-viewer-body",
)
STAT, ROWS = "#files-changes-stat", "#files-list .lv-file-row"
HEADS = "#files-list .lv-files-msg"  # a message's heading over its files


def _git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(repo), *ident, *args], check=True)


class Site:
    def __init__(self, url: str, plain: Path, repo: Path, big: Path) -> None:
        self.url, self.plain, self.repo, self.big = url, plain, repo, big

    def reset(self) -> None:
        """Every file as the chats left it."""
        repo = {**REPO_FILES, **TASK_FILES}
        plain = {**PLAIN_FILES, **SHELL_FILES}
        for root, files in ((self.plain, plain), (self.repo, repo)):
            for path, (_, now) in files.items():
                if now is None:
                    (root / path).unlink(missing_ok=True)
                else:
                    (root / path).write_text(now)
        (self.big.with_name("twice") / "t.md").write_text(TWICE_TEXTS[2])
        (self.plain / "plain.txt").write_text("plain\n")
        (self.repo / "head.txt").write_text("head\nmore\n")
        (self.repo / "pic.bin").write_bytes(b"\x00\x02")  # git: a binary change


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    root = tmp_path_factory.mktemp("files-changes")
    home, plain, repo, big = (root / n for n in ("home", "plain", "repo", "big"))
    for d in (home, plain, repo, big):
        d.mkdir()
    (repo / "app.py").write_text("x = 1\n")
    (repo / "head.txt").write_text("head\n")
    (repo / "pic.bin").write_bytes(b"\x00\x01")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "first")
    for i, name in enumerate(BIG):  # the newest last: counted first
        (big / name).write_text(BIG_TEXT + "changed\n")
        os.utime(big / name, (1_700_000_000 + i, 1_700_000_000 + i))
    (root / "twice").mkdir()
    (root / "nohead").mkdir()
    (root / "nohead" / "n.txt").write_text("n\nm\n")
    _git(root / "nohead", "init", "-q")
    model = {
        "id": "stub",
        "name": "stub",
        "model": "stub",
        "flavor": "openai",
        "base_url": "http://127.0.0.1:9/v1",
        "api_key": "x",
        "context_window": 128000,
        "vision": "off",
    }
    config = {
        "version": 3,
        "models": [model],
        "roles": {"chat": "stub", "aux": "stub"},
        "skills": {"dirs": []},
    }
    (home / "config.json").write_text(json.dumps(config))
    subprocess.run(
        [
            server_python(),
            __file__,
            "--seed",
            str(home),
            str(plain),
            str(repo),
            str(big),
        ],
        check=True,
    )

    def command(port: int) -> list[str]:
        return ["-m", "lovia.web", "--port", str(port), "--home", str(home), str(plain)]

    with serving(command, root) as url:
        yield Site(url, plain, repo, big)


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    site.reset()
    with new_page(browser) as fresh:
        yield fresh


def row(page: Any, path: str) -> Any:
    return page.locator(f'{ROWS}[data-path="{path}"]')


def open_changes(page: Any, site: Site, chat: str, *, unfold: bool = True) -> None:
    load(page, f"{site.url}?session={chat}")
    if page.get_attribute("#files-btn", "aria-expanded") != "true":
        page.click("#files-btn")
    expect(page.locator(ROWS).first).to_be_visible()
    # The chat's files list under the message that last changed them, only
    # the newest unfolded: a test about the files themselves wants them all.
    folded = page.locator(f'{HEADS}[aria-expanded="false"]')
    while unfold and folded.count():
        folded.first.click()


def open_row(page: Any, path: str) -> None:
    row(page, path).click()
    expect(page.locator("#files-viewer-name")).to_have_text(path)


def counts(text: str) -> Any:
    """``+2 −1`` as drawn: the parts with nothing between them."""
    return re.compile("^" + re.escape(text.replace(" ", "")) + "$")


# --------------------------------------------------------------------------- #
# the list and the tab
# --------------------------------------------------------------------------- #


def test_a_plain_folder_counts_from_the_baseline(page: Any, site: Site) -> None:
    open_changes(page, site, PLAIN)
    expect(row(page, "notes.md").locator(".lv-file-change")).to_have_text(
        counts("+2 −1")
    )
    expect(row(page, "made.txt").locator(".lv-new")).to_be_visible()
    gone = row(page, "gone.md")
    expect(gone).to_have_class(re.compile(r"\blv-deleted\b"))
    expect(gone.locator(".lv-del")).to_have_text("−2")
    # No version kept and no git: listed, with nothing to count.
    expect(row(page, "plain.txt")).to_be_visible()
    expect(row(page, "plain.txt").locator(".lv-file-change")).to_have_count(0)
    # A shell command deleted it: no call names it, its kept version does.
    shelled = row(page, "shelled.md")
    expect(shelled).to_have_class(re.compile(r"\blv-deleted\b"))
    expect(shelled.locator(".lv-del")).to_have_text("−1")
    expect(page.locator(STAT)).to_have_text(counts("+6 −4"))


def test_git_counts_from_the_same_baseline_not_head(page: Any, site: Site) -> None:
    open_changes(page, site, REPO)
    # HEAD would say +2 −1: the user's own line came before the chat.
    expect(row(page, "app.py").locator(".lv-file-change")).to_have_text(counts("+1 −1"))
    expect(row(page, "fresh.txt").locator(".lv-new")).to_be_visible()
    # No version kept: HEAD stands in.
    expect(row(page, "head.txt").locator(".lv-file-change")).to_have_text(counts("+1"))
    # Only a task wrote it: listed as this chat's, and in its total.
    expect(row(page, "task.md").locator(".lv-add")).to_have_text("+1")
    expect(page.locator(STAT)).to_have_text(counts("+4 −1"))


def test_the_chats_files_list_under_the_message_that_last_changed_them(
    page: Any, site: Site
) -> None:
    open_changes(page, site, REPO, unfold=False)
    heads = page.locator(HEADS)
    expect(heads).to_have_count(2)
    expect(page.locator("#files-list .lv-files-group-label").first).to_have_text(
        "Today"
    )
    # The newest message (the task's, kept last) open; the one before folded,
    # saying how many files it holds and when it began.
    task, edit = heads.nth(0), heads.nth(1)
    expect(task).to_have_attribute("aria-expanded", "true")
    expect(task.locator(".lv-files-msg-words")).to_have_text("Task: A task")
    expect(row(page, "task.md")).to_be_visible()
    expect(edit).to_have_attribute("aria-expanded", "false")
    expect(edit.locator(".lv-files-msg-words")).to_have_text("Edit them")
    expect(edit.locator(".lv-files-msg-when")).to_have_text(
        re.compile(r"^2 files · \d\d:\d\d$")
    )
    expect(row(page, "app.py")).to_have_count(0)
    # No version names head.txt: it stands alone, not under either.
    expect(row(page, "head.txt")).not_to_have_class(re.compile(r"\blv-in-group\b"))
    edit.click()
    expect(row(page, "app.py")).to_have_class(re.compile(r"\blv-in-group\b"))
    # The arrows: left steps up from a file to its heading, then folds it.
    row(page, "app.py").focus()
    page.keyboard.press("ArrowLeft")
    expect(edit).to_be_focused()
    page.keyboard.press("ArrowLeft")
    expect(row(page, "app.py")).to_have_count(0)
    expect(edit).to_be_focused()
    page.keyboard.press("ArrowRight")
    expect(row(page, "app.py")).to_be_visible()


def test_a_filter_leaves_folds_alone_and_a_viewed_files_group_stays_open(
    page: Any, site: Site
) -> None:
    open_changes(page, site, REPO, unfold=False)
    task = page.locator(HEADS, has_text="A task")
    edit = page.locator(HEADS, has_text="Edit them")
    # A filter opens every group; a heading's click then folds nothing, then
    # or once the filter is cleared.
    page.fill("#files-filter", "task")
    task.click()
    expect(task).to_have_attribute("aria-expanded", "true")
    page.fill("#files-filter", "")
    expect(task).to_have_attribute("aria-expanded", "true")
    expect(edit).to_have_attribute("aria-expanded", "false")
    # A file viewed from a folded group: back on the list, its row is there.
    page.fill("#files-filter", "app")
    open_row(page, "app.py")
    page.click("#files-viewer-back")
    page.fill("#files-filter", "")
    expect(edit).to_have_attribute("aria-expanded", "true")
    expect(row(page, "app.py")).to_be_visible()


def test_past_the_byte_budget_rows_have_no_counts_and_the_tab_no_total(
    page: Any, site: Site
) -> None:
    open_changes(page, site, BUDGET)
    newest, oldest = row(page, BIG[-1]), row(page, BIG[0])
    expect(newest.locator(".lv-add")).to_have_text("+1")
    expect(oldest).to_be_visible()
    expect(oldest.locator(".lv-file-change")).to_have_count(0)
    expect(page.locator(STAT)).to_have_text("")


# --------------------------------------------------------------------------- #
# the viewer's header
# --------------------------------------------------------------------------- #


def test_from_changes_the_change_shows_with_its_counts(page: Any, site: Site) -> None:
    open_changes(page, site, PLAIN)
    open_row(page, "notes.md")
    expect(page.locator(TOGGLE)).to_have_attribute("aria-pressed", "true")
    expect(page.locator(TOGGLE)).to_have_attribute("aria-label", "Show changes")
    expect(page.locator(COUNTS)).to_have_text(counts("+2 −1"))
    expect(page.locator(f"{BODY} .lv-diff-line.lv-del")).to_have_text(re.compile("-b"))
    expect(page.locator(BASE)).to_be_hidden()  # the chat's own baseline, not HEAD
    expect(page.locator("#files-viewer-views")).to_have_count(0)  # no second strip


def test_the_switch_is_in_the_more_menu_and_says_what_it_does(
    page: Any, site: Site
) -> None:
    open_changes(page, site, PLAIN)
    open_row(page, "notes.md")
    toggle = page.locator(TOGGLE)
    expect(page.locator(f"{BODY} .lv-diff-line").first).to_be_visible()
    expect(toggle).to_be_hidden()  # not in the header
    more = page.locator("#files-more")
    more.focus()
    page.keyboard.press("Enter")
    item = page.locator(".lv-popup-menu [role^=menuitem]")
    item.filter(has_text="Show the whole file").press("Enter")
    expect(toggle).to_have_attribute("aria-pressed", "false")
    expect(page.locator(f"{BODY} .lv-diff-line")).to_have_count(0)
    expect(page.locator(BODY)).to_contain_text("B")
    expect(more).to_be_focused()  # the keyboard stays, to switch back from
    more_action(page, "Show changes")
    expect(toggle).to_have_attribute("aria-pressed", "true")
    expect(page.locator(f"{BODY} .lv-diff-line").first).to_be_visible()


def test_from_files_the_whole_file_shows(page: Any, site: Site) -> None:
    open_changes(page, site, PLAIN)
    page.click("#files-tab-browse")
    page.click('#files-list [role=treeitem][data-path="notes.md"]')
    expect(page.locator("#files-viewer-name")).to_have_text("notes.md")
    expect(page.locator(TOGGLE)).to_have_attribute("aria-pressed", "false")
    expect(page.locator(BODY)).to_contain_text("B")
    expect(page.locator(f"{BODY} .lv-diff-line")).to_have_count(0)
    expect(page.locator(COUNTS)).to_have_text(counts("+2 −1"))


def test_a_new_file_has_its_counts_and_no_toggle_or_undo(page: Any, site: Site) -> None:
    open_changes(page, site, PLAIN)
    open_row(page, "made.txt")
    expect(page.locator(BODY)).to_contain_text("3")
    expect(page.locator(COUNTS)).to_have_text("+3")
    expect(page.locator(TOGGLE)).to_have_count(0)
    expect(page.locator(UNDO)).to_have_count(0)


def test_head_stands_in_where_no_version_was_kept_and_says_so(
    page: Any, site: Site
) -> None:
    open_changes(page, site, REPO)
    open_row(page, "head.txt")
    # Beside the counts, and their tooltip says why there is no Undo.
    expect(page.locator(BASE)).to_have_text("· since last commit")
    expect(page.locator(COUNTS)).to_have_attribute(
        "title", "Since the last commit · no copy from before this chat, so no Undo"
    )
    expect(page.locator(TOGGLE)).to_have_attribute("aria-pressed", "true")
    expect(page.locator(BODY)).to_contain_text("more")
    expect(page.locator(UNDO)).to_have_count(0)  # not the chat's change to undo


# --------------------------------------------------------------------------- #
# Undo and History
# --------------------------------------------------------------------------- #


def test_undo_in_a_plain_folder_and_its_redo(page: Any, site: Site) -> None:
    open_changes(page, site, PLAIN)
    names = page.locator(f"{ROWS} .lv-file-row-name")
    expect(row(page, "notes.md").locator(".lv-add")).to_be_visible()
    order = names.all_inner_texts()
    open_row(page, "notes.md")
    expect(page.locator(UNDO)).to_have_attribute(
        "title", "Restore the file from before this chat, undoing any edits made since"
    )
    page.click(UNDO)
    expect(page.locator(BODY)).to_contain_text("b")
    expect(page.locator(UNDO)).to_have_count(0)
    assert (site.plain / "notes.md").read_text() == "a\nb\nc\n"
    # Back in the list: said to hold no change, and in its place still.
    page.click("#files-viewer-back")
    expect(row(page, "notes.md").locator(".lv-same")).to_have_text("No changes")
    assert names.all_inner_texts() == order
    open_row(page, "notes.md")
    page.click(".lv-toast .lv-toast-action")  # Redo
    expect(page.locator(BODY)).to_contain_text("B")
    assert (site.plain / "notes.md").read_text() == "a\nB\nc\nd\n"


def test_undos_notice_and_its_redo_stay_until_dismissed(page: Any, site: Site) -> None:
    # Undo also takes back edits made after the chat's: its Redo must not
    # time out before the user notices.
    page.clock.install()
    open_changes(page, site, PLAIN)
    open_row(page, "notes.md")
    page.click(UNDO)
    toast = page.locator(".lv-toast").last
    expect(toast).to_contain_text("notes.md is back to before this chat")
    page.clock.run_for(60_000)
    expect(toast.locator(".lv-toast-action")).to_have_text("Redo")
    toast.click(position={"x": 6, "y": 6})  # on its text, not Redo: dismisses it
    expect(page.locator(".lv-toast")).to_have_count(0)


def test_undo_in_git_puts_back_the_baseline_not_head(page: Any, site: Site) -> None:
    open_changes(page, site, REPO)
    open_row(page, "app.py")
    page.click(UNDO)
    expect(page.locator(UNDO)).to_have_count(0)
    # The user's own uncommitted line stays: it came before the chat.
    assert (site.repo / "app.py").read_text() == "x = 1\nuser = 1\n"


def test_undo_brings_back_a_file_the_chat_deleted(page: Any, site: Site) -> None:
    open_changes(page, site, PLAIN)
    open_row(page, "gone.md")
    expect(page.locator(f"{BODY} .lv-diff-line.lv-del")).to_have_count(2)
    expect(page.locator(TOGGLE)).to_have_count(0)  # only the change to show
    expect(page.locator(COUNTS)).to_have_text("−2")
    page.click(UNDO)
    toast = page.locator(".lv-toast").last
    expect(toast).to_contain_text("Restored gone.md")
    expect(toast.locator(".lv-toast-action")).to_have_count(0)  # no Redo: no delete
    expect(page.locator(f"{BODY} .lv-diff-line")).to_have_count(0)  # the file itself
    expect(page.locator(BODY)).to_contain_text("y")
    assert (site.plain / "gone.md").read_text() == "x\ny\n"


def test_history_offers_the_last_commit_in_git_to_view_only(
    page: Any, site: Site
) -> None:
    open_changes(page, site, REPO)
    open_row(page, "app.py")
    expect(page.locator(BASE)).to_be_hidden()
    page.click(HISTORY)
    page.locator(".lv-popup-menu").get_by_text("Last commit").click()
    expect(page.locator(BASE)).to_have_text("· since last commit")
    # HEAD's diff: the user's line is in it too.
    expect(page.locator(f"{BODY} .lv-diff-line.lv-add")).to_have_count(2)
    expect(page.locator(TOGGLE)).to_have_count(0)
    bar = page.locator(".lv-files-version-bar")
    expect(bar).to_contain_text("Last commit")
    expect(bar.locator("button.lv-btn")).to_have_count(0)  # no Restore
    expect(page.locator(UNDO)).to_have_count(0)
    bar.get_by_role("button", name="Back to all changes").click()
    expect(bar).to_have_count(0)
    expect(page.locator(BASE)).to_be_hidden()
    expect(page.locator(f"{BODY} .lv-diff-line.lv-add")).to_have_count(1)


def test_a_message_shows_its_own_change_wherever_it_is_opened(
    page: Any, site: Site
) -> None:
    # Two messages changed t.md: +1, then +1 −1. A reply's card, the history
    # and the diff say the same of each — never the later one's lines too.
    open_changes(page, site, TWICE)
    adds, dels = (page.locator(f"{BODY} .lv-diff-line.lv-{k}") for k in ("add", "del"))
    bar = page.locator(".lv-files-version-bar")
    cards = page.locator("#transcript .lv-changed")
    expect(cards.nth(0).locator(".lv-changed-path")).to_have_text(counts("t.md+1"))
    cards.nth(0).locator(".lv-changed-path").click()
    expect(bar).to_contain_text("Changes from “Add a line”")
    expect(page.locator(COUNTS)).to_have_text(counts("+1"))
    expect(adds).to_have_text([re.compile(r"\+c$")])
    expect(dels).to_have_count(0)
    # The whole file is as that message left it, not as it is now.
    more_action(page, "Show the whole file")
    expect(page.locator(BODY)).to_contain_text("b")
    expect(page.locator(BODY)).not_to_contain_text("B")
    # The history: all of it, each message's own, then the original.
    page.click(HISTORY)
    items = page.locator(".lv-popup-menu [role^=menuitem]")
    expect(items).to_have_text(
        [
            re.compile(r"^All changes · \+2 −1$"),
            re.compile(r" · Shout b · \+1 −1$"),
            re.compile(r" · Add a line · \+1$"),
            re.compile(r" · Original version$"),
        ]
    )
    items.nth(1).click()
    expect(bar).to_contain_text("Changes from “Shout b”")
    expect(page.locator(COUNTS)).to_have_text(counts("+1 −1"))
    expect(adds).to_have_text([re.compile(r"\+B$")])
    # Back to all the chat changed.
    bar.get_by_role("button", name="Back to all changes").click()
    expect(bar).to_have_count(0)
    expect(page.locator(COUNTS)).to_have_text(counts("+2 −1"))


def test_restoring_to_before_a_message_says_later_changes_went_too(
    page: Any, site: Site
) -> None:
    open_changes(page, site, TWICE)
    first = page.locator("#transcript .lv-changed .lv-changed-path").first
    expect(first).to_have_text(counts("t.md+1"))  # counted: it knows its change
    first.click()
    bar = page.locator(".lv-files-version-bar")
    bar.get_by_role("button", name="Restore to before").click()
    toast = page.locator(".lv-toast").filter(has_text="later changes")
    expect(toast).to_be_visible()
    assert (site.big.with_name("twice") / "t.md").read_text() == TWICE_TEXTS[0]
    toast.get_by_role("button", name="Undo").click()
    expect(
        page.locator(".lv-toast").filter(has_text="Undid the restore")
    ).to_be_visible()
    assert (site.big.with_name("twice") / "t.md").read_text() == TWICE_TEXTS[2]


def test_history_has_no_last_commit_outside_git(page: Any, site: Site) -> None:
    open_changes(page, site, PLAIN)
    open_row(page, "notes.md")
    page.click(HISTORY)
    menu = page.locator(".lv-popup-menu")
    expect(menu.get_by_text("All changes")).to_be_visible()
    expect(menu.get_by_text("Last commit")).to_have_count(0)


def test_history_has_no_last_commit_before_the_first_commit(
    page: Any, site: Site
) -> None:
    open_changes(page, site, NOHEAD)
    open_row(page, "n.txt")
    expect(page.locator(COUNTS)).to_have_text("+1")  # counted from its version
    page.click(HISTORY)
    menu = page.locator(".lv-popup-menu")
    expect(menu.get_by_text("All changes")).to_be_visible()
    expect(menu.get_by_text("Last commit")).to_have_count(0)


def test_last_commit_picked_beside_the_whole_file_shows_its_diff(
    page: Any, site: Site
) -> None:
    open_changes(page, site, REPO)
    page.click("#files-tab-browse")
    page.click('#files-list [role=treeitem][data-path="app.py"]')
    expect(page.locator(TOGGLE)).to_have_attribute("aria-pressed", "false")
    expect(page.locator(BODY)).to_contain_text("x = 2")
    page.click(HISTORY)
    page.locator(".lv-popup-menu").get_by_text("Last commit").click()
    expect(page.locator(f"{BODY} .lv-diff-line.lv-add")).to_have_count(2)
    expect(page.locator(BASE)).to_have_text("· since last commit")


def test_a_file_too_long_to_compare_opens_whole(page: Any, site: Site) -> None:
    open_changes(page, site, PLAIN)
    expect(row(page, "long.txt").locator(".lv-file-change")).to_have_count(0)
    open_row(page, "long.txt")
    expect(page.locator(BODY)).to_contain_text("x")
    expect(page.locator(TOGGLE)).to_have_count(0)  # no comparison to switch to
    expect(page.locator(f"{BODY} .lv-diff-line")).to_have_count(0)


def test_a_message_that_deleted_the_file_offers_no_whole_file(
    page: Any, site: Site
) -> None:
    open_changes(page, site, PLAIN)
    open_row(page, "shelled.md")
    page.click(HISTORY)
    page.locator(".lv-popup-menu [role^=menuitem]").filter(has_text="Edit them").click()
    expect(page.locator(".lv-files-version-bar")).to_contain_text("Changes from")
    expect(page.locator(f"{BODY} .lv-diff-line.lv-del")).to_have_count(1)
    page.click("#files-more")
    menu = page.locator(".lv-popup-menu")
    expect(menu.get_by_text("Copy path")).to_be_visible()
    expect(menu.get_by_text("Show the whole file")).to_have_count(0)


def test_undo_brings_back_a_file_a_shell_command_deleted(page: Any, site: Site) -> None:
    open_changes(page, site, PLAIN)
    names = page.locator(f"{ROWS} .lv-file-row-name")
    expect(row(page, "shelled.md").locator(".lv-del")).to_be_visible()
    order = names.all_inner_texts()
    # Ordered by when the chat changed them, not by the files' times.
    assert order.index("shell2.md") < order.index("shelled.md")
    open_row(page, "shelled.md")
    expect(page.locator(COUNTS)).to_have_text("−1")
    page.click(UNDO)
    expect(page.locator(".lv-toast").last).to_contain_text("Restored shelled.md")
    assert (site.plain / "shelled.md").read_text() == "s\n"
    # Made again, it is the newest file on disk: still in its place.
    page.click("#files-viewer-back")
    expect(row(page, "shelled.md").locator(".lv-same")).to_be_visible()
    assert names.all_inner_texts() == order


def test_a_deleted_file_on_screen_survives_a_switch_to_another_chat(
    page: Any, site: Site
) -> None:
    open_changes(page, site, PLAIN)
    open_row(page, "gone.md")
    expect(page.locator(f"{BODY} .lv-diff-line.lv-del")).to_have_count(2)
    # QUIET kept no version of it, and the list still names it deleted until
    # QUIET's own comes: the viewer must decide once, not reopen forever.
    # Switched from a task of its own, so this call returns either way; the
    # wait's timeout is the driver's, which a page held by a loop can't stop.
    page.evaluate("id => void setTimeout(() => window.lovia.openChat(id))", QUIET)
    page.wait_for_function(
        f"() => window.lovia.state?.sessionId === '{QUIET}'", timeout=5000
    )
    expect(page.locator("#files-viewer-name")).to_have_text("gone.md")
    expect(page.locator(TOGGLE)).to_have_count(0)
    expect(page.locator(f"{BODY} .lv-diff-line")).to_have_count(0)


def test_narrow_a_head_diff_without_counts_still_says_its_baseline(
    browser: Any,  # noqa: F811  (the fixture)
    site: Site,
) -> None:
    site.reset()
    context = browser.new_context(
        viewport={"width": 1100, "height": 800}, locale="en-US"
    )
    context.set_default_timeout(5000)
    try:
        page = context.new_page()
        open_changes(page, site, REPO)
        page.click("#files-tab-browse")
        page.click('#files-list [role=treeitem][data-path="pic.bin"]')
        expect(page.locator(TOGGLE)).to_have_count(1)  # git's binary change
        expect(page.locator(COUNTS)).to_have_count(0)
        expect(page.locator(BASE)).to_be_hidden()  # no room at this width
        expect(page.locator("#files-viewer-name")).to_have_attribute(
            "title", re.compile("Since the last commit")
        )
    finally:
        context.close()


def test_narrow_history_stays_in_the_header(
    browser: Any,  # noqa: F811  (the fixture)
    site: Site,
) -> None:
    site.reset()
    context = browser.new_context(
        viewport={"width": 1100, "height": 800}, locale="en-US"
    )
    context.set_default_timeout(5000)
    try:
        page = context.new_page()
        open_changes(page, site, PLAIN)
        open_row(page, "notes.md")
        expect(page.locator(UNDO)).to_be_visible()
        # What each message changed is one click away at any width.
        page.click(HISTORY)
        expect(
            page.locator(".lv-popup-menu").get_by_text("Original version")
        ).to_be_visible()
        page.keyboard.press("Escape")
        page.click("#files-more")
        expect(
            page.locator(".lv-popup-menu").get_by_text("Change history")
        ).to_have_count(0)
    finally:
        context.close()


def test_a_narrow_background_viewer_folds_its_copy_into_more(
    browser: Any,  # noqa: F811  (the fixture)
    site: Site,
) -> None:
    site.reset()
    context = browser.new_context(
        viewport={"width": 1100, "height": 800}, locale="en-US"
    )
    context.set_default_timeout(5000)
    try:
        page = context.new_page()
        open_changes(page, site, REPO)
        page.click("#files-tab-background")
        page.click('#background-list [data-focus="ended"]')  # the task, ended
        page.locator(".lv-bg-row").first.click()
        expect(page.locator("#files-viewer-name")).to_have_text("A task")
        expect(page.locator("#files-copy")).to_be_hidden()  # folded at this width
        page.click("#files-more")
        expect(
            page.locator(".lv-popup-menu").get_by_text("Copy content")
        ).to_be_visible()
    finally:
        context.close()
