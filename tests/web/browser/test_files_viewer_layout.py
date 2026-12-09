"""Where the Files viewer sits, pinned before its rewrite (#638): narrow, an
open file covers the list; wide, the list stays beside it unless hidden; a
drag of the panel moves between the two with a file open; the list's scroll
is kept for its return; each tab keeps its own file as it was shown; the
panel closed and opened, or on a phone.

A real ``lovia web`` with Chromium; ``_files_panel_site.py`` says what the
workspace holds. Asserts only what a user sees. Skipped without
``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._files_panel_site import (
    BROWSE,
    CHANGES,
    CHAT,
    LIST,
    Site,
    fresh_page,
    open_panel,
    row,
    serving_site,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
    more_action,
)

pytestmark = pytest.mark.browser

VIEWER, NAME, BODY = "#files-viewer", "#files-viewer-name", "#files-viewer-body"
PANEL, TOGGLE = "#files-panel", "#files-list-toggle"
WIDE = re.compile(r"\blv-files-wide\b")
ROOMY = re.compile(r"\blv-files-roomy\b")
PRESSED = "#files-diff-toggle"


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
    expect(page.locator(PANEL)).to_have_class(WIDE)


def scroll_list_to(page: Any, top: int) -> int:
    """Scroll the list; returns where it went (the browser may clamp)."""
    return int(
        page.evaluate(
            "top => { const l = document.getElementById('files-list');"
            " l.scrollTop = top; return l.scrollTop; }",
            top,
        )
    )


def list_scroll(page: Any) -> int:
    return int(page.evaluate("() => document.getElementById('files-list').scrollTop"))


# ---- Wide -------------------------------------------------------------------------


def test_wide_a_tab_click_keeps_the_file_and_escape_closes_it(
    wide: Any, site: Site
) -> None:
    page = wide
    open_panel(page, site, CHAT)
    widen(page)
    row(page, "report.md").click()
    expect(page.locator(NAME)).to_have_text("report.md")
    page.click(CHANGES)  # the tab on: no list to go back to, it is in view
    expect(page.locator(NAME)).to_have_text("report.md")
    expect(page.locator(LIST)).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator(VIEWER)).to_be_hidden()
    expect(page.locator(LIST)).to_be_visible()


def test_wide_with_the_list_hidden_a_tab_leads_back_to_it(
    wide: Any, site: Site
) -> None:
    page = wide
    open_panel(page, site, CHAT)
    widen(page)
    row(page, "report.md").click()
    page.click(TOGGLE)
    expect(page.locator(LIST)).to_be_hidden()
    expect(page.locator(PANEL)).to_have_class(ROOMY)
    expect(page.locator(PANEL)).not_to_have_class(WIDE)  # works as a narrow one
    page.click(CHANGES)
    expect(page.locator(VIEWER)).to_be_hidden()
    expect(page.locator(LIST)).to_be_visible()
    expect(page.locator(TOGGLE)).to_be_hidden()  # nothing open to hide it for


def test_a_drag_with_a_file_open_moves_the_list_beside_it_and_back(
    wide: Any, site: Site
) -> None:
    page = wide
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    expect(page.locator(NAME)).to_have_text("report.md")
    expect(page.locator(LIST)).to_be_hidden()  # narrow: covered
    widen(page)
    expect(page.locator(LIST)).to_be_visible()
    expect(page.locator(NAME)).to_have_text("report.md")
    expect(row(page, "report.md")).to_have_class(re.compile(r"\blv-active\b"))
    page.locator("#files-resizer").dblclick()  # back to the default width
    expect(page.locator(PANEL)).not_to_have_class(ROOMY)
    expect(page.locator(LIST)).to_be_hidden()
    expect(page.locator(NAME)).to_have_text("report.md")
    page.click("#files-viewer-back")
    expect(page.locator(LIST)).to_be_visible()


def test_show_in_folder_tree_wide_takes_the_file_along(wide: Any, site: Site) -> None:
    page = wide
    open_panel(page, site, CHAT)
    widen(page)
    row(page, "notes/summary.md").click()
    expect(page.locator(NAME)).to_have_text("summary.md")
    page.click("#files-more")
    page.get_by_role("menu").get_by_role("menuitem", name="Show in folder tree").click()
    expect(page.locator(BROWSE)).to_have_attribute("aria-selected", "true")
    expect(row(page, "notes/summary.md")).to_be_visible()
    expect(row(page, "notes")).to_have_attribute("aria-expanded", "true")
    expect(page.locator(NAME)).to_have_text("summary.md")  # still open beside it
    page.click(CHANGES)  # it went along: nothing waits on Changes
    expect(page.locator(VIEWER)).to_be_hidden()
    page.click(BROWSE)
    expect(page.locator(NAME)).to_have_text("summary.md")


# ---- The list's scroll -----------------------------------------------------------


def test_narrow_the_lists_scroll_is_kept_under_a_file(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "many").click()
    expect(row(page, "many/f199.txt")).to_be_attached()
    top = scroll_list_to(page, 10_000)
    assert top > 0
    row(page, "many/f199.txt").click()
    expect(page.locator(BODY)).to_have_text("199\n")
    page.click("#files-viewer-back")
    expect(page.locator(LIST)).to_be_visible()
    assert list_scroll(page) == top
    row(page, "many/f198.txt").click()
    page.keyboard.press("Escape")  # the same way back
    expect(page.locator(LIST)).to_be_visible()
    assert list_scroll(page) == top


def test_wide_hiding_and_showing_the_list_keeps_its_scroll(
    wide: Any, site: Site
) -> None:
    page = wide
    open_panel(page, site, CHAT, BROWSE)
    widen(page)
    row(page, "many").click()
    expect(row(page, "many/f199.txt")).to_be_attached()
    row(page, "many/f199.txt").click()
    expect(page.locator(BODY)).to_have_text("199\n")
    top = scroll_list_to(page, 3_000)
    assert top > 0
    page.click(TOGGLE)
    expect(page.locator(LIST)).to_be_hidden()
    page.click(TOGGLE)
    expect(page.locator(LIST)).to_be_visible()
    assert list_scroll(page) == top


# ---- Each tab's own file ---------------------------------------------------------


def test_each_tab_keeps_its_file_as_it_was_shown(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click()  # from Changes: its diff
    expect(page.locator(PRESSED)).to_have_attribute("aria-pressed", "true")
    more_action(page, "Show the whole file")
    expect(page.locator(PRESSED)).to_have_attribute("aria-pressed", "false")
    page.click(BROWSE)
    row(page, "README.md").click()
    expect(page.locator(f"{BODY} h1")).to_have_text("Project")
    page.click("#files-more")
    page.locator(".lv-popup-menu").get_by_text("Show source").click()
    expect(page.locator(BODY)).to_contain_text("# Project")
    page.click(CHANGES)
    expect(page.locator(NAME)).to_have_text("report.md")
    expect(page.locator(PRESSED)).to_have_attribute("aria-pressed", "false")
    expect(page.locator(f"{BODY} .lv-diff-line")).to_have_count(0)
    expect(page.locator(BODY)).to_contain_text("B")
    page.click(BROWSE)
    expect(page.locator(NAME)).to_have_text("README.md")
    expect(page.locator(f"{BODY} h1")).to_have_count(0)  # still its source
    expect(page.locator(BODY)).to_contain_text("# Project")


def test_a_tab_its_file_was_closed_on_comes_back_empty(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    expect(page.locator(NAME)).to_have_text("report.md")
    page.keyboard.press("Escape")
    page.click(BROWSE)
    expect(row(page, "README.md")).to_be_visible()
    page.click(CHANGES)
    expect(page.locator(VIEWER)).to_be_hidden()
    expect(row(page, "report.md")).to_be_visible()


# ---- The panel closed, and on a phone ----------------------------------------------


def test_the_panel_closed_and_opened_again_shows_the_same_file(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    expect(page.locator(NAME)).to_have_text("report.md")
    page.click("#files-close")
    expect(page.locator(PANEL)).to_be_hidden()
    page.click("#files-btn")
    expect(page.locator(NAME)).to_have_text("report.md")
    expect(page.locator(f"{BODY} .lv-diff-line").first).to_be_visible()


@pytest.fixture
def phone(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    site.reset()
    context = browser.new_context(
        viewport={"width": 700, "height": 900}, locale="en-US"
    )
    context.set_default_timeout(5000)
    try:
        yield context.new_page()
    finally:
        context.close()


def test_on_a_phone_escape_leaves_the_file_then_closes_the_panel(
    phone: Any, site: Site
) -> None:
    page = phone
    open_panel(page, site, CHAT)
    row(page, "report.md").click()
    expect(page.locator(NAME)).to_have_text("report.md")
    page.keyboard.press("Escape")
    expect(page.locator(VIEWER)).to_be_hidden()
    expect(page.locator(LIST)).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator(PANEL)).to_be_hidden()
    expect(page.locator("#files-btn")).to_have_attribute("aria-expanded", "false")


def test_on_a_phone_the_panel_does_not_open_by_itself(phone: Any, site: Site) -> None:
    page = phone
    open_panel(page, site, CHAT)  # remembered open, as on a desktop
    load(page, f"{site.url}?session={CHAT}")
    expect(page.locator("#transcript")).to_contain_text(f"Write ({CHAT})")
    expect(page.locator(PANEL)).to_be_hidden()
    expect(page.locator("#files-btn")).to_have_attribute("aria-expanded", "false")
