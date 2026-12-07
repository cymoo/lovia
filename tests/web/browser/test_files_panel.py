"""The Files panel around the viewer, in a real browser: the panel itself, the
Changes list and its count, the filter, a row's menu, the Files button's
badge, and that a late change list or change map is not drawn over what took
its place. ``test_files_tree.py`` covers Browse (the folder tree) and the
keyboard; ``test_files_viewer.py`` the open file itself.

These drive a real ``lovia web`` with Chromium (one test sends a message to a
stub model), and assert only what a user sees, so they hold across a rewrite
of the panel's code. ``_files_panel_site.py`` says what the workspace holds.
Skipped without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._files_panel_site import (
    ALT,
    BROWSE,
    CHANGES,
    CHAT,
    EMPTY,
    LIST,
    LIVE,
    OTHER,
    OTHERS,
    QUIET,
    REPORT,
    ROWS,
    STAT,
    LateAnswer,
    Site,
    fresh_page,
    names,
    nothing_newer,
    open_panel,
    row,
    serving_site,
    switch_chat,
    write,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
)

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with fresh_page(browser, site) as fresh:
        yield fresh


@pytest.fixture
def wide(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with fresh_page(browser, site, wide=True) as fresh:
        yield fresh


# ---- The panel ----------------------------------------------------------------


def test_the_files_button_opens_and_closes_the_panel_and_it_is_remembered(
    page: Any, site: Site
) -> None:
    load(page, f"{site.url}?session={CHAT}")
    button, panel = page.locator("#files-btn"), page.locator("#files-panel")
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(panel).to_be_hidden()
    button.click()
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(panel).to_be_visible()
    expect(page.locator(CHANGES)).to_have_attribute("aria-selected", "true")
    expect(names(page)).to_have_text(["summary.md", "report.md"])
    load(page, f"{site.url}?session={CHAT}")  # open stays open
    expect(panel).to_be_visible()
    page.click("#files-close")
    expect(panel).to_be_hidden()
    expect(button).to_have_attribute("aria-expanded", "false")
    load(page, f"{site.url}?session={CHAT}")  # closed stays closed
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(panel).to_be_hidden()


def test_the_divider_resizes_the_panel_and_a_double_click_resets_it(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    panel, divider = page.locator("#files-panel"), page.locator("#files-resizer")
    start = panel.bounding_box()["width"]
    divider.focus()
    page.keyboard.press("ArrowLeft")  # the panel sits right: left widens it
    page.keyboard.press("ArrowLeft")
    assert panel.bounding_box()["width"] == start + 48
    page.keyboard.press("ArrowRight")
    assert panel.bounding_box()["width"] == start + 24
    load(page, f"{site.url}?session={CHAT}")  # the width is kept
    assert page.locator("#files-panel").bounding_box()["width"] == start + 24
    page.locator("#files-resizer").dblclick()
    assert page.locator("#files-panel").bounding_box()["width"] == start


def opened_on_its_diff(page: Any, name: str) -> None:
    """A changed file opened from Changes has finished opening: its diff is drawn."""
    expect(page.locator("#files-viewer-name")).to_have_text(name)
    expect(page.locator("#files-diff-toggle")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#files-viewer-body")).not_to_be_empty()


def test_narrow_an_open_file_covers_the_list_and_its_tab_or_escape_leads_back(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    toggle = page.locator("#files-list-toggle")
    row(page, "report.md").click()
    opened_on_its_diff(page, "report.md")
    expect(page.locator(LIST)).to_be_hidden()
    expect(toggle).to_be_hidden()  # no room for the list beside it anyway
    page.click(CHANGES)  # the tab on is also the way back to its list
    expect(page.locator(LIST)).to_be_visible()
    expect(page.locator("#files-viewer")).to_be_hidden()
    row(page, "report.md").click()
    opened_on_its_diff(page, "report.md")
    expect(page.locator(LIST)).to_be_hidden()
    page.keyboard.press("Escape")
    expect(page.locator(LIST)).to_be_visible()
    expect(page.locator("#files-viewer")).to_be_hidden()
    expect(row(page, "report.md")).to_be_visible()


def test_wide_the_list_stays_beside_a_file_until_its_toggle_hides_it(
    wide: Any, site: Site
) -> None:
    page = wide
    open_panel(page, site, CHAT)
    page.locator("#files-resizer").focus()
    for _ in range(14):  # past 720px: room for the list beside a file
        page.keyboard.press("ArrowLeft")
    assert page.locator("#files-panel").bounding_box()["width"] >= 720
    toggle = page.locator("#files-list-toggle")
    expect(toggle).to_be_hidden()  # nothing open: nothing to hide the list for
    row(page, "report.md").click()
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    expect(page.locator(LIST)).to_be_visible()
    expect(toggle).to_be_visible()
    expect(toggle).to_have_attribute("aria-label", "Hide file list")
    toggle.click()
    expect(page.locator(LIST)).to_be_hidden()
    expect(toggle).to_have_attribute("aria-label", "Show file list")
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    load(page, f"{site.url}?session={CHAT}")  # hidden stays hidden
    # Whether report.md comes back after the reload is not asked here: on a
    # slow start it does not (see the PR). The next file opened shows it.
    expect(page.locator("#transcript")).to_contain_text(f"Write ({CHAT})")
    page.click(BROWSE)
    row(page, "README.md").click()
    expect(page.locator("#files-viewer-name")).to_have_text("README.md")
    expect(page.locator(LIST)).to_be_hidden()
    expect(toggle).to_have_attribute("aria-label", "Show file list")
    toggle.click()
    expect(page.locator(LIST)).to_be_visible()
    expect(toggle).to_have_attribute("aria-label", "Hide file list")


def test_each_file_tab_keeps_the_file_it_had_open(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    page.click(BROWSE)
    expect(page.locator("#files-viewer")).to_be_hidden()
    expect(page.locator(BROWSE)).to_have_attribute("aria-selected", "true")
    expect(row(page, "docs")).to_be_visible()
    page.click(CHANGES)
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")
    expect(page.locator(CHANGES)).to_have_attribute("aria-selected", "true")
    expect(page.locator(BROWSE)).to_have_attribute("aria-selected", "false")


# ---- Changes -------------------------------------------------------------------


def test_changes_lists_this_chats_files_newest_first_then_the_others_folded(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    expect(page.locator(f"{LIST} .lv-files-group-label").first).to_have_text(
        "This chat"
    )
    expect(names(page)).to_have_text(["summary.md", "report.md"])
    expect(row(page, "notes/summary.md")).to_contain_text("notes")  # its folder
    expect(row(page, "notes/summary.md")).to_contain_text("New")
    expect(row(page, "report.md").locator(".lv-add")).to_have_text("+2")
    expect(row(page, "report.md").locator(".lv-del")).to_have_text("−1")
    others = page.locator(OTHERS)
    expect(others).to_have_text("Other uncommitted changes · 5")
    expect(others).to_have_attribute("aria-expanded", "false")
    others.click()
    expect(others).to_have_attribute("aria-expanded", "true")
    expect(names(page)).to_have_text(
        [
            "summary.md",
            "report.md",
            "README.md",
            "guide.md",
            "drafts",
            "gone.txt",
            "scratch.txt",
        ]
    )
    expect(row(page, "README.md").locator(".lv-add")).to_have_text("+1")
    expect(row(page, "scratch.txt")).to_contain_text("New")
    expect(row(page, "gone.txt")).to_have_class(re.compile(r"\blv-deleted\b"))
    others.click()
    expect(names(page)).to_have_text(["summary.md", "report.md"])


def test_the_changes_tab_counts_the_lines_this_chat_changed(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    stat = page.locator(STAT)
    expect(stat.locator(".lv-add")).to_have_text("+2")
    expect(stat.locator(".lv-del")).to_have_text("−1")
    page.click(BROWSE)  # off the tab, the count stays
    expect(row(page, "docs")).to_be_visible()
    expect(stat).to_have_text("+2−1")
    switch_chat(page, OTHER)  # its own file's lines, and nothing removed
    expect(stat).to_have_text("+2")
    expect(stat.locator(".lv-del")).to_have_count(0)
    switch_chat(page, QUIET)
    expect(stat).to_have_text("")
    switch_chat(page, CHAT)
    expect(stat).to_have_text("+2−1")
    page.click(CHANGES)
    expect(row(page, "report.md").locator(".lv-add")).to_have_text("+2")
    write(site.ws, "report.md", REPORT + "e\nf\ng\n")
    page.click(BROWSE)  # going to Browse brings the count up to date too
    expect(stat).to_have_text("+5−1")


def test_a_chat_that_wrote_nothing_says_so(page: Any, site: Site) -> None:
    open_panel(page, site, QUIET)
    expect(page.locator(LIST)).to_contain_text("This chat")
    expect(page.locator(LIST)).to_contain_text("No files changed yet")
    expect(page.locator(OTHERS)).to_have_text("Other uncommitted changes · 7")
    switch_chat(page, EMPTY)  # no git: nothing else to list either
    expect(page.locator(LIST)).to_contain_text("No files changed in this chat yet")
    expect(page.locator(ROWS)).to_have_count(0)
    expect(page.locator(OTHERS)).to_have_count(0)


def test_refresh_lists_what_changed_on_disk(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT)
    expect(page.locator(OTHERS)).to_have_text("Other uncommitted changes · 5")
    write(site.ws, "fresh.txt", "fresh\n")
    page.click("#files-refresh")
    expect(page.locator(OTHERS)).to_have_text("Other uncommitted changes · 6")
    page.click(BROWSE)
    expect(row(page, "fresh.txt")).to_be_visible()
    (site.ws / "fresh.txt").unlink()
    page.click("#files-refresh")
    expect(row(page, "fresh.txt")).to_have_count(0)


def test_a_slow_list_says_it_is_loading(page: Any, site: Site) -> None:
    load(page, f"{site.url}?session={CHAT}")
    release = held(page, "**/api/workspace/changes*")
    with page.expect_request("**/api/workspace/changes*"):
        page.click("#files-btn")
    expect(page.locator(LIST)).to_have_text("Loading…")
    release()
    expect(names(page)).to_have_text(["summary.md", "report.md"])


def test_a_list_that_failed_to_load_offers_to_try_again(page: Any, site: Site) -> None:
    load(page, f"{site.url}?session={CHAT}")
    pattern = "**/api/workspace/changes*"
    page.route(
        pattern, lambda route: route.fulfill(status=500, json={"detail": "no disk"})
    )
    page.click("#files-btn")
    again = page.get_by_role("button", name="Try again")
    expect(again).to_be_visible()
    expect(page.locator(ROWS)).to_have_count(0)
    page.unroute(pattern)
    again.click()
    expect(names(page)).to_have_text(["summary.md", "report.md"])
    expect(again).to_have_count(0)


def test_an_untracked_folder_in_changes_opens_in_the_tree(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    page.click(OTHERS)
    row(page, "drafts").click()
    expect(page.locator(BROWSE)).to_have_attribute("aria-selected", "true")
    expect(page.locator(LIST)).to_have_attribute("role", "tree")
    expect(row(page, "drafts")).to_have_attribute("aria-expanded", "true")
    expect(row(page, "drafts/one.txt")).to_have_attribute("aria-level", "2")
    expect(row(page, "drafts/two.txt")).to_be_visible()
    expect(row(page, "drafts")).to_be_focused()


# ---- The filter ----------------------------------------------------------------


def test_the_filter_narrows_the_change_list_and_looks_inside_the_fold(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    page.fill("#files-filter", "SUM")  # any case
    expect(names(page)).to_have_text(["summary.md"])
    page.fill("#files-filter", "scratch")  # folded away, still found
    expect(names(page)).to_have_text(["scratch.txt"])
    expect(page.locator(OTHERS)).to_have_attribute("aria-expanded", "false")
    page.fill("#files-filter", "notes/")  # the folder is part of the path
    expect(names(page)).to_have_text(["summary.md"])
    page.fill("#files-filter", "nothing-like-it")
    expect(page.locator(LIST)).to_have_text("No files match the filter.")
    page.fill("#files-filter", "")
    expect(names(page)).to_have_text(["summary.md", "report.md"])


# ---- A row's menu --------------------------------------------------------------


def menu_items(page: Any) -> Any:
    return page.get_by_role("menu").get_by_role("menuitem")


def test_a_rows_menu_offers_what_fits_the_row(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click(button="right")
    expect(menu_items(page).nth(0)).to_have_text("Attach to chat")
    expect(menu_items(page).nth(1)).to_have_text("Copy path")
    expect(menu_items(page).nth(2)).to_have_text("Download")
    page.keyboard.press("Escape")
    expect(page.get_by_role("menu")).to_have_count(0)
    page.click(OTHERS)
    row(page, "gone.txt").click(button="right")  # deleted: only its path
    expect(menu_items(page)).to_have_text(["Copy path"])
    page.keyboard.press("Escape")
    page.click(BROWSE)
    row(page, "docs").click(button="right")  # a folder: no attach, no download
    expect(menu_items(page).first).to_have_text("Copy path")
    expect(page.get_by_role("menu")).not_to_contain_text("Attach to chat")
    expect(page.get_by_role("menu")).not_to_contain_text("Download")


def test_attach_from_a_rows_menu_puts_the_file_on_the_message(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click(button="right")
    menu_items(page).filter(has_text="Attach to chat").click()
    expect(page.locator("#attach-tray")).to_contain_text("report.md")


# ---- The Files button's badge ----------------------------------------------------


def test_a_file_written_while_the_panel_is_closed_counts_on_the_files_button(
    page: Any, site: Site
) -> None:
    load(page, f"{site.url}?session={LIVE}")
    badge = page.locator("#files-btn .lv-files-badge")
    expect(page.locator("#files-btn")).to_be_visible()
    expect(badge).to_have_count(0)
    transcript = page.locator("#transcript")
    page.fill("#prompt", "Please write live.txt")
    page.click("#send")
    expect(badge).to_have_text("1")  # written while the run streams
    expect(transcript).to_have_attribute("aria-busy", "false")  # and the run is over
    page.click("#files-btn")  # looked at: the count goes
    expect(badge).to_have_count(0)
    expect(names(page)).to_have_text(["live.txt"])
    page.click("#files-close")
    load(page, f"{site.url}?session={LIVE}")  # a replayed write is not news
    # The history is drawn, and what it wrote was counted with it.
    expect(transcript).to_contain_text("Please write live.txt")
    expect(badge).to_have_count(0)
    page.click("#files-btn")
    expect(names(page)).to_have_text(["live.txt"])  # replayed: this chat's file


# ---- Late answers ----------------------------------------------------------------


def test_a_late_change_list_does_not_fill_the_next_chats_folder(
    page: Any, site: Site
) -> None:
    load(page, f"{site.url}?session={CHAT}")
    release = held(page, f"**/api/workspace/changes?*session_id={CHAT}*")
    with page.expect_request("**/api/workspace/changes*"):
        page.click("#files-btn")
    switch_chat(page, ALT)
    expect(names(page)).to_have_text(["report.md"])
    # A newer ALT list (one its history's replay asks for) could otherwise
    # draw over the late one before the test looks.
    with nothing_newer(page, f"**/api/workspace/changes?*session_id={ALT}*"):
        release()
        expect(names(page)).to_have_text(["report.md"])
        expect(page.locator(OTHERS)).to_have_count(0)
        expect(page.locator(STAT)).to_have_text("")
    expect(names(page)).to_have_text(["report.md"])


def test_a_late_change_map_from_before_a_tab_switch_is_dropped(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    expect(page.locator(STAT)).to_have_text("+2−1")
    late = LateAnswer(page, "**/api/workspace/changes?*")
    page.click(BROWSE)  # the change map, asked beside the tree, its answer held
    late.answered()
    write(site.ws, "report.md", REPORT + "e\nf\ng\n")
    page.click(CHANGES)  # its own list, asked after the change
    expect(row(page, "report.md").locator(".lv-add")).to_have_text("+5")
    expect(page.locator(STAT)).to_have_text("+5−1")
    with nothing_newer(page, "**/api/workspace/changes?*"):
        late.release()  # the map from before the change
        expect(page.locator(STAT)).to_have_text("+5−1")
        expect(row(page, "report.md").locator(".lv-add")).to_have_text("+5")


def test_a_late_change_map_of_the_last_folder_is_dropped(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT)
    expect(page.locator(STAT)).to_have_text("+2−1")
    release = held(page, f"**/api/workspace/changes?*session_id={CHAT}*")
    with page.expect_request("**/api/workspace/changes?*"):
        page.click(BROWSE)  # the change map, asked beside the tree, held
    # ALT's own map, whenever it is asked, waits: only the late one can land.
    with nothing_newer(page, f"**/api/workspace/changes?*session_id={ALT}*"):
        switch_chat(page, ALT)  # its report.md is not the one git counted
        expect(names(page)).to_have_text(["docs", "report.md"])
        expect(page.locator("#transcript")).to_contain_text(f"Write ({ALT})")
        release()
        expect(page.locator(STAT)).to_have_text("")
    expect(page.locator(STAT)).to_have_text("")


def test_a_cards_row_opens_its_diff_against_head_from_a_closed_panel(
    page: Any, site: Site
) -> None:
    # No version kept: report.md's change is git's, known only from the
    # change map a closed panel hasn't asked for yet.
    load(page, f"{site.url}?session={CHAT}")
    if page.get_attribute("#files-btn", "aria-expanded") == "true":
        page.click("#files-btn")
    page.locator("#transcript .lv-changed .lv-changed-path").filter(
        has_text="report.md"
    ).click()
    expect(
        page.locator("#files-viewer-body .lv-diff-line.lv-add").first
    ).to_be_visible()
