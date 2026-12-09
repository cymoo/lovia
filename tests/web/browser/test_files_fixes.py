"""Fixes to the Files panel after its move to components (#638, step 5),
each pinned by a test that failed before it: a late change list of the chat
just left, the open folders, the open file and the panel's tab kept across a
reload or a folder switch, and where keyboard focus goes after an action
takes away what had it (it moves only when it was lost).

These drive a real ``lovia web`` with Chromium and assert only what a user
sees. ``_files_panel_site.py`` says what the workspace holds. Skipped without
``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from ._files_panel_site import (
    ALT,
    BROWSE,
    CHANGES,
    CHAT,
    LIST,
    OTHER,
    ROOT,
    STAT,
    Site,
    fresh_page,
    names,
    nothing_newer,
    open_panel,
    row,
    serving_site,
    switch_chat,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
)

pytestmark = pytest.mark.browser

BACKGROUND = "#files-tab-background"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with fresh_page(browser, site) as fresh:
        yield fresh


# ---- Late answers ----------------------------------------------------------------


def test_a_late_change_list_is_not_drawn_over_the_next_chat_in_its_folder(
    page: Any, site: Site
) -> None:
    load(page, f"{site.url}?session={CHAT}")
    release = held(page, f"**/api/workspace/changes?*session_id={CHAT}*")
    with page.expect_request("**/api/workspace/changes*"):
        page.click("#files-btn")
    switch_chat(page, OTHER)  # the same folder: no new listing of its own
    # Its own list, asked without waiting for the last chat's.
    expect(names(page)).to_have_text(["guide.md"])
    with nothing_newer(page, f"**/api/workspace/changes?*session_id={OTHER}*"):
        release()  # CHAT's, asked with CHAT's files
        expect(names(page)).to_have_text(["guide.md"])
        expect(page.locator(STAT)).to_have_text("+2")


def test_a_late_change_map_a_cards_diff_asked_for_is_not_kept_in_the_next_chat(
    page: Any, site: Site
) -> None:
    load(page, f"{site.url}?session={CHAT}")
    if page.get_attribute("#files-btn", "aria-expanded") == "true":
        page.click("#files-btn")
    mine = f"**/api/workspace/changes?*session_id={CHAT}*"
    asked: list[Any] = []
    page.on("request", lambda r: "/workspace/changes" in r.url and asked.append(r))
    release = held(page, mine)
    # From a closed panel: the panel's list, and the change map the diff waits on.
    page.locator("#transcript .lv-changed .lv-changed-path").filter(
        has_text="report.md"
    ).click()
    for _ in range(500):  # both asked with CHAT's files before the switch
        if len(asked) >= 2:
            break
        page.wait_for_timeout(10)
    assert len(asked) >= 2, "the card's diff asked for no change map"
    switch_chat(page, OTHER)  # the same folder
    expect(page.locator(STAT)).to_have_text("+2")  # its own map
    with nothing_newer(page, f"**/api/workspace/changes?*session_id={OTHER}*"):
        release()  # CHAT's map, which nothing asked after it would put right
        expect(page.locator(STAT)).to_have_text("+2")


def test_the_next_chats_list_says_loading_not_that_it_changed_nothing(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    pattern = f"**/api/workspace/changes?*session_id={OTHER}*"
    release = held(page, pattern)
    with page.expect_request(pattern):
        switch_chat(page, OTHER)  # it changed docs/guide.md
    expect(page.locator(LIST)).to_have_text("Loading…")  # once the wait is felt
    expect(page.locator(LIST)).not_to_contain_text("No files changed")
    release()
    expect(names(page)).to_have_text(["guide.md"])


# ---- Kept across a reload or a folder switch --------------------------------------


def test_the_open_folders_are_kept_for_each_folder(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "docs").click()
    expect(row(page, "docs/guide.md")).to_be_visible()
    switch_chat(page, ALT)  # another folder, with a docs/ of its own
    expect(names(page)).to_have_text(["docs", "report.md"])
    expect(row(page, "docs")).to_have_attribute("aria-expanded", "false")
    row(page, "docs").click()
    expect(row(page, "docs/only-alt.md")).to_be_visible()
    switch_chat(page, CHAT)  # back: its docs/ is open again
    expect(row(page, "docs/guide.md")).to_be_visible()
    expect(row(page, "docs")).to_have_attribute("aria-expanded", "true")
    switch_chat(page, ALT)
    expect(row(page, "docs/only-alt.md")).to_be_visible()


def test_the_open_file_comes_back_after_a_reload_while_the_chat_list_is_slow(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    release = held(page, "**/api/sessions?*")
    page.goto(f"{site.url}?session={CHAT}", wait_until="domcontentloaded")
    # Before the chat is known the page is a draft in the same folder, and
    # the file comes back there first.
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    release()  # then the chat loads, which closes the viewer
    page.evaluate("() => window.lovia.ready")  # the start is over
    expect(page.locator("#transcript")).to_contain_text(f"Write ({CHAT})")
    expect(page.locator("#files-viewer")).to_be_visible()
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")


def test_a_late_restore_of_the_reloads_draft_does_not_reopen_a_closed_file(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    sessions = held(page, "**/api/sessions?*")
    draft = "**/api/workspace/file?*root=*"  # the draft's "still there?"
    late = held(page, draft)
    with page.expect_request(draft):
        page.goto(f"{site.url}?session={CHAT}", wait_until="domcontentloaded")
    sessions()  # the chat loads, and restores the file itself
    page.evaluate("() => window.lovia.ready")
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    page.keyboard.press("Escape")  # closed by the user
    expect(page.locator("#files-viewer")).to_be_hidden()
    late()  # the draft's answer, after all that
    expect(page.locator("#files-viewer")).to_be_hidden()


def test_the_panels_tab_is_kept_across_a_reload(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    load(page, f"{site.url}?session={CHAT}")
    expect(page.locator(BROWSE)).to_have_attribute("aria-selected", "true")
    expect(page.locator(LIST)).to_have_attribute("role", "tree")
    expect(names(page)).to_have_text(ROOT)
    page.click(BACKGROUND)
    expect(page.locator(BACKGROUND)).to_have_attribute("aria-selected", "true")
    load(page, f"{site.url}?session={CHAT}")
    expect(page.locator(BACKGROUND)).to_have_attribute("aria-selected", "true")
    expect(page.locator("#background-list")).to_be_visible()
    page.click("#files-btn")  # back to the file tab last on
    expect(page.locator(BROWSE)).to_have_attribute("aria-selected", "true")


def test_the_last_tabs_rows_open_nothing_until_the_new_tabs_list_is_in(
    page: Any, site: Site
) -> None:
    # #697: after a reload Changes is cold, and the tree stayed on screen,
    # live, under the Changes tab: a click there opened the whole file.
    open_panel(page, site, CHAT, BROWSE)
    load(page, f"{site.url}?session={CHAT}")
    expect(names(page)).to_have_text(ROOT)
    release = held(page, f"**/api/workspace/changes?*session_id={CHAT}*")
    with page.expect_request("**/api/workspace/changes*"):
        page.click(CHANGES)
    stale = row(page, "report.md")
    expect(stale).to_be_visible()  # the tree's rows wait, rather than blank
    box = stale.bounding_box()
    assert box is not None
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    release()
    expect(names(page)).to_have_text(["summary.md", "report.md"])
    expect(page.locator("#files-viewer-name")).to_be_hidden()
    row(page, "report.md").click()  # the change list's own row works
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")


# ---- Focus ------------------------------------------------------------------------


def test_show_in_folder_tree_focuses_the_row_it_shows(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT)
    row(page, "notes/summary.md").click()
    expect(page.locator("#files-viewer-name")).to_have_text("summary.md")
    page.click("#files-more")
    page.get_by_role("menu").get_by_role("menuitem", name="Show in folder tree").click()
    expect(row(page, "notes/summary.md")).to_be_focused()


def test_collapse_all_leaves_the_keyboard_on_the_list(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "docs").click()
    expect(row(page, "docs/guide.md")).to_be_visible()
    page.locator("#files-collapse").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#files-collapse")).to_be_hidden()  # nothing left to fold
    expect(row(page, "docs")).to_be_focused()


def test_show_more_that_shows_the_rest_focuses_the_first_row_it_showed(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "many").click()
    more = page.get_by_role("button", name="Show more · 5 left")
    more.focus()
    page.keyboard.press("Enter")
    expect(more).to_have_count(0)
    expect(row(page, "many/f200.txt")).to_be_focused()


def test_a_file_opened_from_a_row_over_the_list_takes_the_keyboard_to_back(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    page.locator("#files-filter").focus()
    page.keyboard.press("Tab")
    page.keyboard.press("ArrowDown")
    expect(row(page, "report.md")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    expect(page.locator(LIST)).to_be_hidden()  # narrow: the file covers the list
    expect(page.locator("#files-viewer-back")).to_be_focused()


def test_leaving_a_file_puts_the_keyboard_back_on_its_row(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    page.keyboard.press("Escape")
    expect(page.locator("#files-viewer")).to_be_hidden()
    expect(row(page, "report.md")).to_be_focused()
    row(page, "notes/summary.md").click()
    expect(page.locator("#files-viewer-name")).to_have_text("summary.md")
    page.click("#files-viewer-back")
    expect(row(page, "notes/summary.md")).to_be_focused()


def test_back_before_a_files_versions_are_known_returns_to_its_row(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    with page.expect_request("**/api/originals?*"):
        held(page, "**/api/originals?*")  # never answered here
        page.click("#files-refresh")  # asks for the chat's versions anew
    row(page, "report.md").click()  # opens while they are on their way
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    page.click("#files-viewer-back")
    expect(row(page, "report.md")).to_be_focused()


def test_escape_before_a_files_versions_are_known_closes_it(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    with page.expect_request("**/api/originals?*"):
        held(page, "**/api/originals?*")  # never answered here
        page.click("#files-refresh")  # asks for the chat's versions anew
    row(page, "report.md").click()  # opens while they are on their way
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    page.keyboard.press("Escape")
    expect(page.locator("#files-viewer")).to_be_hidden()
    expect(row(page, "report.md")).to_be_focused()


def test_a_file_still_looking_up_its_versions_stays_with_its_tab(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    with page.expect_request("**/api/originals?*"):
        release = held(page, "**/api/originals?*")
        page.click("#files-refresh")  # asks for the chat's versions anew
    row(page, "report.md").click()  # opens while they are on their way
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    page.click(BROWSE)
    expect(page.locator("#files-viewer")).to_be_hidden()
    expect(row(page, "README.md")).to_be_visible()
    release()  # the versions arrive: report.md waits on its own tab
    expect(page.locator("#files-viewer")).to_be_hidden()
    page.click(CHANGES)
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")


def test_a_chat_switch_leaves_the_keyboard_on_the_lists_tab_stop(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").focus()
    switch_chat(page, OTHER)  # the same folder: CHAT's rows go
    expect(row(page, "docs/guide.md")).to_be_focused()
    switch_chat(page, ALT)  # another folder: its list starts over
    expect(names(page)).to_have_text(["report.md"])
    expect(row(page, "report.md")).to_be_focused()


def test_a_click_while_the_next_list_loads_keeps_focus_out_of_it(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").focus()
    pattern = f"**/api/workspace/changes?*session_id={OTHER}*"
    release = held(page, pattern)
    with page.expect_request(pattern):
        switch_chat(page, OTHER)  # CHAT's rows go; OTHER's are on their way
    box = page.locator("#transcript").bounding_box()
    page.mouse.click(box["x"] + 8, box["y"] + box["height"] / 2)  # blank space
    assert page.evaluate("() => document.activeElement === document.body")
    release()
    expect(names(page)).to_have_text(["guide.md"])
    assert page.evaluate("() => document.activeElement === document.body")
