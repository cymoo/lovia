"""A changed file's diff and its earlier versions in the Files viewer, pinned
before the viewer's rewrite (#638): git's diff with its line numbers, a diff
that fails, Undo waiting for its diff, a version's text answered late, a
restore that fails or lands while another file is open, and what Copy copies
once a file was restored.

A real ``lovia web`` with Chromium; ``_files_viewer_site.py`` says what the
folders hold. Asserts only what a user sees. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._files_viewer_site import (
    BODY,
    CHAT,
    NAME,
    NEW,
    OLD,
    REPO_CHAT,
    Site,
    expect_clipboard,
    fresh_page,
    header_action,
    open_chat,
    open_file,
    row,
    serving_site,
    settle,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    more_action,
)

pytestmark = pytest.mark.browser

HISTORY, UNDO, BAR = ".lv-files-history", ".lv-files-undo", ".lv-files-version-bar"
NOTE = f"{BODY} .lv-files-note"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with fresh_page(browser, site) as fresh:
        yield fresh


def pick(page: Any, name: str) -> None:
    """Pick ``name`` ("All changes", "Original version", …) in the history menu."""
    page.click(HISTORY)
    page.locator(".lv-popup-menu [role^=menuitem]").filter(has_text=name).click()


def restore(page: Any) -> None:
    page.locator(BAR).get_by_role("button", name="Restore").click()


# ---- The diff ----------------------------------------------------------------------


def open_gits_change(page: Any, site: Site, path: str) -> None:
    """``path`` from Changes' "other uncommitted changes": its diff against HEAD."""
    open_chat(page, site, REPO_CHAT, "changes")
    page.click("#files-list .lv-files-group-toggle")
    row(page, path).click()


def test_gits_diff_numbers_each_line_old_and_new(page: Any, site: Site) -> None:
    open_gits_change(page, site, "app.py")
    lines = page.locator(f"{BODY} .lv-diff-line")
    expect(lines).to_have_count(4)
    expect(lines.nth(0)).to_have_class("lv-diff-line lv-hunk")
    expect(lines.nth(0)).to_contain_text("@@ -1,2 +1,2 @@")
    numbers = [
        (["", ""], "lv-hunk"),
        (["1", ""], "lv-del"),
        (["", "1"], "lv-add"),
        (["2", "2"], ""),
    ]
    for i, (n, kind) in enumerate(numbers):
        expect(lines.nth(i).locator(".lv-diff-n")).to_have_text(n)
        if kind:
            expect(lines.nth(i)).to_have_class(f"lv-diff-line {kind}")
    expect(lines.nth(1).locator(".lv-diff-code")).to_have_text("-x = 1")
    expect(lines.nth(2).locator(".lv-diff-code")).to_have_text("+x = 2")
    expect(lines.nth(3).locator(".lv-diff-code")).to_have_text(" y = 1")


def test_a_diff_that_fails_says_why(page: Any, site: Site) -> None:
    page.route(
        "**/api/workspace/diff*",
        lambda route: route.fulfill(
            status=500, json={"detail": {"message": "git broke"}}
        ),
    )
    open_gits_change(page, site, "app.py")
    expect(page.locator(NOTE)).to_have_text("git broke")
    expect(page.locator("#files-copy")).to_be_hidden()  # nothing to copy


def test_a_late_diff_is_not_drawn_once_the_whole_file_is_back(
    page: Any, site: Site
) -> None:
    open_chat(page, site, REPO_CHAT)
    open_file(page, "app.py")  # from the tree: the whole file
    expect(page.locator(BODY)).to_contain_text("x = 2")
    release = held(page, "**/api/workspace/diff*")
    with page.expect_request("**/api/workspace/diff*"):
        more_action(page, "Show changes")
    more_action(page, "Show the whole file")  # back before it came
    expect(page.locator("#files-diff-toggle")).to_have_attribute(
        "aria-pressed", "false"
    )
    expect(page.locator(BODY)).to_contain_text("x = 2")
    release()
    expect(page.locator(f"{BODY} .lv-diff-line")).to_have_count(0)
    expect(page.locator(BODY)).to_have_text("x = 2\ny = 1\n")


def test_a_version_diff_that_fails_says_why(page: Any, site: Site) -> None:
    page.route(
        "**/api/originals/diff*",
        lambda route: route.fulfill(
            status=500, json={"detail": {"message": "no copy"}}
        ),
    )
    open_chat(page, site, CHAT, "changes")
    row(page, "notes.md").click()
    expect(page.locator(NOTE)).to_have_text("no copy")
    expect(page.locator(UNDO)).to_have_count(0)  # no diff known to undo


def test_undo_waits_for_the_diff_it_would_undo(page: Any, site: Site) -> None:
    open_chat(page, site, CHAT)
    release = held(page, "**/api/originals/diff*")
    with page.expect_request("**/api/originals/diff*"):
        open_file(page, "notes.md")  # the whole file: Undo asks for the diff itself
    expect(page.locator(BODY)).to_contain_text("new line")
    expect(page.locator(UNDO)).to_have_count(0)
    release()
    expect(page.locator(UNDO)).to_be_visible()
    expect(page.locator(BODY)).to_contain_text("new line")  # the file stays drawn


# ---- A version ---------------------------------------------------------------------


def test_the_version_bar_is_a_status_naming_the_version(page: Any, site: Site) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    pick(page, "Original version")
    bar = page.locator(BAR)
    expect(bar).to_have_attribute("role", "status")
    expect(bar).to_contain_text("Original version")
    expect(bar.get_by_role("link")).to_have_count(0)  # its download: in "⋯"
    with page.expect_download() as got:
        more_action(page, "Download this version")
    assert re.search(r"/api/originals/content\?.*download=1", got.value.url)
    expect(page.locator(HISTORY)).to_have_attribute("aria-haspopup", "menu")
    bar.get_by_role("button", name="Back to all changes").click()
    expect(bar).to_have_count(0)
    expect(page.locator(BODY)).to_contain_text("new line")


