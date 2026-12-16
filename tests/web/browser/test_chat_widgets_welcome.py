"""An empty chat's welcome (``chat/chat-welcome.js``): the default one, a
deployer's own with its example prompts, when it goes and comes back, and
the first-run setup that stands in for it while the server has no model.

Three servers: ``lovia web`` configured and not, and a two-agent app with a
welcome of its own (``_chat_widgets_site.py``). Skipped without
``playwright``.
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from lovia.web.config.storage import display_path

from ._chat_widgets_site import (
    Model,
    Site,
    chat,
    config,
    fresh_model,  # noqa: F401  (a fixture)
    idle,
    model,  # noqa: F401  (a fixture)
    open_app,
    seed_chats,
    send,
    serving_agents,
    serving_site,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)

pytestmark = pytest.mark.browser
WELCOME = '#transcript [data-part="welcome"]'


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("welcome"), config(model.url)) as s:
        yield s


@pytest.fixture(scope="module")
def bare(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory.mktemp("welcome-bare"), None) as s:
        yield s


@pytest.fixture(scope="module")
def custom(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple]:
    root = tmp_path_factory.mktemp("welcome-custom")
    with serving_agents(root) as url:
        yield url, root


@pytest.fixture
def page(browser: Any) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def test_a_new_chat_is_welcomed(page: Any, site: Site) -> None:
    open_app(page, site.url)
    welcome = page.locator(WELCOME)
    expect(welcome.locator("h2")).to_have_text("What are we working on today?")
    expect(welcome.locator("p")).to_have_text(
        "Write code, research a topic, find inspiration — hand any of it to me."
    )
    expect(welcome.locator(".lv-empty-example")).to_have_count(0)
    expect(page.locator(".lv-setup-hero")).to_have_count(0)


def test_the_welcome_goes_with_the_first_message(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    expect(page.locator(WELCOME)).to_be_visible()
    send(page, "hello")
    expect(page.locator(WELCOME)).to_have_count(0)
    idle(page)
    expect(page.locator(WELCOME)).to_have_count(0)


def test_the_welcome_comes_back_with_a_new_chat(page: Any, site: Site) -> None:
    ids = site.chats(chat("Old talk"))
    open_app(page, site.url, ids["Old talk"])
    expect(page.locator(WELCOME)).to_have_count(0)
    expect(page.locator("#transcript")).to_contain_text("Answer on Old talk.")
    page.evaluate("() => window.lovia.newChat()")
    welcome = page.locator(WELCOME)
    expect(welcome.locator("h2")).to_have_text("What are we working on today?")
    expect(page.locator("#transcript")).not_to_contain_text("Old talk")
    expect(page.locator("#empty-state")).to_have_count(1)


def test_a_late_history_does_not_replace_the_welcome_shown_since(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Slow to load"))
    open_app(page, site.url)
    release = held(page, f"**/api/sessions/{ids['Slow to load']}*")
    page.evaluate("id => { window.lovia.openChat(id); }", ids["Slow to load"])
    page.evaluate("() => window.lovia.newChat()")
    release()
    expect(page.locator(WELCOME).locator("h2")).to_have_text(
        "What are we working on today?"
    )
    expect(page.locator("#transcript")).not_to_contain_text("Slow to load")
    expect(page.locator("#chat-title")).to_have_text("New chat")


def test_a_deployers_welcome_and_its_examples(page: Any, custom: tuple) -> None:
    url, root = custom
    ids = seed_chats(root, str(root / "chat.db"), (chat("Kept", agent="alpha"),))
    open_app(page, url)
    welcome = page.locator(WELCOME)
    expect(welcome.locator("h2")).to_have_text("Ask the docs")
    expect(welcome.locator("li")).to_have_text(
        ["Search the manual", "Explain an error"]
    )
    examples = welcome.locator(".lv-empty-example")
    expect(examples).to_have_text(["What is lovia?", "How do I start?"])
    streams: list = []
    page.on(
        "request",
        lambda r: streams.append(r.url) if "/api/chat" in r.url else None,
    )
    # An example fills the composer for editing; it sends nothing.
    examples.nth(1).click()
    expect(page.locator("#prompt")).to_have_value("How do I start?")
    expect(page.locator(WELCOME)).to_be_visible()
    assert streams == []
    # Restored from its template, the same welcome, examples working.
    page.evaluate("id => window.lovia.openChat(id)", ids["Kept"])
    expect(page.locator(WELCOME)).to_have_count(0)
    page.evaluate("() => window.lovia.newChat()")
    expect(welcome.locator("h2")).to_have_text("Ask the docs")
    expect(welcome.locator("li")).to_have_text(
        ["Search the manual", "Explain an error"]
    )
    page.fill("#prompt", "")
    examples.nth(0).click()
    expect(page.locator("#prompt")).to_have_value("What is lovia?")


def test_a_server_with_no_model_shows_the_setup_instead(page: Any, bare: Site) -> None:
    open_app(page, bare.url)
    hero = page.locator("#transcript .lv-setup-hero")
    expect(hero.locator("h2")).to_have_text("Connect your first model")
    # The file this server reads, not the default home's.
    expect(hero.locator(".lv-setup-hero-alt")).to_have_text(
        f"Or hand-edit {display_path(bare.home / 'config.json')}"
    )
    expect(page.locator(WELCOME)).to_have_count(0)
    hero.get_by_role("button", name="Configure a model").click()
    dialog = page.locator("dialog[open]")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("tab", name="Models")).to_have_attribute(
        "aria-selected", "true"
    )
    # On the form at once; Escape is its Back, the next one closes Settings.
    expect(dialog.get_by_label("Base URL", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_contain_text("No models configured yet.")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    # Still no model: a new chat is the setup again.
    page.evaluate("() => window.lovia.newChat()")
    expect(page.locator("#transcript .lv-setup-hero")).to_have_count(1)
    expect(page.locator(WELCOME)).to_have_count(0)


def test_a_server_with_no_model_is_not_asked_what_it_cannot_serve(
    page: Any, bare: Site
) -> None:
    errors: list = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    failed: list = []
    page.on("response", lambda r: failed.append(r.url) if r.status >= 400 else None)
    open_app(page, bare.url)
    expect(page.locator("#transcript .lv-setup-hero")).to_have_count(1)
    page.evaluate("() => window.lovia.newChat()")  # asks for its project again
    expect(page.locator("#transcript .lv-setup-hero")).to_have_count(1)
    # No directory to pick, no project's servers: no agent to ask for. (One
    # more round trip, so the answers to what was asked before are in.)
    page.evaluate("() => fetch('/api/info').then(r => r.json())")
    assert failed == []
    assert errors == []
