"""Fixes to the composer's ``/`` and ``@`` menus (``chat/composer/composer-complete.js``,
``chat/composer/complete-menu.js``), each pinned by a test that failed before it: a new
opening starts on the first option, a command picked with text after it
keeps that text, the textarea stays a valid textbox, and a tall composer
leaves the menu inside the window.

``lovia web`` on a model stub in this process (``_composer_complete_site.py``).
Skipped without ``playwright``.
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from ._chat_core_site import HeldStream
from ._chat_widgets_site import (
    Model,
    Site,
    fresh_model,  # noqa: F401  (a fixture)
    idle,
    model,  # noqa: F401  (a fixture)
    open_app,
    settle,
    wait_for_session,
)
from ._composer_complete_site import (
    PROMPT,
    caret,
    file_menu,
    focused,
    labels,
    no_menu,
    options,
    serving_complete,
    slash_menu,
    type_in,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (the fixture)
    with serving_complete(tmp_path_factory.mktemp("fixes"), model.url) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        yield fresh


def active(page: Any, menu_id: str, index: int) -> None:
    """Expect option ``index`` of the menu ``menu_id`` to be the active one."""
    expect(page.locator(PROMPT)).to_have_attribute(
        "aria-activedescendant", f"{menu_id}-{index}"
    )
    expect(page.locator(f"#{menu_id}-{index}")).to_have_attribute(
        "aria-selected", "true"
    )


def test_the_at_menu_reopens_on_its_first_option(page: Any, site: Site) -> None:
    open_app(page, site.url)
    type_in(page, "@")
    expect(options(file_menu(page))).to_have_count(5)
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    active(page, "lv-file-menu", 2)
    # A space ends the token, Backspace goes back into it: a new opening,
    # from the list the chat keeps.
    page.keyboard.type(" ")
    no_menu(page)
    page.keyboard.press("Backspace")
    expect(options(file_menu(page))).to_have_count(5)
    active(page, "lv-file-menu", 0)
    # Esc, then out of the token and back in: the same.
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    active(page, "lv-file-menu", 2)
    page.keyboard.press("Escape")
    no_menu(page)
    page.keyboard.press("Home")
    page.keyboard.press("End")
    expect(options(file_menu(page))).to_have_count(5)
    active(page, "lv-file-menu", 0)


def test_a_command_picked_before_text_runs_and_leaves_the_text(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (the fixture)
) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    type_in(page, "/rev please focus on auth")
    page.keyboard.press("Home")
    for _ in range(4):
        page.keyboard.press("ArrowRight")
    expect(labels(slash_menu(page))).to_have_text(["/review"])
    page.keyboard.press("Enter")
    no_menu(page)
    # /review ran: its prompt went, and only it.
    sent = page.locator("#transcript .lv-turn.lv-user .lv-body")
    expect(sent).to_have_count(1)
    expect(sent).to_contain_text(
        "Review the current workspace's uncommitted code changes"
    )
    expect(sent).not_to_contain_text("please focus on auth")
    # The text after the name stays, for the next message; the caret at its
    # start, the focus in the composer.
    expect(prompt).to_have_value("please focus on auth")
    assert caret(page) == [0, 0]
    assert focused(page) == "prompt"
    idle(page)
    expect(prompt).to_have_value("please focus on auth")
    expect(page.locator("#send")).to_be_enabled()
    # It is the draft of the chat /review started, not of the next new chat.
    sid = wait_for_session(page)
    page.wait_for_function(
        "key => JSON.parse(localStorage.getItem(key) || '{}').text"
        " === 'please focus on auth'",
        arg=f"lovia-draft:{sid}",
    )
    page.keyboard.press("Control+Shift+O")
    expect(page.locator("#transcript")).not_to_contain_text("Review the current")
    expect(prompt).to_have_value("")
    page.locator(f'#sessions-list [data-id="{sid}"] .lv-session-main').click()
    expect(page.locator("#transcript")).to_contain_text("Review the current")
    expect(prompt).to_have_value("please focus on auth")


def test_the_composer_stays_a_textbox_that_names_the_open_list(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)

    def a_textbox_only() -> None:
        # A textarea may take no other role (ARIA in HTML), and a textbox
        # has no `aria-expanded` (ARIA 1.2): neither is ever set.
        expect(prompt).not_to_have_attribute("role", "combobox")
        assert prompt.get_attribute("role") is None
        assert prompt.get_attribute("aria-expanded") is None
        expect(page.get_by_role("combobox")).to_have_count(0)
        expect(page.get_by_role("textbox").and_(prompt)).to_have_count(1)
        expect(prompt).to_have_attribute("aria-autocomplete", "list")

    a_textbox_only()
    assert prompt.get_attribute("aria-controls") is None
    assert prompt.get_attribute("aria-activedescendant") is None
    type_in(page, "/")
    menu = slash_menu(page)
    expect(menu).to_be_visible()
    a_textbox_only()
    # While it shows: the list it controls, and its active option, both there.
    expect(prompt).to_have_attribute("aria-controls", "lv-skill-menu")
    expect(prompt).to_have_attribute("aria-activedescendant", "lv-skill-menu-0")
    expect(page.locator("#lv-skill-menu")).to_have_attribute("role", "listbox")
    expect(page.locator("#lv-skill-menu-0")).to_have_attribute("role", "option")
    page.keyboard.press("ArrowDown")
    expect(prompt).to_have_attribute("aria-activedescendant", "lv-skill-menu-1")
    # Closed: neither points at a list that is gone.
    page.keyboard.press("Escape")
    no_menu(page)
    a_textbox_only()
    assert prompt.get_attribute("aria-controls") is None
    assert prompt.get_attribute("aria-activedescendant") is None


def test_a_tall_composer_keeps_the_menu_in_the_window(page: Any, site: Site) -> None:
    page.set_viewport_size({"width": 1500, "height": 800})
    open_app(page, site.url)  # a new chat: the composer in the middle
    prompt = page.locator(PROMPT)
    prompt.fill("\n" * 12)
    prompt.evaluate("p => p.setSelectionRange(0, 0)")
    page.keyboard.type("/")
    menu = slash_menu(page)
    expect(options(menu)).to_have_count(6)
    # Its opening animation over: measured at its size, not scaled.
    menu.evaluate(
        "m => Promise.all(m.getAnimations().map(a => a.finished)).then(() => 0)"
    )
    box = page.locator(".lv-composer-inner").bounding_box()
    above = box["y"] - 14
    below = 800 - (box["y"] + box["height"]) - 14
    # Neither side has room for the whole menu.
    natural = menu.evaluate("m => Math.min(300, m.scrollHeight)")
    assert above < natural and below < natural, (above, below, natural)
    m = menu.bounding_box()
    # Inside the window, clear of the composer, on the side with more room.
    assert m["y"] >= 8 and m["y"] + m["height"] <= 792, m
    if above >= below:
        assert m["y"] + m["height"] <= box["y"], (m, box)
    else:
        assert m["y"] >= box["y"] + box["height"], (m, box)
    # Cut to that room, it scrolls: the last option can be reached and seen.
    assert menu.evaluate("m => m.scrollHeight > m.clientHeight")
    page.keyboard.press("ArrowUp")
    active(page, "lv-skill-menu", 5)
    last = options(menu).last.bounding_box()
    assert (
        last["y"] >= m["y"] and last["y"] + last["height"] <= m["y"] + m["height"] + 1
    )
    options(menu).last.click()
    expect(prompt).to_have_value("/summarize " + "\n" * 12)


def test_a_resize_keeps_the_active_option_of_a_cut_menu_in_view(
    page: Any,
    site: Site,
) -> None:
    page.set_viewport_size({"width": 1500, "height": 800})
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    prompt.fill("\n" * 12)
    prompt.evaluate("p => p.setSelectionRange(0, 0)")
    page.keyboard.type("/")
    menu = slash_menu(page)
    expect(options(menu)).to_have_count(6)
    page.keyboard.press("ArrowUp")  # the last, scrolled to
    active(page, "lv-skill-menu", 5)
    assert menu.evaluate("m => m.scrollTop > 0")
    # Placed anew, the menu is measured uncut: its scroll must come back.
    page.set_viewport_size({"width": 1500, "height": 790})
    settle(page)
    menu.evaluate(
        "m => Promise.all(m.getAnimations().map(a => a.finished)).then(() => 0)"
    )
    assert menu.evaluate("m => m.scrollHeight > m.clientHeight")
    m = menu.bounding_box()
    last = options(menu).last.bounding_box()
    assert last["y"] >= m["y"] - 1, (last, m)
    assert last["y"] + last["height"] <= m["y"] + m["height"] + 1, (last, m)


def test_a_new_chat_takes_its_own_draft_not_another_tabs(
    page: Any,
    site: Site,
) -> None:
    # Two tabs of one browser share the new-chat draft slot.
    other = page.context.new_page()
    open_app(page, site.url)
    open_app(other, site.url)
    slot = "lovia-draft:new"

    def stored(key: str, text: str) -> None:
        page.wait_for_function(
            "([key, text]) => JSON.parse(localStorage.getItem(key) || '{}').text"
            " === text",
            arg=[key, text],
        )

    # This tab sends its first message; the run is held before it is admitted.
    stream = HeldStream(page)
    type_in(page, "hello")
    page.keyboard.press("Enter")
    stream.caught()
    type_in(page, "more from this tab")
    stored(slot, "more from this tab")
    # Meanwhile the other tab writes its own new-chat draft over it.
    type_in(other, "the other tab's draft")
    stored(slot, "the other tab's draft")
    stream.release()
    sid = wait_for_session(page)
    idle(page)
    # This chat keeps what its box holds; the other tab's draft stays its own.
    stored(f"lovia-draft:{sid}", "more from this tab")
    stored(slot, "the other tab's draft")
    expect(page.locator(PROMPT)).to_have_value("more from this tab")
    expect(other.locator(PROMPT)).to_have_value("the other tab's draft")
