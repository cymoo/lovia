"""A CSV table's sort in a real browser, from the review of #696: a sort
moves the rows already drawn, in the panel and in an upload's preview; and
the reader's stale header can't sort over a read error.

A real ``lovia web`` with Chromium; ``_files_viewer_site.py`` says what the
folders hold. Skipped without ``playwright``.
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from ._files_viewer_site import (
    BODY,
    OTHER,
    Site,
    fresh_page,
    header_action,
    open_chat,
    open_file,
    serving_site,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
)

pytestmark = pytest.mark.browser

READER = "#file-modal-body"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with fresh_page(browser, site) as fresh:
        yield fresh


# The app's own modules, as the page loaded them: the same store.
APP = """async () => {
    const main = document.querySelector('script[type=module][src*="main.js"]').src;
    const { store } = await import(new URL('core/store.js', main).href);
    const { api } = await import(new URL('core/api.js', main).href);
    return { store, api };
}"""


def sort_by_first_column(table: Any) -> None:
    """Sort by the first column, and check the sort only moved the rows: the
    element of the first row (``b``) is still in the table, and Preact
    compared none of the cells again (Preact's public ``options.diffed``
    hook, chained so the hooks' own keeps running)."""
    first = table.locator("tbody td:nth-child(1)")
    expect(first).to_have_text(["b", "a", "c"])
    table.locator("tbody tr").first.evaluate("tr => { tr.__tagged = true; }")
    table.page.evaluate(
        """async () => {
            const main = document.querySelector('script[type=module][src*="main.js"]').src;
            const { options } = await import(new URL('../vendor/preact.js', main).href);
            const prev = options.diffed;
            window.__cells = 0;
            options.diffed = (vnode) => {
                if (vnode.type === 'td') window.__cells++;
                prev?.(vnode);
            };
        }"""
    )
    table.locator("th").nth(0).get_by_role("button").click()
    expect(first).to_have_text(["a", "b", "c"])
    kept = "t => [...t.querySelectorAll('tbody tr')].some((tr) => tr.__tagged)"
    assert table.evaluate(kept), "the sort drew the rows anew"
    assert table.page.evaluate("() => window.__cells") == 0, "the sort diffed the cells"


def test_a_sort_moves_the_panels_rows(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "table.csv")
    sort_by_first_column(page.locator(f"{BODY} table.lv-files-csv"))


def test_a_sort_moves_an_upload_previews_rows(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    page.evaluate(
        f"""async () => {{
            const {{ store, api }} = await ({APP})();
            const path = 'table.csv';
            store.emit('preview-upload', {{
                name: path,
                url: api.workspaceRawUrl({{ agent: store.agent, path }}),
                download: api.workspaceRawUrl({{ agent: store.agent, path, download: true }}),
            }});
        }}"""
    )
    sort_by_first_column(page.locator("dialog.lv-file-modal[open] table.lv-files-csv"))


def sort_descending_keeps_every_line(table: Any) -> None:
    """Sort by ``n`` down: the row that was last (``c``) comes first, and every
    row above the last keeps its line to the next (Chromium doesn't match
    ``:last-child`` again on a row a sort moved)."""
    sort_n = table.locator("th").nth(1).get_by_role("button")
    sort_n.click()
    sort_n.click()
    expect(table.locator("tbody td:nth-child(1)")).to_have_text(["c", "b", "a"])
    lines = table.evaluate(
        """t => [...t.querySelectorAll('tbody tr')].map(
            (tr) => getComputedStyle(tr.cells[0]).borderBottomWidth)"""
    )
    assert lines[:-1] == ["1px", "1px"], lines


def test_a_sorted_tables_rows_keep_their_lines(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "table.csv")
    sort_descending_keeps_every_line(page.locator(f"{BODY} table.lv-files-csv"))


def test_a_sorted_upload_previews_rows_keep_their_lines(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    preview_table_csv(page)
    sort_descending_keeps_every_line(
        page.locator("dialog.lv-file-modal[open] table.lv-files-csv")
    )


def preview_table_csv(page: Any) -> None:
    """``table.csv`` previewed as a chat's upload is."""
    page.evaluate(
        f"""async () => {{
            const {{ store, api }} = await ({APP})();
            const path = 'table.csv';
            store.emit('preview-upload', {{
                name: path,
                url: api.workspaceRawUrl({{ agent: store.agent, path }}),
                download: api.workspaceRawUrl({{ agent: store.agent, path, download: true }}),
            }});
        }}"""
    )


def test_the_readers_stale_header_leaves_a_read_error_in_place(
    page: Any, site: Site
) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "table.csv")
    header_action(page, "#files-fullscreen", "Expand view")
    expect(page.locator(f"{READER} table.lv-files-csv")).to_be_visible()
    # The file is written to and read again, quietly; the read fails.
    page.route(
        "**/api/workspace/file?*path=table.csv*",
        lambda route: route.fulfill(status=500, json={"detail": "disk gone"}),
    )
    page.evaluate(
        f"""async () => {{
            const {{ store }} = await ({APP})();
            store.emit('workspace-file-touched', {{ path: 'table.csv' }});
        }}"""
    )
    expect(page.locator(f"{BODY} .lv-files-note")).to_have_text("disk gone")
    # The reader still shows the table it mirrored; its header is a stale one.
    page.locator(f"{READER} th").nth(0).get_by_role("button").click()
    expect(page.locator(f"{BODY} .lv-files-note")).to_have_text("disk gone")
    expect(page.locator(f"{READER} .lv-files-note")).to_have_text("disk gone")
