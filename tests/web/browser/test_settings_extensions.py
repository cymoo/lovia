"""Settings → Extensions in a real browser: a running extension whose page
registered a view under its own id gets Open, which leaves Settings for
that view. The list is routed (nothing is installed); the view is one a
script registers, as an extension's page script would.

Skipped without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
)
from ._settings_site import (
    Site,
    config_file,
    dialog,
    open_settings,
    pane,
    serve,
    settings_page,
)

pytestmark = pytest.mark.browser


def _row(ext: str, status: str = "running") -> dict[str, Any]:
    return {
        "id": ext,
        "version": "0.1.0",
        "source": "gh",
        "status": status,
        "error": None,
    }


ROWS = [_row("notify"), _row("no-page"), _row("later", "pending")]


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serve(tmp_path_factory.mktemp("settings-extensions"), config_file()) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        fresh.route("**/api/extensions", lambda r: r.fulfill(json=ROWS))
        yield fresh


def row(page: Any, ext: str) -> Any:
    return pane(page).locator(f'.lv-ext-row[data-ext="{ext}"]')


def test_open_leaves_settings_for_the_extensions_own_view(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    page.evaluate(
        """() => {
          for (const id of ['notify', 'later']) {
            lovia.registerView(id, {
              title: id,
              render(el) { el.textContent = 'page of ' + id; },
            });
          }
        }"""
    )
    open_settings(page, "Extensions")
    expect(row(page, "notify").get_by_role("button", name="Open")).to_be_visible()
    # No view of its id; not running yet: no Open.
    expect(row(page, "no-page").get_by_role("button", name="Open")).to_have_count(0)
    expect(row(page, "later").get_by_role("button", name="Open")).to_have_count(0)

    row(page, "notify").get_by_role("button", name="Open").click()
    expect(dialog(page)).to_be_hidden()
    expect(page.get_by_text("page of notify")).to_be_visible()
    assert "view=notify" in page.url
