"""The composer's permission-mode chip (``chat/composer/workspace-mode.js``): what a
new chat starts in and carries with its first message, switching an open
chat's mode (and what the server is told), a switch mid-run, another tab's
switch, a failed or late answer, and Settings changing the default.

``lovia web`` on a model stub in this process (``_chat_widgets_site.py``).
Skipped without ``playwright``.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import (
    Model,
    Site,
    Step,
    chat,
    config,
    fresh_model,  # noqa: F401  (a fixture)
    idle,
    model,  # noqa: F401  (a fixture)
    open_app,
    send,
    serving_site,
    settle,
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)
from .test_sidebar import EVENTS_OPEN, events_open

pytestmark = pytest.mark.browser
CHIP = "#mode-chip"
LABEL = "#mode-chip .lv-model-chip-label"
VIEW, EDIT, FULL = "View only", "Edit in workspace", "Full access"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("mode"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        yield fresh


def menu(page: Any) -> Any:
    return page.locator(".lv-mode-menu", has_text="Permission mode")


def pick(page: Any, label: str) -> None:
    page.click(CHIP)
    menu(page).get_by_role("menuitemradio", name=label).click()


def patches(page: Any) -> list:
    sent: list = []
    page.on(
        "request",
        lambda r: sent.append(r.post_data_json) if r.method == "PATCH" else None,
    )
    return sent


def stored_mode(site: Site, chat_id: str) -> Any:
    return site.api("GET", f"/api/sessions/{chat_id}")["workspace_mode"]


def test_a_new_chat_offers_the_modes_and_starts_in_the_default(
    page: Any, site: Site
) -> None:
    open_app(page, site.url)
    expect(page.locator(LABEL)).to_have_text(EDIT)
    expect(page.locator(CHIP)).to_have_attribute("title", f"Permission mode: {EDIT}")
    page.click(CHIP)
    expect(page.locator(CHIP)).to_have_attribute("aria-expanded", "true")
    expect(menu(page)).to_contain_text("Permission mode for the new chat")
    items = menu(page).get_by_role("menuitemradio")
    expect(items).to_have_count(3)
    expect(items.locator(".lv-model-chip-item-name")).to_have_text([VIEW, EDIT, FULL])
    expect(items.nth(1)).to_have_attribute("aria-checked", "true")
    expect(items.nth(1)).to_be_focused()
    expect(items.nth(0)).to_contain_text("No writes, no commands")
    page.keyboard.press("Escape")
    expect(menu(page)).to_have_count(0)
    expect(page.locator(CHIP)).to_have_attribute("aria-expanded", "false")
    expect(page.locator(CHIP)).to_be_focused()
    page.click(CHIP)
    page.mouse.click(5, 5)  # outside it
    expect(menu(page)).to_have_count(0)


def test_a_new_chats_pick_goes_with_its_first_message(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    sent = patches(page)
    streams: list = []
    page.on(
        "request",
        lambda r: (
            streams.append(r.post_data_json) if "/api/chat/stream" in r.url else None
        ),
    )
    pick(page, VIEW)
    expect(page.locator(LABEL)).to_have_text(VIEW)
    expect(menu(page)).to_have_count(0)
    assert sent == []  # no chat yet: nothing to tell the server
    send(page, "hello")
    chat_id = wait_for_session(page)
    idle(page)
    assert streams[0]["workspace_mode"] == "readonly"
    expect(page.locator(LABEL)).to_have_text(VIEW)
    assert stored_mode(site, chat_id) == "readonly"
    page.click(CHIP)
    expect(menu(page)).to_contain_text("Permission mode for this chat")
    page.keyboard.press("Escape")
    # Back to a new chat: the pick was for the chat it started.
    page.evaluate("() => window.lovia.newChat()")
    expect(page.locator(LABEL)).to_have_text(EDIT)


def test_new_chat_on_a_new_chat_forgets_its_pick(page: Any, site: Site) -> None:
    open_app(page, site.url)
    pick(page, FULL)
    expect(page.locator(LABEL)).to_have_text(FULL)
    page.evaluate("() => window.lovia.newChat()")
    expect(page.locator(LABEL)).to_have_text(EDIT)


def test_a_scripts_state_follows_the_mode_picked(page: Any, site: Site) -> None:
    open_app(page, site.url)
    assert page.evaluate("() => lovia.state.mode") == "coding"
    assert isinstance(page.evaluate("() => lovia.state.model"), str)
    page.evaluate(
        "() => { window.modes = []; lovia.on('state', (s) => modes.push(s.mode)); }"
    )
    pick(page, FULL)  # a new chat's pick: the page tells no one else
    page.wait_for_function("() => modes.includes('trusted')")
    assert page.evaluate("() => lovia.state.mode") == "trusted"


def test_switching_an_open_chats_mode_saves_it(page: Any, site: Site) -> None:
    ids = site.chats(chat("Switch me"))
    open_app(page, site.url, ids["Switch me"])
    expect(page.locator(LABEL)).to_have_text(EDIT)
    sent = patches(page)
    pick(page, FULL)
    toast = page.locator(".lv-toast", has_text="Switched to")
    expect(toast).to_have_text(f"Switched to “{FULL}”")
    expect(page.locator(LABEL)).to_have_text(FULL)
    assert sent == [{"workspace_mode": "trusted"}]
    assert stored_mode(site, ids["Switch me"]) == "trusted"
    open_app(page, site.url, ids["Switch me"])  # from the server
    expect(page.locator(LABEL)).to_have_text(FULL)
    page.click(CHIP)
    checked = menu(page).locator("[aria-checked=true]")
    expect(checked).to_have_attribute("aria-label", FULL)


def test_picking_the_mode_shown_still_asks_the_server(page: Any, site: Site) -> None:
    ids = site.chats(chat("Same"))
    open_app(page, site.url, ids["Same"])
    sent = patches(page)
    pick(page, EDIT)
    expect(page.locator(".lv-toast", has_text="Switched to")).to_be_visible()
    assert sent == [{"workspace_mode": "coding"}]


def test_each_chat_shows_its_own_mode(page: Any, site: Site) -> None:
    ids = site.chats(chat("Viewer"), chat("Editor"))
    site.api("PATCH", f"/api/sessions/{ids['Viewer']}", {"workspace_mode": "readonly"})
    open_app(page, site.url, ids["Viewer"])
    expect(page.locator(LABEL)).to_have_text(VIEW)
    page.evaluate("id => window.lovia.openChat(id)", ids["Editor"])
    expect(page.locator("#chat-title")).to_have_text("Editor")
    expect(page.locator(LABEL)).to_have_text(EDIT)
    page.evaluate("id => window.lovia.openChat(id)", ids["Viewer"])
    expect(page.locator(LABEL)).to_have_text(VIEW)


def test_a_failed_switch_says_so_and_keeps_the_mode(page: Any, site: Site) -> None:
    ids = site.chats(chat("Refused"))
    open_app(page, site.url, ids["Refused"])
    expect(page.locator(LABEL)).to_have_text(EDIT)
    page.route(
        f"**/api/sessions/{ids['Refused']}",
        lambda route: (
            route.abort() if route.request.method == "PATCH" else route.continue_()
        ),
    )
    pick(page, VIEW)
    expect(page.locator(".lv-toast.lv-toast-error")).to_be_visible()
    expect(page.locator(LABEL)).to_have_text(EDIT)
    assert stored_mode(site, ids["Refused"]) is None


def test_a_switch_answered_after_leaving_the_chat_is_kept_for_it(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Left"), chat("Went to"))
    open_app(page, site.url, ids["Left"])
    expect(page.locator(LABEL)).to_have_text(EDIT)
    release = held(page, f"**/api/sessions/{ids['Left']}")
    pick(page, VIEW)
    page.evaluate("id => window.lovia.openChat(id)", ids["Went to"])
    expect(page.locator("#chat-title")).to_have_text("Went to")
    release()
    # The answer is the other chat's: this one's chip and no word of it.
    expect(page.locator(LABEL)).to_have_text(EDIT)
    expect(page.locator(".lv-toast", has_text="Switched to")).to_have_count(0)
    page.evaluate("id => window.lovia.openChat(id)", ids["Left"])
    expect(page.locator(LABEL)).to_have_text(VIEW)


def test_another_tabs_switch_reaches_the_chip(page: Any, site: Site) -> None:
    ids = site.chats(chat("Shared"))
    open_app(page, site.url, ids["Shared"])
    events_open(page)
    expect(page.locator(LABEL)).to_have_text(EDIT)
    site.api("PATCH", f"/api/sessions/{ids['Shared']}", {"workspace_mode": "trusted"})
    expect(page.locator(LABEL)).to_have_text(FULL)


def test_a_switch_mid_run_says_it_reaches_the_reply_in_progress(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = threading.Event()
    model.steps = [Step(gate=gate)]
    open_app(page, site.url)
    send(page, "hello")
    chat_id = wait_for_session(page)
    pick(page, FULL)
    expect(page.locator(".lv-toast", has_text="Switched to")).to_have_text(
        f"Switched to “{FULL}” — the reply in progress uses it now"
    )
    gate.set()
    idle(page)
    assert stored_mode(site, chat_id) == "trusted"


def test_out_of_view_only_mid_run_says_tools_wait_for_the_next_reply(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = threading.Event()
    model.steps = [Step(gate=gate)]
    open_app(page, site.url)
    pick(page, VIEW)
    send(page, "hello")
    wait_for_session(page)
    expect(page.locator(LABEL)).to_have_text(VIEW)
    pick(page, EDIT)
    expect(page.locator(".lv-toast", has_text="Switched to")).to_have_text(
        f"Switched to “{EDIT}” — editing files and running commands start "
        "with the next reply"
    )
    gate.set()
    idle(page)


def test_a_new_chat_follows_the_default_set_in_settings_unless_picked(
    page: Any, site: Site
) -> None:
    open_app(page, site.url)
    events_open(page)
    expect(page.locator(LABEL)).to_have_text(EDIT)
    try:
        site.api("PUT", "/api/config/assistant", {"mode": "readonly"})
        expect(page.locator(LABEL)).to_have_text(VIEW)
        pick(page, FULL)
        with page.expect_response(lambda r: r.url.endswith("/api/agents")) as got:
            site.api("PUT", "/api/config/assistant", {"mode": "coding"})
        got.value.finished()
        settle(page)
        expect(page.locator(LABEL)).to_have_text(FULL)  # picked: it stays
    finally:
        site.api("PUT", "/api/config/assistant", {"mode": "coding"})


def test_the_menu_answers_the_arrow_keys_and_tab_leaves_it_closed(
    page: Any, site: Site
) -> None:
    open_app(page, site.url)
    page.focus(CHIP)
    page.keyboard.press("Enter")
    items = menu(page).get_by_role("menuitemradio")
    expect(items.nth(1)).to_be_focused()  # the mode in effect
    page.keyboard.press("ArrowDown")
    expect(items.nth(2)).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(items.nth(0)).to_be_focused()  # round to the top
    page.keyboard.press("ArrowUp")
    expect(items.nth(2)).to_be_focused()
    page.keyboard.press("Home")
    expect(items.nth(0)).to_be_focused()
    page.keyboard.press("End")
    expect(items.nth(2)).to_be_focused()
    # Tab closes it and moves on from the chip, as if it had not been open.
    page.keyboard.press("Tab")
    expect(menu(page)).to_have_count(0)
    expect(page.locator(CHIP)).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#model-chip")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator(CHIP)).to_be_focused()
    page.keyboard.press("Enter")
    expect(items.nth(1)).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(menu(page)).to_have_count(0)
    expect(page.locator(CHIP)).not_to_be_focused()
    # The arrow keys are the menu's only while it is open.
    page.focus("#prompt")
    page.keyboard.type("ab")
    page.keyboard.press("Home")
    page.keyboard.type("x")
    expect(page.locator("#prompt")).to_have_value("xab")


def test_a_pick_gives_the_focus_back_to_the_chip(page: Any, site: Site) -> None:
    ids = site.chats(chat("Picked"))
    open_app(page, site.url)
    page.focus(CHIP)
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")  # a new chat's
    expect(menu(page)).to_have_count(0)
    expect(page.locator(CHIP)).to_be_focused()
    open_app(page, site.url, ids["Picked"])
    pick(page, FULL)  # an open chat's
    expect(page.locator(".lv-toast", has_text="Switched to")).to_be_visible()
    expect(page.locator(CHIP)).to_be_focused()


def test_a_failed_switch_names_the_chat_it_was_for(page: Any, site: Site) -> None:
    ids = site.chats(chat("Offline"), chat("Elsewhere"))
    open_app(page, site.url, ids["Offline"])
    expect(page.locator(LABEL)).to_have_text(EDIT)
    patch = f"**/api/sessions/{ids['Offline']}"
    refused = {"detail": {"code": "mode_not_offered", "message": "Not offered here"}}
    page.route(
        patch,
        lambda route: (
            route.fulfill(status=409, json=refused)
            if route.request.method == "PATCH"
            else route.continue_()
        ),
    )
    pick(page, VIEW)
    errors = page.locator(".lv-toast.lv-toast-error")
    # The server's own reason stays in what is said.
    expect(errors).to_have_text(
        ["Couldn’t change the mode of this chat: Not offered here"]
    )
    page.unroute(patch)
    # Failed after the chat was left: said by its title, on the chat now open.
    waiting: list = []
    page.route(
        patch,
        lambda route: (
            waiting.append(route)
            if route.request.method == "PATCH"
            else route.continue_()
        ),
    )
    pick(page, VIEW)
    page.evaluate("id => window.lovia.openChat(id)", ids["Elsewhere"])
    expect(page.locator("#chat-title")).to_have_text("Elsewhere")
    assert waiting, "the switch was not asked for"
    waiting.pop().abort()
    expect(errors.last).to_have_text(
        re.compile(r"^Couldn’t change the mode of “Offline”: ")
    )
    expect(page.locator(LABEL)).to_have_text(EDIT)
