"""The "Add a workspace" dialog's folder browser after it is left or redrawn:
a listing typed just before the dialog closed is never asked, and a redraw
for something else leaves the list where it was scrolled.

Same server and seeding as ``test_workspaces_add.py`` (``_workspaces_site.py``);
no model is ever called. Skipped without ``playwright``.
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
)
from ._workspaces_site import fresh_page, no_dialog, serving_folders
from .test_sidebar import Site
from .test_workspaces_add import (
    add_button,
    listbox,
    open_add,
    options,
    path_field,
    type_path,
)

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_folders(tmp_path_factory.mktemp("ws-browse")) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with fresh_page(browser, site) as fresh:
        yield fresh


def test_a_listing_typed_just_before_closing_is_never_asked(
    page: Any, site: Site
) -> None:
    with page.expect_response("**/api/workspaces/dirs*"):
        open_add(page, site)
    asked: list[str] = []
    page.on(
        "request",
        lambda r: asked.append(r.url) if "/api/workspaces/dirs" in r.url else None,
    )
    # Typed and closed in one go: well inside the field's wait before it lists.
    page.evaluate(
        """(path) => {
            const box = document.querySelector('dialog[open]');
            const field = box.querySelector('[role="combobox"]');
            field.value = path;
            field.dispatchEvent(new Event('input', { bubbles: true }));
            [...box.querySelectorAll('button')]
                .find((b) => b.textContent.trim() === 'Cancel')
                .click();
        }""",
        site.folders["extra"] + "/",
    )
    no_dialog(page)
    page.wait_for_timeout(500)  # past the field's wait: nothing may be asked
    assert asked == []


def test_the_first_and_last_rows_show_the_lists_ends(page: Any, site: Site) -> None:
    many = site.root / "extra" / "many"
    for i in range(30):
        (many / f"d{i:02}").mkdir(parents=True, exist_ok=True)
    open_add(page, site)
    type_path(page, str(many.resolve()) + "/")
    expect(options(page)).to_have_count(31)
    path_field(page).press("ArrowUp")  # the last row
    expect(options(page).nth(30)).to_have_attribute("aria-selected", "true")
    assert (
        listbox(page).evaluate("e => e.scrollHeight - e.clientHeight - e.scrollTop")
        == 0
    )
    path_field(page).press("ArrowDown")  # round to the first
    expect(options(page).nth(0)).to_have_attribute("aria-selected", "true")
    assert listbox(page).evaluate("e => e.scrollTop") == 0


def test_a_redraw_leaves_the_list_where_it_was_scrolled(page: Any, site: Site) -> None:
    many = site.root / "extra" / "many"
    for i in range(30):
        (many / f"d{i:02}").mkdir(parents=True, exist_ok=True)
    open_add(page, site)
    type_path(page, str(many.resolve()) + "/")
    expect(options(page)).to_have_count(31)  # the way up, then 30 folders
    for _ in range(25):
        path_field(page).press("ArrowDown")
    expect(options(page).nth(24)).to_have_attribute("aria-selected", "true")
    assert listbox(page).evaluate("e => e.scrollTop") > 0
    listbox(page).evaluate("e => { e.scrollTop = 0; }")
    # Add, its answer held: the dialog draws again, the button off.
    held: list[Any] = []
    page.route(
        "**/api/workspaces",
        lambda r: held.append(r) if r.request.method == "POST" else r.continue_(),
    )
    with page.expect_request(lambda r: r.method == "POST"):
        add_button(page).click()
    expect(add_button(page)).to_be_disabled()
    page.wait_for_timeout(200)
    assert listbox(page).evaluate("e => e.scrollTop") == 0
