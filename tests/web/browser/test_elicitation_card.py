"""The card for what an MCP server asks mid-call (``chat/elicitation-card.js``):
a form filled in and sent with Enter, declined, found again after a reload,
a link opened in a new tab, and a form the page cannot draw.

``elicitation_app.py``. Skipped without ``playwright``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

import pytest

pytest.importorskip("mcp")

from ._chat_widgets_site import idle, open_app, send, wait_for_session  # noqa: E402
from ._harness import (  # noqa: E402
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
    serving,
)

pytestmark = pytest.mark.browser
APP = Path(__file__).with_name("elicitation_app.py")
CARD = "#transcript .lv-elicit"
HEAD = f"{CARD} .lv-question-head"


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    root = tmp_path_factory.mktemp("elicitation")
    with serving(lambda port: [str(APP), str(port), str(root / "chat.db")], root) as u:
        yield u


@pytest.fixture
def page(browser: Any, url: str) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        open_app(fresh, url)
        yield fresh


def _heard(page: Any) -> dict[str, Any]:
    """What the server was told, as its tool's result says."""
    result = page.evaluate(
        """async () => {
            const id = window.lovia.state.sessionId;
            const chat = await (await fetch(`/api/sessions/${id}`)).json();
            return chat.entries.filter(m => m.role === 'tool').at(-1).content;
        }"""
    )
    return json.loads(result)


def test_a_form_is_filled_in_and_sent_with_enter(page: Any) -> None:
    send(page, "form")
    expect(page.locator(HEAD)).to_have_text("stub needs your input")
    expect(page.locator(f"{CARD} .lv-question-text")).to_have_text(
        "Which build should I test?"
    )
    version = page.get_by_label("Version")
    expect(version).to_have_value("1.4.2")  # the server's default, filled in
    expect(version).to_be_focused()  # the composer was empty: the card takes the keys
    expect(page.get_by_label("staging")).to_be_checked()
    expect(page.get_by_label("Unit")).to_be_checked()

    # A required field left empty: the browser says so, and nothing is sent.
    version.fill("")
    version.press("Enter")
    assert version.evaluate("el => el.validity.valueMissing")
    expect(page.locator(f"{CARD}.lv-resolved")).to_have_count(0)

    version.fill("2.0.0")
    page.get_by_label("production").check()
    page.get_by_label("End to end").check()
    page.get_by_label("Fail fast").check()
    version.press("Enter")
    expect(page.locator(HEAD)).to_have_text("stub · ✓ Submitted")
    expect(page.locator(f"{CARD} .lv-question-answer")).to_have_text(
        "Version: 2.0.0\nEnvironment: production\n"
        "Suites: Unit, End to end\nFail fast: Yes",
        use_inner_text=True,
    )
    expect(page.locator(f"{CARD} input")).to_have_count(0)
    idle(page)
    assert _heard(page) == {
        "action": "accept",
        "content": {
            "version": "2.0.0",
            "env": "production",
            "suites": ["unit", "e2e"],
            "fail_fast": True,
        },
    }


def test_declining_tells_the_server_so(page: Any) -> None:
    send(page, "form")
    page.locator(f"{CARD} .lv-elicit-decline").click()
    expect(page.locator(HEAD)).to_have_text("stub · ✕ Declined")
    expect(page.locator(f"{CARD} .lv-question-answer")).to_have_count(0)
    idle(page)
    assert _heard(page) == {"action": "decline"}


def test_a_reload_finds_the_card_and_a_stop_closes_it(page: Any, url: str) -> None:
    send(page, "form")
    expect(page.locator(CARD)).to_have_count(1)
    open_app(page, url, wait_for_session(page))
    expect(page.locator(CARD)).to_have_count(1)
    expect(page.locator(HEAD)).to_have_text("stub needs your input")
    expect(page.get_by_label("Version")).to_have_value("1.4.2")

    page.click("#stop")
    expect(page.locator(HEAD)).to_have_text("stub · Expired")
    expect(page.locator(f"{CARD} .lv-question-answer")).to_have_text(
        "The run was stopped"
    )
    idle(page)


def test_a_link_is_shown_whole_and_opened_in_a_new_tab(page: Any, url: str) -> None:
    send(page, "link")
    expect(page.locator(HEAD)).to_have_text("stub needs you to open a link")
    host = url.removeprefix("http://").rstrip("/")
    shown = page.locator(f"{CARD} .lv-elicit-url")
    expect(shown).to_have_text(f"{url}healthz?state=8f3a")
    expect(shown.locator("b")).to_have_text(host)
    expect(page.locator(f"{CARD} .lv-elicit-warn")).to_be_hidden()
    button = page.locator(f"{CARD} .lv-elicit-submit")
    expect(button).to_have_text(f"Open {host}")
    expect(button).not_to_be_focused()  # an Enter must not open a page

    with page.expect_popup() as opened:
        button.click()
    assert opened.value.url == f"{url}healthz?state=8f3a"
    assert opened.value.evaluate("() => window.opener") is None
    # The stub's call ends as soon as it hears: the card folds with it.
    expect(page.locator(HEAD)).to_have_text("stub · ✓ Opened")
    idle(page)
    assert _heard(page) == {"action": "accept"}


def test_a_form_the_page_cannot_draw_can_only_be_declined(page: Any) -> None:
    send(page, "nested")
    expect(page.locator(HEAD)).to_have_text("stub: its form can’t be shown")
    expect(page.locator(f"{CARD} .lv-question-text")).to_have_text(
        "What it asks for can’t be shown here. You can only decline."
    )
    expect(page.locator(f"{CARD} .lv-elicit-submit")).to_have_count(0)
    page.locator(f"{CARD} .lv-elicit-decline").click()
    expect(page.locator(HEAD)).to_have_text("stub · ✕ Declined")
    idle(page)
