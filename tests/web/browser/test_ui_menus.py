"""The app's popup menus, as a user meets them in the sidebar and in a
schedule's form: where a menu opens, its headings, separators, choices and
danger item, the keys that move in it, what closes it (Tab, a press outside,
its own opener, a resize, a scroll), a context menu kept on screen, and a
menu opened inside a modal dialog working there.

What other files already pin is not repeated here: Esc closing a menu back
to its opener and ``aria-expanded`` (``test_workspaces_chip.py``,
``test_workspaces_groups.py``), the focus on the checked choice and
ArrowDown with Enter (``test_workspaces_chip.py``), a right-click opening a
chat's menu (``test_sidebar_actions.py``), a click on a choice in a form's
menu (``test_schedules_form.py``).

The sidebar's server and seeding (``test_sidebar.py``); no model is ever
called. Skipped without ``playwright``.
"""

from __future__ import annotations

from typing import Any, Iterator, Optional

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)
from ._schedules_site import DIALOG as FORM
from ._schedules_site import PAGE as SCHEDULES
from ._schedules_site import open_page as open_schedules
from .test_schedules_form import open_chip
from .test_sidebar import (
    EVENTS_OPEN,
    Site,
    chat,
    events_open,
    open_app,
    row,
    row_menu,
    serving_site,
    settle,
)

pytestmark = pytest.mark.browser
MENU = ".lv-popup-menu"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(
        tmp_path_factory.mktemp("ui-menus"), "http://127.0.0.1:9/v1"
    ) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        yield fresh


def view_button(page: Any) -> Any:
    return page.locator('[data-part="sessions-label"]').get_by_role(
        "button", name="View"
    )


def choice(page: Any, name: str) -> Any:
    return page.locator(MENU).get_by_role("menuitemradio", name=name, exact=True)


def action(page: Any, name: str) -> Any:
    return page.locator(MENU).get_by_role("menuitem", name=name, exact=True)


def start(page: Any, site: Site, session: Optional[str] = None) -> None:
    """Open the app and let its start's own work end (lists, the opened
    chat's scroll): a scroll or redraw from it would close a menu early."""
    open_app(page, site, session)
    events_open(page)


def settled_box(menu: Any) -> Any:
    """Where the menu sits once its opening animation is over."""
    menu.evaluate("(m) => Promise.all(m.getAnimations().map((a) => a.finished))")
    return menu.bounding_box()


