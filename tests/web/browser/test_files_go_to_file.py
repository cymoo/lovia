"""Go to file (#385) in a real browser: the Files tab's filter, typed in,
searches every file in the workspace — not only the open folders, dotfiles
the tree shows too — ranked as the composer's ``@`` menu ranks them; the
arrows, Enter, Esc, a click and the row menu on a result, and the keys back on
the results after leaving a file; ⌘P (Ctrl+P off macOS) from anywhere, never
the browser's print dialog; the footer's counts; a list asked for again on
Refresh, after a run and on coming back from Background (never while away);
and a late list of the folder just left, dropped. The Changes tab's filter
stays a substring of its own list.

These drive a real ``lovia web`` with Chromium and assert only what a user
sees. ``_files_panel_site.py`` says what the workspace holds. Skipped without
``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import json
import re
import shutil
from typing import Any, Iterator

import pytest

from ._files_panel_site import (
    ALT,
    BROWSE,
    CHAT,
    LIST,
    LIVE,
    ROOT,
    ROWS,
    LateAnswer,
    Site,
    fresh_page,
    names,
    open_panel,
    row,
    serving_site,
    switch_chat,
    write,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
)

pytestmark = pytest.mark.browser

FILTER, GO = "#files-filter", "#files-go"
OPTIONS = f"{GO} [role=option]"
FOOT = f"{LIST} .lv-files-go-foot"
NAME = "#files-viewer-name"
PATHS = "**/api/workspace/paths?*"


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


def found(page: Any) -> Any:
    """Each result's name, top to bottom."""
    return page.locator(f"{OPTIONS} .lv-file-row-name")


def folders(page: Any) -> Any:
    """Each result's folder, top to bottom."""
    return page.locator(f"{OPTIONS} .lv-file-row-dir")


def option(page: Any, i: int) -> Any:
    return page.locator(f"#files-go-{i}")


def mod(page: Any) -> str:
    """The page's own pick of ⌘ or Ctrl."""
    return str(page.evaluate("/mac/i.test(navigator.platform) ? 'Meta' : 'Control'"))


def watch_p(page: Any) -> None:
    """Record whether the page took the last P keydown from the browser."""
    page.evaluate(
        """() => {
            window.__goTaken = null;
            window.addEventListener('keydown', (e) => {
                if (e.key.toLowerCase() === 'p') window.__goTaken = e.defaultPrevented;
            });
        }"""
    )


# ---- Searching ----------------------------------------------------------------


