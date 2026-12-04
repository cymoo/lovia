"""Opening and closing a file in the Files viewer, pinned before the viewer's
rewrite (#638): the newest file asked for is the one shown, whatever answers
late; a read that fails says why; Escape and the keyboard; the open file
across a reload, a chat switch and a folder switch; the assistant writing the
file on screen; a chat card's path that no longer opens.

A real ``lovia web`` with Chromium (one test sends a message to the stub
model); ``_files_panel_site.py`` says what the workspace holds. Asserts only
what a user sees. Skipped without ``playwright``.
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
    LIST,
    LIVE,
    OTHER,
    Site,
    fresh_page,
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

VIEWER, NAME, BODY = "#files-viewer", "#files-viewer-name", "#files-viewer-body"
ACTIVE = re.compile(r"\blv-active\b")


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


def widen(page: Any) -> None:
    """Drag the panel past 720px with the keyboard: the list stays beside a file."""
    page.locator("#files-resizer").focus()
    for _ in range(14):
        page.keyboard.press("ArrowLeft")
    expect(page.locator("#files-panel")).to_have_class(re.compile(r"\blv-files-wide\b"))


def versions_out(page: Any) -> Any:
    """The chat's versions asked for anew and held: a file opened now waits
    on them. Returns their release."""
    with page.expect_request("**/api/originals?*"):
        release = held(page, "**/api/originals?*")
        page.click("#files-refresh")
    return release


# ---- The newest asked for -----------------------------------------------------------


def test_the_last_file_asked_for_is_the_one_shown(wide: Any, site: Site) -> None:
    page = wide
    open_panel(page, site, CHAT)
    widen(page)
    release = versions_out(page)
    row(page, "report.md").click()
    expect(page.locator(NAME)).to_have_text("report.md")  # named at once
    row(page, "notes/summary.md").click()  # before report.md's versions came
    expect(page.locator(NAME)).to_have_text("summary.md")
    release()
    expect(page.locator(NAME)).to_have_text("summary.md")
    expect(page.locator(BODY)).to_contain_text("summary")
    expect(page.locator(BODY)).not_to_contain_text("B")
    expect(row(page, "notes/summary.md")).to_have_class(ACTIVE)
    expect(row(page, "report.md")).not_to_have_class(ACTIVE)


def test_a_late_read_is_not_drawn_over_the_next_file(wide: Any, site: Site) -> None:
    page = wide
    open_panel(page, site, CHAT, BROWSE)
    widen(page)
    pattern = "**/api/workspace/file?*path=README.md*"
    release = held(page, pattern)
    with page.expect_request(pattern):
        row(page, "README.md").click()
    row(page, "scratch.txt").click()
    expect(page.locator(BODY)).to_have_text("scratch\n")
    release()
    expect(page.locator(NAME)).to_have_text("scratch.txt")
    expect(page.locator(BODY)).to_have_text("scratch\n")


def test_a_read_that_fails_says_why(page: Any, site: Site) -> None:
    pattern = "**/api/workspace/file?*path=README.md*"
    page.route(
        pattern, lambda route: route.fulfill(status=500, json={"detail": "disk gone"})
    )
    open_panel(page, site, CHAT, BROWSE)
    row(page, "README.md").click()
    expect(page.locator(f"{BODY} .lv-files-note")).to_have_text("disk gone")
    expect(page.locator("#files-copy")).to_be_hidden()
    page.unroute(pattern)
    # The workspace's boundary is said as such, not as the server's words.
    page.route(
        pattern,
        lambda route: route.fulfill(status=403, json={"detail": "path not readable"}),
    )
    page.click("#files-viewer-back")
    row(page, "README.md").click()
    expect(page.locator(f"{BODY} .lv-files-note")).to_have_text(
        "The Files panel only shows workspace files — this one is outside the "
        "workspace, or hidden by its rules."
    )


# ---- Escape and the keyboard --------------------------------------------------------


def test_escape_closes_a_menu_before_the_file(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    expect(page.locator(NAME)).to_have_text("report.md")
    page.click("#files-more")
    expect(page.get_by_role("menu")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("menu")).to_have_count(0)
    expect(page.locator(VIEWER)).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator(VIEWER)).to_be_hidden()
    expect(page.locator(LIST)).to_be_visible()


def test_escape_with_no_file_open_leaves_the_panel(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT)
    page.keyboard.press("Escape")
    expect(page.locator("#files-panel")).to_be_visible()
    expect(page.locator("#files-btn")).to_have_attribute("aria-expanded", "true")


def test_wide_enter_opens_a_file_and_the_keyboard_stays_on_its_row(
    wide: Any, site: Site
) -> None:
    page = wide
    open_panel(page, site, CHAT)
    widen(page)
    page.locator("#files-filter").focus()
    page.keyboard.press("Tab")
    expect(row(page, "notes/summary.md")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(NAME)).to_have_text("summary.md")
    expect(row(page, "notes/summary.md")).to_be_focused()  # the list is still there
    page.keyboard.press("ArrowDown")
    expect(row(page, "report.md")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(NAME)).to_have_text("report.md")


def test_wide_close_puts_the_keyboard_back_on_the_files_row(
    wide: Any, site: Site
) -> None:
    page = wide
    open_panel(page, site, CHAT)
    widen(page)
    row(page, "report.md").click()
    expect(page.locator(NAME)).to_have_text("report.md")
    expect(page.locator("#files-viewer-back")).to_be_hidden()  # wide: × instead
    close = page.locator("#files-viewer-close")
    expect(close).to_have_attribute("aria-label", "Close file")
    close.click()
    expect(page.locator(VIEWER)).to_be_hidden()
    expect(row(page, "report.md")).to_be_focused()
    expect(row(page, "report.md")).not_to_have_class(ACTIVE)


def test_the_viewer_is_a_region_named_for_screen_readers(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    viewer = page.get_by_role("region", name="File preview")
    expect(viewer).to_be_visible()
    expect(viewer.get_by_role("button", name="Back to list")).to_be_visible()


# ---- Across a reload --------------------------------------------------------------


def test_a_reload_brings_the_file_back_on_the_tab_it_was_open_on(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    expect(page.locator(NAME)).to_have_text("report.md")
    page.click(BROWSE)  # report.md waits on Changes
    expect(row(page, "README.md")).to_be_visible()
    load(page, f"{site.url}?session={CHAT}")
    expect(page.locator(BROWSE)).to_have_attribute("aria-selected", "true")
    expect(row(page, "README.md")).to_be_visible()
    expect(page.locator(VIEWER)).to_be_hidden()
    page.click(CHANGES)
    expect(page.locator(NAME)).to_have_text("report.md")


def test_a_file_the_user_closed_does_not_come_back_after_a_reload(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    expect(page.locator(NAME)).to_have_text("report.md")
    page.keyboard.press("Escape")
    expect(page.locator(VIEWER)).to_be_hidden()
    with page.expect_response("**/api/workspace/changes*"):
        load(page, f"{site.url}?session={CHAT}")
    expect(row(page, "report.md")).to_be_visible()
    expect(page.locator("#transcript")).to_contain_text(f"Write ({CHAT})")
    expect(page.locator(VIEWER)).to_be_hidden()


def test_a_file_gone_since_does_not_come_back_or_later(page: Any, site: Site) -> None:
    write(site.ws, "fresh.txt", "fresh\n")
    open_panel(page, site, CHAT, BROWSE)
    row(page, "fresh.txt").click()
    expect(page.locator(BODY)).to_have_text("fresh\n")
    (site.ws / "fresh.txt").unlink()
    still_there = "**/api/workspace/file?*path=fresh.txt*"
    with page.expect_response(still_there):
        load(page, f"{site.url}?session={CHAT}")
    expect(row(page, "README.md")).to_be_visible()
    expect(page.locator(VIEWER)).to_be_hidden()
    write(site.ws, "fresh.txt", "fresh\n")  # back, but forgotten meanwhile
    with page.expect_response("**/api/workspace/files*"):
        load(page, f"{site.url}?session={CHAT}")
    expect(page.locator("#transcript")).to_contain_text(f"Write ({CHAT})")
    expect(row(page, "fresh.txt")).to_be_visible()
    expect(page.locator(VIEWER)).to_be_hidden()


# ---- Chats and folders --------------------------------------------------------------


def test_a_chat_in_the_same_folder_keeps_the_open_file(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "README.md").click()
    expect(page.locator(BODY)).to_contain_text("more")
    switch_chat(page, OTHER)
    expect(page.locator("#transcript")).to_contain_text(f"Write ({OTHER})")
    expect(page.locator(NAME)).to_have_text("README.md")
    expect(page.locator(BODY)).to_contain_text("more")


def test_another_folder_closes_the_file_and_its_own_brings_it_back(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "README.md").click()
    expect(page.locator(NAME)).to_have_text("README.md")
    switch_chat(page, ALT)  # another folder: another tree
    expect(row(page, "report.md")).to_be_visible()
    expect(page.locator(VIEWER)).to_be_hidden()
    switch_chat(page, CHAT)  # the folder the file was opened in
    expect(page.locator(NAME)).to_have_text("README.md")
    expect(page.locator(BODY)).to_contain_text("more")


# ---- What changes the file on screen ------------------------------------------------


def test_the_assistant_writing_the_open_file_draws_it_again(
    page: Any, site: Site
) -> None:
    write(site.alt, "live.txt", "before\n")
    open_panel(page, site, LIVE, BROWSE)
    row(page, "live.txt").click()
    expect(page.locator(BODY)).to_have_text("before\n")
    page.fill("#prompt", "Please write live.txt")
    page.click("#send")
    expect(page.locator(BODY)).to_have_text("live\n")
    expect(page.locator(NAME)).to_have_text("live.txt")


def test_a_cards_path_to_a_file_gone_says_it_could_not_open(
    page: Any, site: Site
) -> None:
    summary = site.ws / "notes" / "summary.md"
    summary.unlink()
    try:
        load(page, f"{site.url}?session={CHAT}")
        card = page.locator("#transcript .lv-changed .lv-changed-path")
        card.filter(has_text="summary.md").click()
        expect(page.locator(".lv-toast-error")).to_contain_text(
            "Couldn’t open that file in the panel"
        )
        expect(page.locator(NAME)).to_have_text("summary.md")
        expect(page.locator(f"{BODY} .lv-files-note")).to_be_visible()
        card.filter(has_text="report.md").click()  # one that is there
        expect(page.locator(NAME)).to_have_text("report.md")
        expect(page.locator(".lv-toast-error")).to_have_count(1)
    finally:
        write(site.ws, "notes/summary.md", "summary\n", 1_700_000_100)
