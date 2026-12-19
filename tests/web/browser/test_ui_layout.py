"""The page's frame: the sidebar folded to its rail and back (the button,
⌘/Ctrl+B, kept across a reload), the phone drawer (opened, closed by the
overlay or Esc), the sidebar's width set at its divider (arrow keys,
bounds, kept, double-click back), and the theme preference read from where
earlier versions kept it.

What other files already pin is not repeated here: picking a theme in
Settings, its being kept and "System" following the system live
(``test_settings_appearance.py``).

The sidebar's server and seeding (``test_sidebar.py``); no model is ever
called. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
    new_page,
)
from .test_sidebar import (
    EVENTS_OPEN,
    Site,
    chat,
    events_open,
    open_app,
    serving_site,
)

pytestmark = pytest.mark.browser
COLLAPSED = re.compile(r"\blv-sidebar-collapsed\b")
OPEN = re.compile(r"\blv-open\b")


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(
        tmp_path_factory.mktemp("ui-layout"), "http://127.0.0.1:9/v1"
    ) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        yield fresh


def stored(page: Any, key: str) -> Any:
    return page.evaluate("(k) => localStorage.getItem(k)", key)


def reload(page: Any, site: Site) -> None:
    open_app(page, site)


def width(page: Any) -> float:
    return float(page.locator("#sidebar").bounding_box()["width"])


def width_becomes(page: Any, px: float) -> None:
    page.wait_for_function(
        "(px) => document.getElementById('sidebar').getBoundingClientRect().width === px",
        arg=px,
    )


def step(page: Any, key: str) -> None:
    """Press ``key`` on the divider and let the columns' transition end, as
    a person's next press would."""
    page.keyboard.press(key)
    page.evaluate(
        """() => Promise.all(document.getAnimations()
            .filter((a) => a instanceof CSSTransition)
            .map((a) => a.finished.catch(() => {})))"""
    )


def test_the_sidebar_folds_to_its_rail_and_back(page: Any, site: Site) -> None:
    site.chats(chat("Listed"))
    open_app(page, site)
    body, button = page.locator("body"), page.locator("#sidebar-collapse")
    expect(body).not_to_have_class(COLLAPSED)
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(button).to_have_attribute("aria-label", "Collapse sidebar")
    button.click()
    expect(body).to_have_class(COLLAPSED)
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(button).to_have_attribute("aria-label", "Show sidebar")
    expect(button).to_have_attribute("title", "Show sidebar")
    assert stored(page, "lovia-sidebar-collapsed") == "1"
    reload(page, site)
    expect(body).to_have_class(COLLAPSED)
    expect(button).to_have_attribute("aria-label", "Show sidebar")
    button.click()
    expect(body).not_to_have_class(COLLAPSED)
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(button).to_have_attribute("title", "Collapse sidebar")
    assert stored(page, "lovia-sidebar-collapsed") == "0"
    # The shortcut does the same.
    page.locator("#transcript").focus()
    page.keyboard.press("Control+b")
    expect(body).to_have_class(COLLAPSED)
    page.keyboard.press("Control+b")
    expect(body).not_to_have_class(COLLAPSED)


def test_on_a_phone_the_sidebar_is_a_drawer(page: Any, site: Site) -> None:
    site.chats(chat("Listed"))
    page.set_viewport_size({"width": 600, "height": 800})
    open_app(page, site)
    events_open(page)  # the start's own work done: none of it shuts the drawer
    sidebar, overlay = page.locator("#sidebar"), page.locator("#sidebar-overlay")
    expect(sidebar).not_to_have_class(OPEN)
    page.locator("#sidebar-toggle").click()
    expect(sidebar).to_have_class(OPEN)
    expect(overlay).to_have_class(OPEN)
    page.mouse.click(590, 400)  # the overlay, beside the drawer
    expect(sidebar).not_to_have_class(OPEN)
    expect(overlay).not_to_have_class(OPEN)
    page.locator("#sidebar-toggle").click()
    expect(sidebar).to_have_class(OPEN)
    page.keyboard.press("Escape")
    expect(sidebar).not_to_have_class(OPEN)
    expect(overlay).not_to_have_class(OPEN)