def test_typing_searches_every_file_not_only_the_open_folders(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    expect(row(page, "src")).to_have_attribute("aria-expanded", "false")  # closed
    key = "⌘P" if mod(page) == "Meta" else "Ctrl+P"
    expect(page.locator(FILTER)).to_have_attribute(
        "placeholder", f"Go to file… ({key})"
    )
    page.fill(FILTER, "main")
    expect(found(page)).to_have_text(["main.py"])
    expect(folders(page)).to_have_text(["src/app/core"])
    expect(page.locator(GO)).to_have_attribute("role", "listbox")
    expect(page.locator(LIST)).not_to_have_attribute("role", "tree")
    expect(page.locator(FOOT)).to_have_text("1 match")
    page.fill(FILTER, "")  # empty: the tree, as it was
    expect(names(page)).to_have_text(ROOT)
    expect(page.locator(LIST)).to_have_attribute("role", "tree")
    expect(page.locator(GO)).to_have_count(0)


def test_results_rank_names_first_and_mark_what_matched(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    page.fill(FILTER, "re")
    # Names starting with it (shorter, then by path), a path holding it, then
    # one holding its letters in order.
    expect(found(page)).to_have_text(["README.md", "report.md", "main.py", "one.txt"])
    expect(folders(page)).to_have_text(["", "", "src/app/core", "drafts"])
    expect(option(page, 0).locator("mark")).to_have_text(["RE"])
    expect(option(page, 2).locator("mark")).to_have_text(["re"])  # in "core"
    expect(option(page, 3).locator("mark")).to_have_text(["e", "r"])  # onE, dRafts
    expect(page.locator(FOOT)).to_have_text("4 matches")
    page.fill(FILTER, "md")  # names holding it: the shorter path first
    expect(found(page)).to_have_text(
        ["README.md", "report.md", "api.md", "guide.md", "summary.md"]
    )
    page.fill(FILTER, "f1")  # past the cap: the footer counts them all
    expect(page.locator(OPTIONS)).to_have_count(50)
    expect(found(page).first).to_have_text("f100.txt")
    expect(page.locator(FOOT)).to_have_text("50 of 120 matches")
    page.fill(FILTER, "nothing-like-it")
    expect(page.locator(LIST)).to_have_text("No files match the filter.")


def test_the_list_is_asked_for_once_while_typing(page: Any, site: Site) -> None:
    asked: list[str] = []
    page.on(
        "request",
        lambda r: asked.append(r.url) if "/api/workspace/paths" in r.url else None,
    )
    open_panel(page, site, CHAT, BROWSE)
    page.locator(FILTER).press_sequentially("gui")
    expect(found(page)).to_have_text(["guide.md"])
    page.locator(FILTER).press_sequentially("de")
    expect(found(page)).to_have_text(["guide.md"])
    assert len(asked) == 1, asked


def test_a_late_list_of_the_folder_just_left_is_dropped(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    late = LateAnswer(page, PATHS)
    page.fill(FILTER, "md")
    expect(page.locator(LIST)).to_have_text("Searching…")
    late.answered()
    switch_chat(page, ALT)  # another folder: the filter goes, as it always has
    expect(page.locator(FILTER)).to_have_value("")
    expect(names(page)).to_have_text(["docs", "report.md"])
    page.fill(FILTER, "md")
    expect(found(page)).to_have_text(["report.md", "only-alt.md"])
    late.release()  # the first folder's list, at last
    expect(found(page)).to_have_text(["report.md", "only-alt.md"])
    expect(page.locator(FOOT)).to_have_text("2 matches")


def test_a_cut_list_says_only_part_of_the_workspace_was_searched(
    page: Any, site: Site
) -> None:
    # What a cut list holds is under the cap (directories count toward it):
    # a number would mislead, so none is shown.
    paths = [f"big/f{i:05}.txt" for i in range(19748)]
    body = json.dumps({"paths": paths, "truncated": True})
    page.route(
        PATHS, lambda route: route.fulfill(content_type="application/json", body=body)
    )
    open_panel(page, site, CHAT, BROWSE)
    page.fill(FILTER, "f19747")
    expect(found(page)).to_have_text(["f19747.txt"])
    expect(page.locator(FOOT)).to_have_text(
        "1 match · only part of the workspace searched"
    )
    page.fill(FILTER, "nothing-like-it")
    expect(page.locator(FOOT)).to_have_text("only part of the workspace searched")


def test_a_run_that_made_a_file_brings_it_into_the_results(
    page: Any, site: Site
) -> None:
    open_panel(page, site, LIVE, BROWSE)
    page.fill(FILTER, "live")
    expect(page.locator(LIST)).to_have_text("No files match the filter.")
    page.fill("#prompt", "Please write live.txt")
    page.click("#send")
    expect(found(page)).to_have_text(["live.txt"])
    expect(page.locator(FILTER)).to_have_value("live")


def test_a_dotfile_the_tree_shows_is_found(page: Any, site: Site) -> None:
    write(site.ws, ".github/workflows/ci.yml", "on: push\n")
    write(site.ws, ".editorconfig", "root = true\n")
    try:
        open_panel(page, site, CHAT, BROWSE)
        expect(row(page, ".github")).to_be_visible()  # the tree shows it
        page.fill(FILTER, "ci.yml")
        expect(found(page)).to_have_text(["ci.yml"])
        expect(folders(page)).to_have_text([".github/workflows"])
        page.fill(FILTER, ".editorc")
        expect(found(page)).to_have_text([".editorconfig"])
    finally:
        shutil.rmtree(site.ws / ".github")
        (site.ws / ".editorconfig").unlink()


def test_refresh_asks_for_the_list_again(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    page.fill(FILTER, "fresh")
    expect(page.locator(LIST)).to_have_text("No files match the filter.")
    write(site.ws, "fresh.txt", "new\n")  # made outside a run
    page.click("#files-refresh")
    expect(found(page)).to_have_text(["fresh.txt"])


def test_a_search_left_for_background_asks_nothing_and_asks_again_on_return(
    page: Any, site: Site
) -> None:
    asked: list[str] = []
    page.on(
        "request",
        lambda r: asked.append(r.url) if "/api/workspace/paths" in r.url else None,
    )
    open_panel(page, site, LIVE, BROWSE)
    page.fill(FILTER, "live")
    expect(page.locator(LIST)).to_have_text("No files match the filter.")
    assert len(asked) == 1, asked
    page.click("#files-tab-background")
    write(site.alt, "live.txt", "live\n")  # made meanwhile
    page.evaluate(
        "() => { window.lovia.on('run-end', () => { window.__ended = true; }); }"
    )
    page.fill("#prompt", "Hello")
    page.click("#send")
    page.wait_for_function("window.__ended === true")
    page.evaluate(
        "() => new Promise(r => setTimeout(r, 0))"
    )  # the page's own run-end turn
    assert len(asked) == 1, asked  # a run ended, but the search isn't showing
    page.click(BROWSE)
    expect(found(page)).to_have_text(["live.txt"])  # opened again: asked again
    assert len(asked) == 2, asked


# ---- The keys and the mouse ------------------------------------------------------


def test_the_arrows_move_through_the_results_and_enter_opens_one(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    box = page.locator(FILTER)
    box.fill("re")
    expect(box).to_have_attribute("aria-controls", "files-go")
    expect(box).to_have_attribute("aria-activedescendant", "files-go-0")
    expect(option(page, 0)).to_have_attribute("aria-selected", "true")
    box.press("ArrowDown")
    expect(box).to_have_attribute("aria-activedescendant", "files-go-1")
    expect(option(page, 1)).to_have_attribute("aria-selected", "true")
    expect(option(page, 0)).to_have_attribute("aria-selected", "false")
    box.press("ArrowUp")
    box.press("ArrowUp")  # round to the last
    expect(box).to_have_attribute("aria-activedescendant", "files-go-3")
    expect(box).to_be_focused()
    expect(box).to_have_value("re")  # the arrows typed nothing
    box.press("Enter")
    expect(page.locator(NAME)).to_have_text("one.txt")
    # Narrow, the file covers the list: the keys go to the way back, which
    # leads to the results as they were.
    expect(page.locator("#files-viewer-back")).to_be_focused()
    page.click("#files-viewer-back")
    expect(box).to_have_value("re")
    expect(found(page)).to_have_text(["README.md", "report.md", "main.py", "one.txt"])


def test_leaving_a_file_opened_from_the_results_gives_the_keys_back_to_them(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    box = page.locator(FILTER)
    box.fill("re")
    expect(found(page)).to_have_count(4)
    box.press("ArrowDown")
    box.press("Enter")
    expect(page.locator(NAME)).to_have_text("report.md")
    back = page.locator("#files-viewer-back")
    expect(back).to_be_focused()
    back.press("Enter")  # narrow: back to the results, the keys on the filter
    expect(box).to_be_focused()
    expect(box).to_have_attribute("aria-activedescendant", "files-go-1")
    box.press("ArrowDown")
    expect(box).to_have_attribute("aria-activedescendant", "files-go-2")
    box.press("Enter")
    expect(page.locator(NAME)).to_have_text("main.py")
    page.keyboard.press("Escape")  # Esc leaves the file the same way
    expect(box).to_be_focused()
    expect(box).to_have_attribute("aria-activedescendant", "files-go-2")


def test_the_pointer_moves_the_active_result_so_one_row_looks_picked(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    box = page.locator(FILTER)
    box.fill("re")
    expect(found(page)).to_have_count(4)
    option(page, 2).hover()
    expect(box).to_have_attribute("aria-activedescendant", "files-go-2")
    expect(option(page, 2)).to_have_attribute("aria-selected", "true")
    expect(option(page, 0)).to_have_attribute("aria-selected", "false")
    box.press("ArrowDown")  # the keys go on from there; the pointer stays put
    expect(box).to_have_attribute("aria-activedescendant", "files-go-3")
    shade = "e => getComputedStyle(e).backgroundColor"
    plain = option(page, 1).evaluate(shade)  # never picked: no fade under way
    expect(option(page, 2)).to_have_css(
        "background-color", plain
    )  # hovered, not picked
    assert option(page, 3).evaluate(shade) != plain
    box.press("Enter")
    expect(page.locator(NAME)).to_have_text("one.txt")


def test_a_click_on_a_result_opens_it(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    page.fill(FILTER, "guide")
    page.locator(OPTIONS).first.click()
    expect(page.locator(NAME)).to_have_text("guide.md")


def test_a_result_has_the_file_rows_menu(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    page.fill(FILTER, "guide")
    page.locator(OPTIONS).first.click(button="right")
    items = page.get_by_role("menu").get_by_role("menuitem")
    expect(items.nth(0)).to_have_text("Attach to chat")
    expect(items.nth(1)).to_have_text("Copy path")
    expect(items.nth(2)).to_have_text("Download")
    page.keyboard.press("Escape")
    expect(page.get_by_role("menu")).to_have_count(0)
    expect(page.locator("#files-viewer")).to_be_hidden()  # nothing opened
    expect(page.locator(FILTER)).to_have_value("guide")


def test_esc_clears_the_search_first_and_the_next_one_is_the_panels(
    wide: Any, site: Site
) -> None:
    page = wide
    open_panel(page, site, CHAT, BROWSE)
    widen(page)
    box = page.locator(FILTER)
    box.fill("main")
    expect(found(page)).to_have_text(["main.py"])
    box.press("Enter")
    expect(page.locator(NAME)).to_have_text("main.py")
    expect(box).to_be_focused()  # wide: the results stay beside the file
    expect(option(page, 0)).to_have_class(re.compile(r"\blv-active\b"))
    box.press("Escape")
    expect(box).to_have_value("")
    expect(names(page)).to_have_text(ROOT)
    expect(page.locator("#files-viewer")).to_be_visible()  # only the search went
    box.press("Escape")  # as before: the file closes
    expect(page.locator("#files-viewer")).to_be_hidden()


# ---- ⌘P ---------------------------------------------------------------------------


def test_cmd_p_from_the_composer_opens_the_files_tab_on_its_filter(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT)  # on Changes
    page.fill(FILTER, "re")
    page.click("#files-close")
    expect(page.locator("#files-btn")).to_have_attribute("aria-expanded", "false")
    watch_p(page)
    page.locator("#prompt").focus()
    page.keyboard.press(f"{mod(page)}+p")
    assert page.evaluate("window.__goTaken") is True  # no print dialog
    expect(page.locator("#files-btn")).to_have_attribute("aria-expanded", "true")
    expect(page.locator(BROWSE)).to_have_attribute("aria-selected", "true")
    box = page.locator(FILTER)
    expect(box).to_be_focused()
    selected = "() => { const i = document.activeElement; return [i.selectionStart, i.selectionEnd]; }"
    assert page.evaluate(selected) == [0, 2]  # what was there, selected to type over
    expect(found(page)).to_have_text(["README.md", "report.md", "main.py", "one.txt"])
    expect(page.locator("#prompt")).to_have_value("")  # nothing typed there


def test_cmd_p_over_an_open_dialog_does_nothing_and_never_prints(
    page: Any, site: Site
) -> None:
    load(page, f"{site.url}?session={CHAT}")
    expect(page.locator("#files-btn")).to_have_attribute("aria-expanded", "false")
    page.locator("#prompt").blur()
    page.keyboard.press("?")  # the keyboard shortcuts, a modal dialog
    expect(page.locator("dialog[open]")).to_contain_text("Keyboard shortcuts")
    watch_p(page)
    page.keyboard.press(f"{mod(page)}+p")
    assert page.evaluate("window.__goTaken") is True  # no print dialog either
    expect(page.locator("dialog[open]")).to_be_visible()
    expect(page.locator("#files-btn")).to_have_attribute("aria-expanded", "false")


def test_collapse_all_steps_aside_while_results_show(page: Any, site: Site) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "docs").click()
    collapse = page.locator("#files-collapse")
    expect(collapse).to_be_visible()
    page.fill(FILTER, "guide")
    expect(found(page)).to_have_text(["guide.md"])
    expect(collapse).to_be_hidden()  # nothing folded to collapse
    page.fill(FILTER, "")
    expect(collapse).to_be_visible()


# ---- Changes ------------------------------------------------------------------------


def test_the_changes_filter_still_filters_only_its_own_list(
    page: Any, site: Site
) -> None:
    asked: list[str] = []
    page.on(
        "request",
        lambda r: asked.append(r.url) if "/api/workspace/paths" in r.url else None,
    )
    open_panel(page, site, CHAT)
    expect(page.locator(FILTER)).to_have_attribute("placeholder", "Filter files…")
    page.fill(FILTER, "guide")  # folded away, still found
    expect(page.locator(ROWS)).to_have_count(1)
    expect(row(page, "docs/guide.md")).to_be_visible()
    page.fill(FILTER, "main")  # unchanged: not in this list
    expect(page.locator(LIST)).to_have_text("No files match the filter.")
    expect(page.locator(GO)).to_have_count(0)
    box = page.locator(FILTER)
    box.press("Escape")  # the input's own: it clears
    expect(box).to_have_value("")
    assert asked == []
