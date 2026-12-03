"""The model chip as a Preact component draws it: the modules it needs load
by relative path, an open menu is redrawn with what changed, a new chat's pick
survives the chat getting its id, and nothing throws on the way.
``test_model_picker.py`` pins the rest.

The one message sent goes to a model at a closed port, so no model answers.
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
    new_page,
)
from .test_model_picker import CHAT, CHIP, OTHER, pick, url  # noqa: F401  (url: a fixture)

pytestmark = pytest.mark.browser


@pytest.fixture
def page(browser: Any, url: str) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        errors: list[str] = []
        fresh.on("pageerror", lambda e: errors.append(str(e)))
        fresh.on(
            "console",
            lambda m: errors.append(m.text) if m.type == "error" else None,
        )
        fresh.errors = errors
        yield fresh


def test_the_chip_loads_its_modules_by_relative_path(
    page: Any,
    url: str,  # noqa: F811  (the fixture)
) -> None:
    loaded: list[str] = []
    page.on("response", lambda r: loaded.append(r.url) if r.ok else None)
    load(page, f"{url}?session={CHAT}")
    expect(page.locator(CHIP)).to_have_text("Alpha")
    names = {u.rsplit("/", 1)[-1].split("?")[0] for u in loaded if "/vendor/" in u}
    assert {"preact.js", "preact-hooks.js"} <= names
    assert not [n for n in names if "signals" in n]
    # The chip has a container of its own, and nothing else is in it.
    assert page.evaluate(
        "() => [...document.querySelector('.lv-model-chip-root').children].map(e => e.id)"
    ) == ["model-chip"]
    assert page.errors == []


def test_an_open_menu_shows_a_change_of_default(
    page: Any,
    url: str,  # noqa: F811  (the fixture)
) -> None:
    # The change is heard on the event stream: open before the change is made.
    with page.expect_response(lambda r: "/api/events" in r.url):
        load(page, f"{url}?session={CHAT}")
    page.click("#model-chip")
    rows = page.locator(".lv-model-chip-menu [role=menuitemradio]")
    expect(rows.nth(0)).to_contain_text("Default")
    roles = """(chat) => window.lovia.fetch('/api/config/roles', {
        method: 'PUT',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ chat }),
    })"""
    page.evaluate(roles, "beta")  # as Settings does, from another tab
    try:
        expect(rows.nth(1)).to_contain_text("Default")
        expect(rows.nth(1)).to_have_attribute("aria-checked", "true")
        expect(page.locator(CHIP)).to_have_text("Beta")
    finally:
        page.evaluate(roles, "alpha")
    expect(rows.nth(0)).to_have_attribute("aria-checked", "true")
    assert page.errors == []


def test_a_new_chats_pick_holds_when_its_first_message_makes_the_chat(
    page: Any,
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    pick(page, "Beta")
    expect(page.locator(CHIP)).to_have_text("Beta")
    page.fill("#prompt", "hello")
    page.keyboard.press("Enter")
    page.wait_for_function("() => /[?&]session=/.test(location.search)")
    expect(page.locator(CHIP)).to_have_text("Beta")
    chat = page.evaluate("() => new URLSearchParams(location.search).get('session')")
    assert chat not in (CHAT, OTHER)
    page.wait_for_function(
        """(id) => window.lovia.fetch('/api/sessions/' + id)
            .then(r => r.json()).then(d => d.model === 'beta')""",
        arg=chat,
    )
    page.evaluate("id => window.lovia.openSession(id)", CHAT)
    expect(page.locator(CHIP)).to_have_text("Alpha")
    page.evaluate("id => window.lovia.openSession(id)", chat)
    expect(page.locator(CHIP)).to_have_text("Beta")
    page.click("#model-chip")
    expect(page.locator(".lv-model-chip-menu [aria-checked=true]")).to_contain_text(
        "Beta"
    )
    # At once: the menu listens from the moment it shows, not a frame later.
    page.keyboard.press("Escape")
    expect(page.locator(".lv-model-chip-menu")).to_have_count(0)
    expect(page.locator("#model-chip")).to_have_attribute("aria-expanded", "false")
    page.click("#model-chip")
    page.mouse.click(5, 5)  # outside it
    expect(page.locator(".lv-model-chip-menu")).to_have_count(0)
    # The model at a closed port fails the run: that is said, not thrown.
    assert [e for e in page.errors if "Failed to load resource" not in e] == []
