"""How full the model's context is (``chat/composer/chat-context.js``): the ring by
the send button, its detail popover, how it moves through a run and comes
back on a reload or another chat — and the card a compaction leaves in the
transcript.

``lovia web`` on a model stub in this process (``_chat_widgets_site.py``)
whose calls report the usage a test scripts; the model's window is 10,000
tokens. Skipped without ``playwright``.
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
    todo,
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)

pytestmark = pytest.mark.browser
RING = "#context-ring"
POPOVER = "#context-popover"
HIDDEN = re.compile(r"\blv-hidden\b")


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("context"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def ran(page: Any, site: Site, model: Model, steps: list) -> str:  # noqa: F811
    """A new chat whose one run went through ``steps``; its id."""
    model.steps = steps
    open_app(page, site.url)
    send(page, "hello")
    chat_id = wait_for_session(page)
    idle(page)
    return chat_id


def rows(page: Any) -> list:
    return page.locator(f"{POPOVER} .lv-context-popover-row").evaluate_all(
        "rs => rs.map(r => [r.querySelector('.lv-k').textContent,"
        " r.querySelector('.lv-v').textContent])"
    )


def test_the_ring_shows_once_a_run_reports_usage(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    expect(page.locator(RING)).to_have_class(HIDDEN)
    model.steps = [Step(usage=(1200, 30))]
    send(page, "hello")
    idle(page)
    ring = page.locator(RING)
    expect(ring).not_to_have_class(HIDDEN)
    expect(ring).to_have_attribute("aria-label", "Context: 1.2k of 10.0k tokens (12%)")
    expect(ring).to_have_attribute("title", "Context: 1.2k of 10.0k tokens (12%)")
    expect(ring).not_to_have_class(re.compile(r"\blv-(warn|danger|nowin)\b"))
    fill = page.locator(f"{RING} .lv-context-ring-fill")
    assert fill.evaluate("e => e.style.strokeDasharray") == "12, 100"


def test_the_popover_details_the_usage(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    ran(page, site, model, [Step(usage=(1200, 30))])
    expect(page.locator(POPOVER)).to_be_hidden()
    page.click(RING)
    expect(page.locator(POPOVER)).to_be_visible()
    expect(page.locator(RING)).to_have_attribute("aria-expanded", "true")
    assert rows(page) == [
        ["Context", "1.2k / 10.0k · 12%"],
        ["Model", "stub-1"],
        ["Input tokens", "1.2k"],
        ["Output tokens", "30"],
        ["Cache read", "0"],
        ["Cache write", "0"],
    ]
    expect(page.locator(f"{POPOVER} .lv-context-popover-head")).to_have_count(1)
    page.keyboard.press("Escape")
    expect(page.locator(POPOVER)).to_be_hidden()
    expect(page.locator(RING)).to_have_attribute("aria-expanded", "false")
    page.click(RING)
    expect(page.locator(POPOVER)).to_be_visible()
    page.click(RING)  # the ring closes its own popover
    expect(page.locator(POPOVER)).to_be_hidden()
    page.click(RING)
    page.mouse.click(5, 5)  # outside it
    expect(page.locator(POPOVER)).to_be_hidden()


@pytest.mark.parametrize(
    ("prompt", "tone", "label"),
    [
        (7000, "lv-warn", "Context: 7.0k of 10.0k tokens (70%)"),
        (9000, "lv-danger", "Context: 9.0k of 10.0k tokens (90%)"),
        (20000, "lv-danger", "Context: 20.0k of 10.0k tokens (100%)"),
    ],
)
def test_a_fuller_context_changes_the_rings_tone(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
    prompt: int,
    tone: str,
    label: str,
) -> None:
    ran(page, site, model, [Step(usage=(prompt, 10))])
    expect(page.locator(RING)).to_have_class(re.compile(rf"\b{tone}\b"))
    expect(page.locator(RING)).to_have_attribute("aria-label", label)


def test_the_ring_moves_call_by_call_then_takes_the_last_prompt(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = threading.Event()
    model.steps = [
        Step(todos=[todo("Look", "in_progress", "Looking")], usage=(1000, 10)),
        Step(usage=(3000, 20), gate=gate),
    ]
    open_app(page, site.url)
    send(page, "hello")
    ring = page.locator(RING)
    expect(ring).to_have_attribute("aria-label", "Context: 1.0k of 10.0k tokens (10%)")
    page.click(RING)
    expect(page.locator(POPOVER)).to_be_visible()
    gate.set()
    idle(page)
    # Not the sum of both prompts: the last one is what the model saw.
    expect(ring).to_have_attribute("aria-label", "Context: 3.0k of 10.0k tokens (30%)")
    # An open popover follows.
    expect(page.locator(f"{POPOVER} .lv-context-popover-head .lv-v")).to_have_text(
        "3.0k / 10.0k · 30%"
    )
    expect(
        page.locator(f"{POPOVER} .lv-context-popover-row", has_text="Input tokens")
    ).to_contain_text("4.0k")


def test_the_ring_comes_back_on_reload_and_goes_with_its_chat(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    ids = site.chats(chat("No runs"))
    chat_id = ran(page, site, model, [Step(usage=(4200, 30))])
    label = "Context: 4.2k of 10.0k tokens (42%)"
    open_app(page, site.url, chat_id)
    expect(page.locator(RING)).to_have_attribute("aria-label", label)
    expect(page.locator(RING)).not_to_have_class(HIDDEN)
    page.click(RING)
    expect(page.locator(POPOVER)).to_be_visible()
    page.evaluate("id => window.lovia.openSession(id)", ids["No runs"])
    expect(page.locator("#chat-title")).to_have_text("No runs")
    expect(page.locator(RING)).to_have_class(HIDDEN)
    expect(page.locator(POPOVER)).to_be_hidden()
    page.evaluate("id => window.lovia.openSession(id)", chat_id)
    expect(page.locator(RING)).to_have_attribute("aria-label", label)
    expect(page.locator(RING)).not_to_have_class(HIDDEN)
    page.evaluate("() => window.lovia.newChat()")
    expect(page.locator(RING)).to_have_class(HIDDEN)


def test_a_late_usage_record_is_not_drawn_on_the_chat_opened_since(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    ids = site.chats(chat("Opened after"))
    chat_id = ran(page, site, model, [Step(usage=(4200, 30))])
    page.evaluate("() => window.lovia.newChat()")
    expect(page.locator(RING)).to_have_class(HIDDEN)
    release = held(page, "**/api/runs/history*")
    page.evaluate("id => window.lovia.openSession(id)", chat_id)
    page.evaluate("id => window.lovia.openSession(id)", ids["Opened after"])
    expect(page.locator("#chat-title")).to_have_text("Opened after")
    release()
    expect(page.locator(RING)).to_have_class(HIDDEN)


def test_a_compaction_leaves_a_card_in_its_run(page: Any, site: Site) -> None:
    notice = {
        "reason": "high-water mark",
        "reactive": False,
        "summary": "We talked about the build.",
        "tokens_before": 12000,
        "tokens_after": 3000,
        "detail": ["dropped 8 turns", "kept the last 2"],
    }
    runs = [{"user": "Long talk"}, {"assistant": "Long answer."}]
    ids = site.chats(
        {
            "title": "Compacted",
            "runs": [{"entries": runs, "meta": {"context_notice": notice}}],
        }
    )
    open_app(page, site.url, ids["Compacted"])
    card = page.locator("#transcript .lv-turn.lv-assistant .lv-context-notice")
    expect(card).to_have_count(1)
    expect(card.locator(".lv-context-title")).to_have_text("Context compacted")
    expect(card.locator(".lv-context-trigger")).to_have_text("Proactive")
    expect(card.locator(".lv-context-flow")).to_have_text("12.0k → 3.0k tokens")
    expect(card.locator(".lv-context-badge")).to_have_text("-75%")
    expect(card.locator(".lv-context-detail")).to_have_text(
        "dropped 8 turns · kept the last 2"
    )
    expect(card).to_have_attribute("title", "reason: high-water mark")
    summary = card.locator("details.lv-context-summary")
    expect(summary.locator("summary")).to_have_text("Summary")
    expect(summary.locator(".lv-context-summary-body")).to_be_hidden()
    summary.locator("summary").click()
    expect(summary.locator(".lv-context-summary-body")).to_have_text(
        "We talked about the build."
    )


def test_an_overflow_recovery_card_says_so(page: Any, site: Site) -> None:
    notice = {
        "reason": "overflow",
        "reactive": True,
        "summary": None,
        "tokens_before": 3000,
        "tokens_after": 3300,
        "detail": [],
    }
    runs = [{"user": "Long talk"}, {"assistant": "Long answer."}]
    ids = site.chats(
        {
            "title": "Grew",
            "runs": [{"entries": runs, "meta": {"context_notice": notice}}],
        }
    )
    open_app(page, site.url, ids["Grew"])
    card = page.locator("#transcript .lv-context-notice")
    expect(card.locator(".lv-context-trigger")).to_have_text("Overflow recovery")
    expect(card.locator(".lv-context-badge")).to_have_text("+10%")
    expect(card.locator(".lv-context-detail")).to_have_count(0)
    expect(card.locator("details.lv-context-summary")).to_have_count(0)