def test_a_picked_version_is_kept_while_another_tab_is_on(
    page: Any, site: Site
) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    pick(page, "Original version")
    expect(page.locator(BODY)).to_contain_text("old line")
    page.click("#files-tab-changes")
    page.click("#files-tab-browse")
    expect(page.locator(NAME)).to_have_text("notes.md")
    expect(page.locator(BAR)).to_contain_text("Original version")
    expect(page.locator(BODY)).to_contain_text("old line")
    expect(page.locator(BODY)).not_to_contain_text("new line")


def test_a_late_versions_text_is_not_drawn_over_now(page: Any, site: Site) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    expect(page.locator(UNDO)).to_be_visible()
    release = held(page, "**/api/originals/content*")
    with page.expect_request("**/api/originals/content*"):
        pick(page, "Original version")
    pick(page, "All changes")
    expect(page.locator(BAR)).to_have_count(0)
    expect(page.locator(BODY)).to_contain_text("new line")
    release()
    expect(page.locator(BODY)).to_contain_text("new line")
    expect(page.locator(BODY)).not_to_contain_text("old line")
    expect(page.locator(BAR)).to_have_count(0)


def test_a_late_versions_text_is_not_drawn_into_the_next_file(
    page: Any, site: Site
) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    release = held(page, "**/api/originals/content*")
    with page.expect_request("**/api/originals/content*"):
        pick(page, "Original version")
    open_file(page, "plain.txt")
    expect(page.locator(BODY)).to_contain_text("plain text")
    release()
    expect(page.locator(NAME)).to_have_text("plain.txt")
    expect(page.locator(BODY)).to_have_text("plain text\n")
    expect(page.locator(BAR)).to_have_count(0)


# ---- Restore -----------------------------------------------------------------------


def test_a_restore_that_fails_says_why_and_keeps_the_version(
    page: Any, site: Site
) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    pick(page, "Original version")
    expect(page.locator(BODY)).to_contain_text("old line")
    page.route(
        "**/api/originals/restore",
        lambda route: route.fulfill(
            status=409, json={"detail": {"message": "A run is under way"}}
        ),
    )
    restore(page)
    toast = page.locator(".lv-toast-error")
    expect(toast).to_contain_text("A run is under way")
    expect(toast).to_have_attribute("role", "alert")
    expect(page.locator(BAR)).to_contain_text("Original version")
    expect(page.locator(BODY)).to_contain_text("old line")
    assert (site.ws / "notes.md").read_text() == NEW


def test_a_restore_answered_after_another_file_opened_leaves_that_file(
    page: Any, site: Site
) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    pick(page, "Original version")
    expect(page.locator(BODY)).to_contain_text("old line")
    restored = held(page, "**/api/originals/restore")
    with page.expect_request("**/api/originals/restore"):
        restore(page)
    open_file(page, "plain.txt")
    expect(page.locator(BODY)).to_contain_text("plain text")
    restored()
    expect(page.locator(".lv-toast")).to_contain_text("Restored notes.md")
    expect(page.locator(NAME)).to_have_text("plain.txt")
    expect(page.locator(BODY)).to_have_text("plain text\n")
    expect(page.locator(BAR)).to_have_count(0)
    assert (site.ws / "notes.md").read_text() == OLD
    open_file(page, "notes.md")  # at "Now": the file as restored
    expect(page.locator(BODY)).to_contain_text("old line")
    expect(page.locator(BAR)).to_have_count(0)


def test_a_restore_landing_while_another_file_looks_up_its_versions(
    page: Any, site: Site
) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    pick(page, "Original version")
    expect(page.locator(BODY)).to_contain_text("old line")
    restored = held(page, "**/api/originals/restore")
    with page.expect_request("**/api/originals/restore"):
        restore(page)
    versions = held(page, "**/api/originals?*")
    with page.expect_request("**/api/originals?*"):
        page.click("#files-refresh")  # asks for the chat's versions anew
    open_file(page, "log.txt")  # it opens on them: still out
    restored()
    expect(page.locator(".lv-toast")).to_contain_text("Restored notes.md")
    versions()
    expect(page.locator(NAME)).to_have_text("log.txt")
    expect(page.locator(BODY)).to_have_text("log after\n")
    expect(page.locator(UNDO)).to_be_visible()  # its own versions, not notes.md's
    expect(page.locator(BAR)).to_have_count(0)
    assert (site.ws / "notes.md").read_text() == OLD


def test_copy_after_a_restore_copies_the_restored_file(page: Any, site: Site) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    pick(page, "Original version")
    expect(page.locator(BODY)).to_contain_text("old line")
    reread = "**/api/workspace/file?*path=notes.md*"
    with page.expect_response(reread):  # read again once written
        restore(page)
    expect(page.locator(BAR)).to_have_count(0)
    settle(page)
    header_action(page, "#files-copy", "Copy content")
    expect_clipboard(page, OLD)


def test_copy_while_a_restored_file_is_read_again_copies_what_is_shown(
    page: Any, site: Site
) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    pick(page, "Original version")
    expect(page.locator(BODY)).to_contain_text("old line")
    held(page, "**/api/originals?*")  # the versions, asked again after the write
    with page.expect_response("**/api/originals/restore"):
        restore(page)
    expect(page.locator(BODY)).to_contain_text("old line")
    expect(page.locator(BODY)).not_to_contain_text("new line")
    header_action(page, "#files-copy", "Copy content")
    expect_clipboard(page, OLD)
