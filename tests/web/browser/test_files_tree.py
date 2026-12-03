"""The Files panel's Browse tab in a real browser: the folder tree (a folder
opened and folded in place, a chain of lone folders as one row, a long folder
in pages, what is open kept across a reload, a file shown in the tree), its
filter, the list's keyboard, and that a late folder listing is not drawn over
what took its place. ``test_files_panel.py`` covers the rest of the panel.

These drive a real ``lovia web`` with Chromium, and assert only what a user
sees, so they hold across a rewrite of the panel's code.
``_files_panel_site.py`` says what the workspace holds. Skipped without
``playwright`` (``_harness.py`` says what runs where).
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
    DOCS_OPEN,
    LIST,
    OTHERS,
    ROOT,
    ROWS,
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


# ---- The tree ------------------------------------------------------------------


def test_browse_shows_the_root_as_a_tree_marking_this_chats_files(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    expect(page.locator(BROWSE)).to_have_attribute("aria-selected", "true")
    expect(page.locator(CHANGES)).to_have_attribute("aria-selected", "false")
    expect(page.locator(LIST)).to_have_attribute("role", "tree")
    expect(names(page)).to_have_text(ROOT)
    expect(page.locator(f"{ROWS}[aria-level='1']")).to_have_count(len(ROOT))
    expect(row(page, "docs")).to_have_attribute("aria-expanded", "false")
    expect(row(page, "README.md")).not_to_have_attribute(
        "aria-expanded", re.compile("")
    )
    touched = re.compile(r"\blv-touched\b")  # the dot on what this chat wrote
    expect(row(page, "report.md")).to_have_class(touched)
    expect(row(page, "README.md")).not_to_have_class(touched)
    filter_box = page.locator("#files-filter")
    expect(filter_box).to_have_attribute("placeholder", "Filter open folders…")
    page.click(CHANGES)
    expect(page.locator(LIST)).not_to_have_attribute("role", "tree")
    expect(filter_box).to_have_attribute("placeholder", "Filter files…")


def test_a_folder_opens_and_folds_in_place(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    docs = row(page, "docs")
    docs.click()
    expect(docs).to_have_attribute("aria-expanded", "true")
    expect(names(page)).to_have_text(DOCS_OPEN)
    expect(row(page, "docs/api.md")).to_have_attribute("aria-level", "2")
    docs.click()
    expect(docs).to_have_attribute("aria-expanded", "false")
    expect(names(page)).to_have_text(ROOT)
    row(page, "empty").click()
    expect(page.locator(LIST)).to_contain_text("Empty directory.")


def test_a_chain_of_lone_folders_is_one_row(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "src").click()
    chain = page.locator(f'{ROWS}[data-head="src"]')
    expect(chain).to_have_attribute("aria-expanded", "true")
    expect(chain.locator(".lv-file-row-name")).to_have_text("src/app/core")
    expect(row(page, "src/app/core/main.py")).to_have_attribute("aria-level", "2")
    chain.click()  # the chain folds as the one row it is
    expect(chain).to_have_attribute("aria-expanded", "false")
    expect(row(page, "src/app/core/main.py")).to_have_count(0)
    chain.click()
    expect(row(page, "src/app/core/main.py")).to_be_visible()


def test_a_long_folder_shows_a_page_then_more(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "many").click()
    more = page.get_by_role("button", name="Show more · 5 left")
    expect(more).to_be_visible()
    expect(page.locator(f"{ROWS}[aria-level='2']")).to_have_count(200)
    more.click()
    expect(page.locator(f"{ROWS}[aria-level='2']")).to_have_count(205)
    expect(more).to_have_count(0)


def test_the_open_folders_are_kept_across_a_reload_and_collapse_all_folds_them(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    collapse = page.locator("#files-collapse")
    expect(collapse).to_be_hidden()  # nothing open
    row(page, "docs").click()
    row(page, "src").click()
    expect(row(page, "src/app/core/main.py")).to_be_visible()
    expect(collapse).to_be_visible()
    load(page, f"{site.url}?session={CHAT}")
    page.click(BROWSE)
    expect(row(page, "docs/guide.md")).to_be_visible()
    expect(row(page, "src/app/core/main.py")).to_be_visible()
    collapse.click()
    known = [
        n if n != "src" else "src/app/core" for n in ROOT
    ]  # as far as it is listed
    expect(names(page)).to_have_text(known)
    expect(page.locator(f"{ROWS}[aria-expanded='true']")).to_have_count(0)
    expect(collapse).to_be_hidden()
    load(page, f"{site.url}?session={CHAT}")
    page.click(BROWSE)
    expect(names(page)).to_have_text(ROOT)


def test_show_in_folder_tree_opens_the_folders_above_the_file(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    row(page, "notes/summary.md").click()
    expect(page.locator("#files-viewer-name")).to_have_text("summary.md")
    page.click("#files-more")
    page.get_by_role("menu").get_by_role("menuitem", name="Show in folder tree").click()
    expect(page.locator(BROWSE)).to_have_attribute("aria-selected", "true")
    expect(row(page, "notes")).to_have_attribute("aria-expanded", "true")
    expect(row(page, "notes/summary.md")).to_be_in_viewport()
    expect(
        page.locator("#files-viewer")
    ).to_be_hidden()  # narrow: the tree, not the file
    page.locator("#files-filter").focus()
    page.keyboard.press("Tab")  # the list's tab stop is the row shown
    expect(row(page, "notes/summary.md")).to_be_focused()


def test_the_tree_follows_the_chat_to_its_folder(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "docs").click()
    expect(row(page, "docs/guide.md")).to_be_visible()
    page.fill("#files-filter", "guide")
    switch_chat(page, ALT)
    expect(names(page)).to_have_text(["docs", "report.md"])
    expect(row(page, "docs")).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#files-filter")).to_have_value("")
    row(page, "docs").click()
    expect(names(page)).to_have_text(["docs", "only-alt.md", "report.md"])


def test_the_filter_in_browse_searches_only_the_open_folders(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "docs").click()
    expect(row(page, "docs/guide.md")).to_be_visible()
    page.fill("#files-filter", "guide")
    expect(names(page)).to_have_text(
        ["docs", "guide.md"]
    )  # the folder above a hit stays
    page.fill("#files-filter", "main")  # src is closed: not searched
    expect(page.locator(LIST)).to_have_text("No files match the filter.")
    page.fill("#files-filter", "")
    expect(names(page)).to_have_text(DOCS_OPEN)


# ---- The keyboard ----------------------------------------------------------------


def test_the_list_is_one_tab_stop_and_the_arrows_move_inside_it(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    page.click(OTHERS)
    page.locator("#files-filter").focus()
    page.keyboard.press("Tab")
    expect(row(page, "notes/summary.md")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(row(page, "report.md")).to_be_focused()
    page.keyboard.press("End")
    expect(row(page, "scratch.txt")).to_be_focused()
    page.keyboard.press("ArrowDown")  # the last row stays
    expect(row(page, "scratch.txt")).to_be_focused()
    page.keyboard.press("Home")
    expect(row(page, "notes/summary.md")).to_be_focused()
    page.keyboard.press("Tab")  # the fold's own button, not the next row
    expect(page.locator(OTHERS)).to_be_focused()
    page.keyboard.press("Tab")  # and out: none of the rows visited is a stop
    in_list = (
        "() => document.getElementById('files-list').contains(document.activeElement)"
    )
    assert not page.evaluate(in_list)
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Shift+Tab")  # back in, on the row it left
    expect(row(page, "notes/summary.md")).to_be_focused()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    expect(page.locator("#files-viewer-name")).to_have_text("report.md")


def test_the_arrows_open_fold_and_walk_the_tree(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    docs = row(page, "docs")
    page.locator("#files-filter").focus()
    page.keyboard.press("Tab")
    expect(docs).to_be_focused()
    page.keyboard.press("ArrowRight")  # opens
    expect(docs).to_have_attribute("aria-expanded", "true")
    expect(row(page, "docs/api.md")).to_be_visible()
    expect(docs).to_be_focused()
    page.keyboard.press("ArrowRight")  # steps in
    expect(row(page, "docs/api.md")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(row(page, "docs/guide.md")).to_be_focused()
    page.keyboard.press("ArrowLeft")  # steps up to its folder
    expect(docs).to_be_focused()
    page.keyboard.press("ArrowLeft")  # folds
    expect(docs).to_have_attribute("aria-expanded", "false")
    expect(docs).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(row(page, "drafts")).to_be_focused()
    page.keyboard.press("End")
    expect(row(page, "scratch.txt")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#files-viewer-name")).to_have_text("scratch.txt")


# ---- Late answers ----------------------------------------------------------------


def test_a_late_listing_from_before_a_tab_switch_is_dropped(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)
    late = LateAnswer(page, "**/api/workspace/files?*")
    page.click(BROWSE)  # the root's listing, its answer held
    late.answered()
    page.click(CHANGES)
    expect(names(page)).to_have_text(["summary.md", "report.md"])
    write(site.ws, "fresh.txt", "fresh\n")
    page.click(BROWSE)  # listed anew: the new file is there
    expect(row(page, "fresh.txt")).to_be_visible()
    with nothing_newer(page, "**/api/workspace/files?*"):
        late.release()  # the first listing, from before the file
        expect(row(page, "fresh.txt")).to_be_visible()


def test_a_folder_folded_while_its_listing_loads_stays_folded(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    release = held(page, "**/api/workspace/files?*path=docs*")
    docs = row(page, "docs")
    with page.expect_request("**/api/workspace/files?*path=docs*"):
        docs.click()
    expect(docs).to_have_attribute("aria-expanded", "true")
    expect(page.locator(LIST)).to_contain_text("Loading…")  # once the wait is felt
    docs.click()
    expect(docs).to_have_attribute("aria-expanded", "false")
    expect(page.locator(LIST)).not_to_contain_text("Loading…")
    release()
    expect(docs).to_have_attribute("aria-expanded", "false")
    expect(names(page)).to_have_text(ROOT)
    docs.click()  # and opens from what came
    expect(names(page)).to_have_text(DOCS_OPEN)


def test_a_folder_listing_of_the_last_folder_is_not_kept_for_this_one(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    release = held(page, f"**/api/workspace/files?*path=docs*session={CHAT}*")
    with page.expect_request("**/api/workspace/files?*path=docs*"):
        row(page, "docs").click()
    switch_chat(page, ALT)  # a docs/ of its own
    expect(names(page)).to_have_text(["docs", "report.md"])
    row(page, "docs").click()
    expect(names(page)).to_have_text(["docs", "only-alt.md", "report.md"])
    with nothing_newer(page, f"**/api/workspace/files?*session={ALT}*"):
        release()  # the last folder's docs/
        expect(names(page)).to_have_text(["docs", "only-alt.md", "report.md"])
    row(page, "docs").click()
    row(page, "docs").click()  # opened again, from what it holds
    expect(names(page)).to_have_text(["docs", "only-alt.md", "report.md"])


def test_a_folder_opening_while_the_tab_is_left_is_open_on_return(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    release = held(page, "**/api/workspace/files?*path=docs*")
    with page.expect_request("**/api/workspace/files?*path=docs*"):
        row(page, "docs").click()
    page.click(CHANGES)
    expect(names(page)).to_have_text(["summary.md", "report.md"])
    release()
    expect(names(page)).to_have_text(["summary.md", "report.md"])  # not the tree
    page.click(BROWSE)
    expect(row(page, "docs")).to_have_attribute("aria-expanded", "true")
    expect(names(page)).to_have_text(DOCS_OPEN)