def test_floating_ui_sits_over_the_page_and_under_the_drawers(
    page: Any, site: Site
) -> None:
    """``--lv-z-float``, for an extension's own element fixed on the body:
    what is on top where it covers each part, not the numbers."""
    open_app(page, site)
    events_open(page)
    page.evaluate(
        """() => {
          lovia.registerView('v', { title: 'V', render: (el) => { el.textContent = 'V'; } });
          const pet = document.createElement('div');
          pet.id = 'pet';
          pet.style.cssText = 'position:fixed; inset:0; z-index:var(--lv-z-float)';
          document.body.append(pet);
        }"""
    )

    def on_top(selector: str) -> bool:
        """Whether the element covers the middle of ``selector``."""
        return page.locator(selector).first.evaluate(
            """(el) => {
              const b = el.getBoundingClientRect();
              const at = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);
              return at.id === 'pet';
            }"""
        )

    for part in ("topbar", "transcript", "composer", "sidebar"):
        assert on_top(f'[data-part="{part}"]'), part
    page.evaluate("() => lovia.openView('v')")
    expect(page.locator('[data-part="view"]')).to_be_visible()
    assert on_top('[data-part="view"]')
    page.evaluate("() => { lovia.closeView(); lovia.toast('Saved'); }")
    assert not on_top(".lv-toast")
    # On a phone, the drawer and what dims the page beside it.
    page.set_viewport_size({"width": 600, "height": 800})
    page.locator("#sidebar-toggle").evaluate("(b) => b.click()")  # under it, too
    expect(page.locator("#sidebar")).to_have_class(OPEN)
    assert not on_top("#sidebar")
    assert page.evaluate("() => document.elementFromPoint(590, 400).id") == (
        "sidebar-overlay"
    )


def test_the_divider_sets_the_sidebars_width_and_keeps_it(
    page: Any, site: Site
) -> None:
    site.chats(chat("Listed"))
    open_app(page, site)
    start = width(page)
    divider = page.get_by_role("separator", name=re.compile("^Resize sidebar"))
    divider.focus()
    step(page, "ArrowRight")
    width_becomes(page, start + 24)
    step(page, "ArrowRight")
    step(page, "ArrowLeft")
    step(page, "ArrowRight")
    width_becomes(page, start + 48)
    # Between 220 and 480 px.
    for _ in range(12):
        step(page, "ArrowLeft")
    width_becomes(page, 220)
    for _ in range(12):
        step(page, "ArrowRight")
    width_becomes(page, 480)
    # A drag sets it too, and it is kept.
    box = divider.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 100, y, steps=5)
    page.mouse.up()
    width_becomes(page, 380)
    assert stored(page, "lovia-sidebar-w") == "380"
    reload(page, site)
    width_becomes(page, 380)
    # A double-click puts the stylesheet's width back, and forgets it.
    divider.dblclick()
    width_becomes(page, start)
    assert stored(page, "lovia-sidebar-w") is None
    reload(page, site)
    width_becomes(page, start)


def test_quick_arrow_presses_each_count_and_the_last_is_kept(
    page: Any, site: Site
) -> None:
    site.chats(chat("Listed"))
    open_app(page, site)
    start = width(page)
    divider = page.get_by_role("separator", name=re.compile("^Resize sidebar"))
    divider.focus()
    # Pressed faster than the columns' transition: none waits for the last.
    for _ in range(3):
        page.keyboard.press("ArrowRight")
    width_becomes(page, start + 72)
    assert stored(page, "lovia-sidebar-w") == str(int(start + 72))
    reload(page, site)
    width_becomes(page, start + 72)


def test_a_theme_kept_by_an_earlier_visit_applies_on_load(
    page: Any, site: Site
) -> None:
    page.emulate_media(color_scheme="light")
    page.add_init_script("localStorage.setItem('lovia-theme', 'dark')")
    load(page, site.url)
    html = page.locator("html")
    expect(html).to_have_attribute("data-theme", "dark")
    assert page.evaluate("() => window.lovia.state.theme") == "dark"
