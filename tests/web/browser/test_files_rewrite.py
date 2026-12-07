"""What the Files panel's rewrite to Preact (#659, #661) must keep, found in
its review: a template without the filter still starts; the tab names are
measured again when Collapse all comes or goes; an arrow key moves the tab
stop without drawing the list; a row a draw moves keeps focus; a "Loading…"
belongs to the tab whose listing is out.

These drive a real ``lovia web`` with Chromium; ``_files_panel_site.py`` says
what the workspace holds. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._files_panel_site import (
    BROWSE,
    CHANGES,
    CHAT,
    EMPTY,
    LIST,
    OTHERS,
    Site,
    fresh_page,
    names,
    open_panel,
    row,
    serving_site,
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


def next_frame(page: Any) -> None:
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
    )


def test_a_template_without_the_filter_still_starts(page: Any, site: Site) -> None:
    # A replacement template that leaves the filter out, as one could before.
    def without_filter(route: Any) -> None:
        answer = route.fetch()
        body = re.sub(
            r'<div class="lv-files-search">.*?</div>', "", answer.text(), flags=re.S
        )
        route.fulfill(response=answer, body=body)

    page.route(
        re.compile(re.escape(f"{site.url}?session={CHAT}") + "$"), without_filter
    )
    load(page, f"{site.url}?session={CHAT}")
    assert page.locator(".lv-files-search").count() == 0
    page.click("#files-btn")
    expect(page.locator(f"{LIST} .lv-file-row").first).to_be_visible()
    page.click("#files-tab-background")
    expect(page.locator("#files-tab-background")).to_have_attribute(
        "aria-selected", "true"
    )


# Each width from narrow to wide where the tab names are cut with Collapse all
# in the head and not without it, measured as fitTabs() does: the middle one,
# clear of a pixel's rounding either way.
FIND_WIDTH = """async () => {
  await document.fonts.ready;
  const panel = document.getElementById('files-panel');
  const collapse = document.getElementById('files-collapse');
  const root = document.documentElement.style;
  const names = () => [...panel.querySelectorAll('.lv-files-head .lv-files-tab > span:first-child')];
  const cut = () => names().some((n) => n.scrollWidth > n.clientWidth + 1);
  const snug = panel.classList.contains('lv-files-snug');
  panel.classList.remove('lv-files-snug');
  const found = [];
  for (let w = 200; w <= 900; w += 1) {
    root.setProperty('--lv-files-w', `${w}px`);
    const withIt = cut();
    collapse.classList.add('lv-hidden');
    const without = cut();
    collapse.classList.remove('lv-hidden');
    if (withIt && !without) found.push(w);
  }
  panel.classList.toggle('lv-files-snug', snug);
  return found.length ? found[Math.floor(found.length / 2)] : null;
}"""


def test_the_tab_names_get_their_room_back_when_collapse_all_goes(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "docs").click()
    expect(page.locator("#files-collapse")).to_be_visible()
    # The Changes tab's "+n −n" arrives with the change list; measured before
    # it, the width found leaves it no room and the names stay cut.
    expect(page.locator("#files-changes-stat")).to_be_visible()
    width = page.evaluate(FIND_WIDTH)
    assert width is not None, "no width cuts the names only with Collapse all"
    page.evaluate(
        "w => document.documentElement.style.setProperty('--lv-files-w', `${w}px`)",
        width,
    )
    panel = page.locator("#files-panel")
    expect(panel).to_have_class(re.compile(r"\blv-files-snug\b"))  # the resize fits
    page.click("#files-tab-background")  # Collapse all goes
    expect(page.locator("#files-collapse")).to_be_hidden()
    next_frame(page)
    expect(panel).not_to_have_class(re.compile(r"\blv-files-snug\b"))
    expect(page.locator("#files-changes-stat")).to_be_visible()


# ↓ on the focused row, all in one task: how many row tooltips were formatted
# (each draw of the list formats every row's time) and which row has focus.
ARROW_DOWN = """() => {
  let formatted = 0;
  const own = Date.prototype.toDateString;
  Date.prototype.toDateString = function () { formatted++; return own.call(this); };
  try {
    document.activeElement.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true }),
    );
  } finally {
    Date.prototype.toDateString = own;
  }
  return { formatted, focused: document.activeElement.dataset.head };
}"""


def test_an_arrow_key_moves_the_tab_stop_without_drawing_the_list(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    page.locator("#files-filter").focus()
    page.keyboard.press("Tab")
    expect(row(page, "docs")).to_be_focused()
    moved = page.evaluate(ARROW_DOWN)
    assert moved == {"formatted": 0, "focused": "drafts"}
    stops = page.locator(f"{LIST} .lv-file-row[tabindex='0']")
    expect(stops).to_have_count(1)
    expect(row(page, "drafts")).to_have_attribute("tabindex", "0")
    row(page, "docs").click()  # a real draw afterwards: still one stop, the one focused
    expect(row(page, "docs")).to_have_attribute("aria-expanded", "true")
    expect(row(page, "docs/api.md")).to_be_visible()
    expect(stops).to_have_count(1)
    expect(row(page, "docs")).to_have_attribute("tabindex", "0")
    page.keyboard.press("ArrowDown")
    expect(row(page, "docs/api.md")).to_be_focused()
    page.locator("#files-filter").focus()
    page.keyboard.press("Tab")
    expect(row(page, "docs/api.md")).to_be_focused()


def test_a_row_a_new_list_moves_keeps_focus(page: Any, site: Site) -> None:
    # As in a browser without moveBefore(): Preact moves a row with
    # insertBefore(), which takes focus off it.
    page.add_init_script(
        "for (const p of [Element, Document, DocumentFragment]) delete p.prototype.moveBefore;"
    )
    open_panel(page, site, CHAT)
    # The chat's own rows keep the order it wrote them in; git's others
    # follow the server's: those are the rows a new list moves.
    page.click(OTHERS)
    expect(names(page)).to_have_count(7)
    mine, others = names(page).all_inner_texts()[:2], names(page).all_inner_texts()[2:]

    # Routed once and switched, never unrouted: the chat's edited-files card
    # also asks for the changes, and unrouting while its request is in flight
    # fails that request's fulfil.
    reverse = False

    def reordered(route: Any) -> None:
        if not reverse:
            route.fallback()
            return
        answer = route.fetch()
        body = answer.json()
        files = body["files"]
        body["files"] = [f for f in files if f["touched"]] + [
            f for f in files if not f["touched"]
        ][::-1]
        route.fulfill(response=answer, json=body)

    page.route("**/api/workspace/changes*", reordered)
    refresh = "() => document.getElementById('files-refresh').click()"  # no focus moves
    # The last of the others is focused at the bottom, then at the top:
    # whichever row a reorder moves, one of the two moves the focused one.
    last = others[-1]
    for order in (others[::-1], others):
        row(page, last).focus()
        reverse = order[0] == last
        page.evaluate(refresh)
        expect(names(page)).to_have_text(mine + order)
        expect(row(page, last)).to_be_focused()


def test_loading_belongs_to_the_tab_whose_listing_is_out(page: Any, site: Site) -> None:
    open_panel(page, site, EMPTY, BROWSE)  # no git, nothing written: Changes is empty
    expect(names(page)).to_have_text(["docs", "report.md"])
    changes = held(page, "**/api/workspace/changes*")
    files = held(page, "**/api/workspace/files*")
    page.click(CHANGES)
    expect(page.locator(LIST)).to_have_text("Loading…")
    page.click(BROWSE)  # its listing is out too, but it has rows to show meanwhile
    page.fill("#files-filter", "report")
    expect(names(page)).to_have_text(["report.md"])
    changes()
    files()
    expect(names(page)).to_have_text(["report.md"])
