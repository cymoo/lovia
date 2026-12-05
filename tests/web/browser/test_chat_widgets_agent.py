"""The composer's agent chip (``chat/composer/agent-chip.js``), shown where a server
serves more than one agent: a new chat picks its agent there and its first
message goes with it; an opened chat names its own and cannot change it; a
new chat starts on the agent of the latest chat; a chat whose agent is gone
says so and runs on the default.

A ``create_app`` with agents "alpha" and "beta" on scripted models
(``_chat_widgets_site.py``). Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import (
    chat,
    idle,
    open_app,
    seed_chats,
    send,
    serving_agents,
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
CHIP = "#agent-chip"
LABEL = "#agent-chip .lv-model-chip-label"
FIXED = re.compile(r"\blv-chip-fixed\b")


class App:
    def __init__(self, url: str, root: Path) -> None:
        self.url, self.root = url, root

    def chats(self, *chats: dict) -> dict:
        """Add ``chats`` (later ones newer) to the app's database."""
        return seed_chats(self.root, str(self.root / "chat.db"), chats)

    def detail(self, page: Any, chat_id: str) -> Any:
        return page.request.get(f"{self.url}api/sessions/{chat_id}").json()


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[App]:
    root = tmp_path_factory.mktemp("agents")
    with serving_agents(root) as url:
        yield App(url, root)


@pytest.fixture
def page(browser: Any, app: App) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh
        # Each test starts from no chats.
        fresh.request.delete(f"{app.url}api/sessions")


def menu(page: Any) -> Any:
    return page.locator(".lv-mode-menu", has_text="Agent for the new chat")


def test_a_new_chat_picks_its_agent_and_sends_with_it(page: Any, app: App) -> None:
    open_app(page, app.url)
    chip = page.locator(CHIP)
    expect(page.locator(LABEL)).to_have_text("alpha")  # the first served
    expect(chip).to_have_attribute("title", "Agent: alpha")
    expect(chip).to_have_attribute("aria-disabled", "false")
    expect(chip).not_to_have_class(FIXED)
    chip.click()
    expect(chip).to_have_attribute("aria-expanded", "true")
    items = menu(page).get_by_role("menuitemradio")
    expect(items.locator(".lv-model-chip-item-name")).to_have_text(["alpha", "beta"])
    expect(items.nth(0)).to_have_attribute("aria-checked", "true")
    expect(items.nth(0)).to_be_focused()
    streams: list = []
    page.on(
        "request",
        lambda r: (
            streams.append(r.post_data_json) if "/api/chat/stream" in r.url else None
        ),
    )
    items.nth(1).click()
    expect(menu(page)).to_have_count(0)
    expect(chip).to_have_attribute("aria-expanded", "false")
    expect(page.locator(LABEL)).to_have_text("beta")
    expect(page.locator("#prompt")).to_be_focused()
    send(page, "hello")
    chat_id = wait_for_session(page)
    idle(page)
    assert streams[0]["agent"] == "beta"
    assert app.detail(page, chat_id)["agent"] == "beta"
    # The chat keeps it: the chip only names it now.
    expect(page.locator(LABEL)).to_have_text("beta")
    expect(chip).to_have_class(FIXED)
    expect(chip).to_have_attribute("aria-disabled", "true")
    expect(chip).to_have_attribute(
        "title", "This chat runs on “beta”; a chat keeps its agent once started"
    )
    chip.click(force=True)  # aria-disabled: a click still reaches it
    expect(menu(page)).to_have_count(0)
    expect(chip).to_have_attribute("aria-expanded", "false")


def test_the_menu_closes_on_escape_and_outside(page: Any, app: App) -> None:
    open_app(page, app.url)
    page.click(CHIP)
    expect(menu(page)).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu(page)).to_have_count(0)
    expect(page.locator(CHIP)).to_be_focused()
    page.click(CHIP)
    page.mouse.click(5, 5)
    expect(menu(page)).to_have_count(0)
    page.click(CHIP)
    page.click(CHIP)  # the chip closes its own menu
    expect(menu(page)).to_have_count(0)


def test_the_menu_answers_the_arrow_keys_and_tab_leaves_it_closed(
    page: Any, app: App
) -> None:
    open_app(page, app.url)
    page.fill("#prompt", "hi")  # Send, after the chip, takes a Tab
    chip = page.locator(CHIP)
    chip.focus()
    page.keyboard.press("Enter")
    items = menu(page).get_by_role("menuitemradio")
    expect(items.nth(0)).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(items.nth(1)).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(items.nth(0)).to_be_focused()  # round to the top
    page.keyboard.press("End")
    expect(items.nth(1)).to_be_focused()
    page.keyboard.press("Home")
    expect(items.nth(0)).to_be_focused()
    # Tab closes it and moves on from the chip.
    page.keyboard.press("Tab")
    expect(menu(page)).to_have_count(0)
    expect(chip).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#send")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(chip).to_be_focused()


def test_an_opened_chat_names_its_own_agent(page: Any, app: App) -> None:
    ids = app.chats(chat("On alpha", agent="alpha"), chat("On beta", agent="beta"))
    open_app(page, app.url, ids["On alpha"])
    expect(page.locator(LABEL)).to_have_text("alpha")
    expect(page.locator(CHIP)).to_have_class(FIXED)
    page.evaluate("id => window.lovia.openSession(id)", ids["On beta"])
    expect(page.locator("#chat-title")).to_have_text("On beta")
    expect(page.locator(LABEL)).to_have_text("beta")
    page.evaluate("id => window.lovia.openSession(id)", ids["On alpha"])
    expect(page.locator(LABEL)).to_have_text("alpha")


def test_a_new_chat_starts_on_the_latest_chats_agent(page: Any, app: App) -> None:
    app.chats(chat("Older", agent="alpha"), chat("Newer", agent="beta"))
    open_app(page, app.url)
    expect(page.locator(LABEL)).to_have_text("beta")
    page.click(CHIP)
    expect(menu(page).locator("[aria-checked=true]")).to_contain_text("beta")
    page.keyboard.press("Escape")


def test_a_pick_lasts_until_the_next_new_chat(page: Any, app: App) -> None:
    ids = app.chats(chat("On alpha", agent="alpha"))
    open_app(page, app.url)
    expect(page.locator(LABEL)).to_have_text("alpha")
    page.click(CHIP)
    menu(page).get_by_role("menuitemradio", name="beta").click()
    expect(page.locator(LABEL)).to_have_text("beta")
    page.evaluate("id => window.lovia.openSession(id)", ids["On alpha"])
    expect(page.locator(LABEL)).to_have_text("alpha")
    page.evaluate("() => window.lovia.newChat()")
    expect(page.locator(LABEL)).to_have_text("alpha")
    expect(page.locator(CHIP)).not_to_have_class(FIXED)


def test_a_chat_whose_agent_is_gone_says_so_and_runs_on_the_default(
    page: Any, app: App
) -> None:
    ids = app.chats(chat("Orphan", agent="gamma"))
    open_app(page, app.url, ids["Orphan"])
    expect(page.locator(".lv-toast")).to_contain_text(
        "This chat’s agent “gamma” was deleted; “alpha” carries on"
    )
    expect(page.locator(LABEL)).to_have_text("alpha")
    expect(page.locator(CHIP)).to_have_class(FIXED)
