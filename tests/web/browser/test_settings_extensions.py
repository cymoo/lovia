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


def _row(ext: str, status: str = "running", description: str = "") -> dict[str, Any]:
    return {
        "id": ext,
        "version": "0.1.0",
        "description": description,
        "source": "gh",
        "status": status,
        "error": None,
    }


ROWS = [
    _row("notify", description="Phone notifications"),
    _row("no-page"),
    _row("later", "pending"),
]
FOLDER = "https://github.com/cymoo/lovia-extensions/tree/main/{}"
# GET /api/extensions/official: the catalog as the server fetched it.
CATALOG = [
    {"id": i, "source": FOLDER.format(i), "description": {"en": en, "zh": zh}}
    for i, en, zh in [
        ("todos", "To-dos on one page", "待办，集中在一页"),
        ("notify", "Phone notifications", "手机通知"),
        ("snake", "A game", "小游戏"),
    ]
]


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serve(tmp_path_factory.mktemp("settings-extensions"), config_file()) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        fresh.route("**/api/extensions", lambda r: r.fulfill(json=ROWS))
        fresh.route("**/api/extensions/official", lambda r: r.fulfill(json=CATALOG))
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


def test_a_row_says_what_it_is_and_official_ones_install_from_their_folder(
    page: Any, site: Site
) -> None:
    asked: list[str] = []

    def resolve(route: Any) -> None:
        asked.append(route.request.post_data_json["source"])
        route.fulfill(json={"source": asked[-1]})

    page.route("**/api/extensions/resolve", resolve)
    load(page, site.url)
    open_settings(page, "Extensions")
    meta = row(page, "notify").locator(".lv-model-row-meta")
    expect(meta).to_have_text("Phone notifications")
    expect(meta).to_have_attribute("title", "gh")  # where it came from, on hover
    # Without a description, the source as before.
    expect(row(page, "no-page").locator(".lv-model-row-meta")).to_have_text("gh")

    official = pane(page).locator(".lv-ext-official [data-official]")
    # The catalog's, less what is installed (notify), in its order.
    expect(official).to_have_count(2)
    assert official.evaluate_all("rows => rows.map(r => r.dataset.official)") == [
        "todos",
        "snake",
    ]
    todos = official.first
    expect(todos).to_contain_text("To-dos on one page")
    todos.get_by_role("button", name="Install").click()
    # The same confirmation as a typed source, before anything is downloaded.
    expect(page.get_by_text(FOLDER.format("todos"))).to_be_visible()
    assert asked == [FOLDER.format("todos")]


def test_without_the_catalog_there_is_no_official_section(
    page: Any, site: Site
) -> None:
    page.route("**/api/extensions/official", lambda r: r.fulfill(json=[]))
    load(page, site.url)
    open_settings(page, "Extensions")
    expect(row(page, "notify")).to_be_visible()
    expect(pane(page).get_by_text("Official extensions")).to_have_count(0)
