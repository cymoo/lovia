"""What the Files panel's rewrite to Preact (#659, #661) must keep, found in
its review: a template without the filter still starts, and the tab names
are measured again when Collapse all comes or goes.

These drive a real ``lovia web`` with Chromium; ``_files_panel_site.py`` says
what the workspace holds. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._files_panel_site import (
    BROWSE,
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


# Each width from narrow to wide: the first where the tab names are cut with
# Collapse all in the head and not without it. Measured as fitTabs() does.
FIND_WIDTH = """() => {
  const panel = document.getElementById('files-panel');
  const collapse = document.getElementById('files-collapse');
  const root = document.documentElement.style;
  const names = () => [...panel.querySelectorAll('.lv-files-head .lv-files-tab > span:first-child')];
  const cut = () => names().some((n) => n.scrollWidth > n.clientWidth + 1);
  const snug = panel.classList.contains('lv-files-snug');
  panel.classList.remove('lv-files-snug');
  let found = null;
  for (let w = 200; w <= 900 && found === null; w += 2) {
    root.setProperty('--lv-files-w', `${w}px`);
    const withIt = cut();
    collapse.classList.add('lv-hidden');
    const without = cut();
    collapse.classList.remove('lv-hidden');
    if (withIt && !without) found = w;
  }
  panel.classList.toggle('lv-files-snug', snug);
  return found;
}"""


def test_the_tab_names_get_their_room_back_when_collapse_all_goes(
    page: Any, site: Site
) -> None:
    open_panel(page, site, CHAT, BROWSE)
    row(page, "docs").click()
    expect(page.locator("#files-collapse")).to_be_visible()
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