def test_a_menu_opens_under_its_opener_with_headings_and_choices(
    page: Any, site: Site
) -> None:
    site.chats(chat("One"))
    start(page, site)
    opener = view_button(page)
    expect(opener).to_have_attribute("aria-expanded", "false")
    opener.click()
    menu = page.locator(MENU)
    expect(menu).to_have_attribute("role", "menu")
    expect(opener).to_have_attribute("aria-expanded", "true")
    expect(menu.locator(".lv-popup-menu-heading")).to_have_text(["Group by", "Show"])
    expect(menu.get_by_role("separator")).to_have_count(1)
    choices = menu.get_by_role("menuitemradio")
    expect(choices).to_have_text(["Workspace", "One list", "Current chats", "Archived"])
    for i, checked in enumerate(("true", "false", "true", "false")):
        expect(choices.nth(i)).to_have_attribute("aria-checked", checked)
    expect(choice(page, "Workspace")).to_be_focused()  # the first one in effect
    # Under the opener, its right edge on the opener's (to a few px: it is
    # measured as its opening animation starts).
    o, m = opener.bounding_box(), settled_box(menu)
    assert o["y"] + o["height"] <= m["y"] <= o["y"] + o["height"] + 8, (o, m)
    assert abs((m["x"] + m["width"]) - (o["x"] + o["width"])) <= 8, (o, m)
    # The arrow keys pass over headings and separators.
    page.keyboard.press("ArrowDown")
    expect(choice(page, "One list")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(choice(page, "Current chats")).to_be_focused()
    # The opener, pressed again, shuts it.
    opener.click()
    expect(menu).to_have_count(0)
    expect(opener).to_have_attribute("aria-expanded", "false")


def test_the_arrow_keys_go_round_and_home_and_end_jump(page: Any, site: Site) -> None:
    site.chats(chat("Keys"))
    start(page, site)
    menu = row_menu(page, "Keys")
    expect(action(page, "Pin")).to_be_focused()  # no choice in it: the first
    page.keyboard.press("ArrowUp")
    expect(action(page, "Delete")).to_be_focused()  # round to the last
    page.keyboard.press("ArrowDown")
    expect(action(page, "Pin")).to_be_focused()  # round to the first
    page.keyboard.press("End")
    expect(action(page, "Delete")).to_be_focused()
    page.keyboard.press("Home")
    expect(action(page, "Pin")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(action(page, "Rename")).to_be_focused()
    # Delete alone in the danger look, set apart by separators.
    expect(menu.locator(".lv-danger")).to_have_text(["Delete"])
    expect(menu.get_by_role("separator")).to_have_count(2)


def test_tab_closes_the_menu_and_moves_on_from_its_opener(
    page: Any, site: Site
) -> None:
    site.chats(chat("Tabbing"))
    start(page, site)
    opener = view_button(page)
    # Where Tab goes from the opener with no menu open.
    opener.focus()
    page.keyboard.press("Tab")
    page.evaluate("() => document.activeElement.setAttribute('data-next', '')")
    opener.click()
    expect(choice(page, "Workspace")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator(MENU)).to_have_count(0)
    expect(opener).to_have_attribute("aria-expanded", "false")
    expect(page.locator("[data-next]")).to_be_focused()


def test_a_press_outside_a_resize_or_a_scroll_closes_the_menu(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Elsewhere"))
    start(page, site, ids["Elsewhere"])
    opener = view_button(page)
    opener.click()
    expect(page.locator(MENU)).to_be_visible()
    blank = page.locator("#transcript").bounding_box()
    page.mouse.click(blank["x"] + 10, blank["y"] + blank["height"] / 2)
    expect(page.locator(MENU)).to_have_count(0)
    expect(opener).to_have_attribute("aria-expanded", "false")
    opener.click()
    expect(page.locator(MENU)).to_be_visible()
    page.set_viewport_size({"width": 1400, "height": 850})
    expect(page.locator(MENU)).to_have_count(0)
    opener.click()
    expect(page.locator(MENU)).to_be_visible()
    # Any scroll on the page, heard however deep it happened.
    page.locator("#sessions-list").dispatch_event("scroll")
    expect(page.locator(MENU)).to_have_count(0)
    expect(opener).to_have_attribute("aria-expanded", "false")


def test_a_context_menu_opens_at_the_pointer_and_stays_on_screen(
    page: Any, site: Site
) -> None:
    site.chats(chat("Pointed at"))
    page.set_viewport_size({"width": 1200, "height": 360})
    start(page, site)
    target = row(page, "Pointed at")
    box = target.bounding_box()
    at = {"x": 40, "y": box["height"] / 2}
    target.click(button="right", position=at)
    menu = page.locator(MENU)
    expect(action(page, "Pin")).to_be_focused()
    m = settled_box(menu)
    assert m["x"] == pytest.approx(box["x"] + at["x"], abs=1), (box, m)
    # Too tall to open down from the pointer: it moves up, all of it in view.
    assert m["y"] >= 0 and m["y"] + m["height"] <= 360, m
    assert m["height"] > 360 - (box["y"] + at["y"]), "the test needs a tall menu"


def test_a_menu_in_a_modal_dialog_works_there(page: Any, site: Site) -> None:
    open_schedules(page, site)
    page.locator(SCHEDULES).get_by_role("button", name="New schedule").click()
    form = page.locator(FORM)
    mode = form.get_by_role("button", name="Permission mode")
    expect(mode).to_have_text("Edit in workspace")
    open_chip(page, mode)
    expect(mode).to_have_attribute("aria-expanded", "true")
    expect(choice(page, "Edit in workspace")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(choice(page, "Full access")).to_be_focused()
    # Esc is the menu's: the form stays open, the focus back on the chip.
    page.keyboard.press("Escape")
    expect(page.locator(MENU)).to_have_count(0)
    settle(page)
    expect(form).to_be_visible()
    expect(mode).to_be_focused()
    expect(mode).to_have_attribute("aria-expanded", "false")
    page.keyboard.press("Enter")
    expect(choice(page, "Edit in workspace")).to_be_focused()
    page.keyboard.press("ArrowUp")
    expect(choice(page, "View only")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(MENU)).to_have_count(0)
    expect(mode).to_have_text("View only")
    expect(form).to_be_visible()
