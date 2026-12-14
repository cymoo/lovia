"""The card a context compaction leaves in the transcript
(``appendContextCompacted`` in ``chat/composer/chat-context.js``): drawn live from a
run's ``context_compacted`` event, and again from the saved chat on a
reload.

``lovia web`` on a model stub in this process (``_toast_pmcp_site.py``)
whose window is 10,000 tokens: a chat seeded with a long history is over
the compaction mark on its next run, and a call the stub refuses as over
the window is recovered from. The numbers depend on the system prompt, so
they are matched by shape. ``test_chat_widgets_context.py`` pins a seeded
card's full text. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator, Optional

import pytest

from ._chat_widgets_site import (
    Site,
    config,
    idle,
    open_app,
    send,
    serving_site,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)
from ._toast_pmcp_site import (
    OVERFLOW,
    SECTIONS,
    Model,
    Step,
    fresh_model,  # noqa: F401  (a fixture)
    model,  # noqa: F401  (a fixture)
)

pytestmark = pytest.mark.browser
CARD = "#transcript .lv-compaction"
REPLIES = "#transcript .lv-turn.lv-assistant"
FLOW = r"\d+\.\dk → \d+\.\dk tokens"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("compaction"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def long_chat(site: Site, runs: int) -> str:
    """The only chat: ``runs`` long exchanges; its id."""
    words = " ".join(f"word{i}" for i in range(300))
    history = [
        [{"user": f"Question {n}: {words}"}, {"assistant": f"Answer {n}: {words}"}]
        for n in range(runs)
    ]
    ids = site.chats({"title": "Long", "runs": [{"entries": r} for r in history]})
    return ids["Long"]


def card_text(page: Any) -> list:
    """Each card's title attribute and its parts' text, summary included."""
    return page.locator(CARD).evaluate_all(
        """cs => cs.map(c => [c.title, ...[...c.querySelectorAll(
            '.lv-compaction-text, .lv-compaction-label, .lv-compaction-summary,'
            + ' .lv-compaction-meta'
        )].map(e => e.textContent)])"""
    )


def check_summary(card: Any) -> None:
    """The summary is folded under the line, and opens on a click."""
    expect(card).to_have_js_property("tagName", "DETAILS")
    expect(card).not_to_have_attribute("open", "")
    body = card.locator(".lv-compaction-summary")
    expect(body).to_be_hidden()
    card.locator("summary").click()
    expect(card.locator(".lv-compaction-label")).to_have_text("What the model keeps")
    expect(body).to_be_visible()
    for heading in SECTIONS:
        expect(body).to_contain_text(heading)
    expect(body).to_contain_text("We talked about the build.")


def test_a_run_over_the_mark_draws_a_proactive_card_and_a_reload_keeps_it(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    chat_id = long_chat(site, runs=4)
    open_app(page, site.url, chat_id)
    expect(page.locator(CARD)).to_have_count(0)  # the history had none
    send(page, "One more")
    idle(page)
    assert model.summaries >= 1
    card = page.locator(CARD)
    expect(card).to_have_count(1)
    # In the reply of the run that compacted: the last one.
    expect(page.locator(REPLIES).last.locator(".lv-compaction")).to_have_count(1)
    expect(card).to_have_attribute("title", "reason: summary")
    expect(card.locator(".lv-compaction-text")).to_have_text(
        re.compile(r"^Context compacted, \d+% freed$")
    )
    # The view was over the stub's window before sending, and fixed before
    # it was sent: no percentage past 100.
    expect(card.locator(".lv-compaction-meta")).to_have_text(
        re.compile(
            rf"^{FLOW} · context was over the limit · summary covers \d+ messages$"
        )
    )
    live = card_text(page)
    check_summary(card)

    open_app(page, site.url, chat_id)
    expect(page.locator(CARD)).to_have_count(1)
    expect(page.locator(REPLIES).last.locator(".lv-compaction")).to_have_count(1)
    assert card_text(page) == live
    check_summary(page.locator(CARD))


def test_a_call_refused_as_over_the_window_draws_an_overflow_recovery_card(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    chat_id = long_chat(site, runs=1)
    model.steps = [
        Step(status=400, error=OVERFLOW, code="context_length_exceeded"),
        Step(text="Recovered."),
    ]
    open_app(page, site.url, chat_id)
    send(page, "One more")
    idle(page)
    assert len(model.calls) == 2  # refused, then answered
    expect(page.locator(REPLIES).last.locator(".lv-body")).to_have_text("Recovered.")
    card = page.locator(CARD)
    expect(card).to_have_count(1)
    expect(page.locator(REPLIES).last.locator(".lv-compaction")).to_have_count(1)
    expect(card).to_have_attribute("title", "reason: reactive_summary+truncate")
    expect(card.locator(".lv-compaction-text")).to_have_text(
        re.compile(r"^Context over the limit, compacted, \d+% freed$")
    )
    # Every bullet the policy wrote, in its order. Refused as over the
    # window: no percentage (it read "231% full", of half the 8K the
    # refusal named).
    expect(card.locator(".lv-compaction-meta")).to_have_text(
        re.compile(
            rf"^{FLOW} · context was over the limit · summary covers \d+ messages"
            r" · older messages dropped without a summary$"
        )
    )
    live = card_text(page)
    check_summary(card)

    open_app(page, site.url, chat_id)
    expect(page.locator(CARD)).to_have_count(1)
    assert card_text(page) == live


# ---- a saved notice's fields, one by one ---------------------------------------


def saved_notice(
    site: Site, page: Any, notice: dict, entries: Optional[list] = None
) -> Any:
    """Open a chat whose one run saved ``notice``; its card."""
    if entries is None:
        entries = [{"user": "Long talk"}, {"assistant": "Long answer."}]
    ids = site.chats(
        {
            "title": "Saved",
            "runs": [{"entries": entries, "meta": {"context_notice": notice}}],
        }
    )
    open_app(page, site.url, ids["Saved"])
    card = page.locator(CARD)
    expect(card).to_have_count(1)
    return card


NOTICE = {
    "reason": "summary",
    "reactive": False,
    "summary": None,
    "tokens_before": 3000,
    "tokens_after": 3000,
    "detail": [],
}


@pytest.mark.parametrize(
    ("before", "after", "flow", "freed"),
    [
        (3000, 3000, "3.0k → 3.0k tokens", None),  # 0%: nothing freed
        (3000, 2990, "3.0k → 3.0k tokens", None),  # rounds to 0%
        (0, 500, "0 → 500 tokens", None),  # nothing before: no percentage
        (900, 450, "900 → 450 tokens", 50),
        (4000, 5000, "4.0k → 5.0k tokens", None),  # it grew
        (250_000, 1_500_000, "250k → 1.5M tokens", None),
    ],
)
def test_the_line_says_what_was_freed_and_unfolds_before_and_after(
    page: Any,
    site: Site,
    before: int,
    after: int,
    flow: str,
    freed: Optional[int],
) -> None:
    card = saved_notice(
        site, page, {**NOTICE, "tokens_before": before, "tokens_after": after}
    )
    expect(card.locator(".lv-compaction-text")).to_have_text(
        f"Context compacted, {freed}% freed" if freed else "Context compacted"
    )
    expect(card.locator(".lv-compaction-meta")).to_be_hidden()
    card.locator("summary").click()
    expect(card.locator(".lv-compaction-meta")).to_have_text(flow)


@pytest.mark.parametrize(
    "counts",
    [
        {"tokens_before": None, "tokens_after": None},
        {"tokens_before": 3000, "tokens_after": None},
        {"tokens_before": None, "tokens_after": 3000},
    ],
)
def test_without_both_counts_only_the_detail_unfolds(
    page: Any, site: Site, counts: dict
) -> None:
    card = saved_notice(site, page, {**NOTICE, **counts, "detail": ["kept 2 turns"]})
    expect(card.locator(".lv-compaction-text")).to_have_text("Context compacted")
    expect(card.locator(".lv-compaction-meta")).to_have_text("kept 2 turns")


def test_a_bare_notice_is_one_line_that_does_not_unfold(page: Any, site: Site) -> None:
    card = saved_notice(
        site,
        page,
        {
            "reason": "",
            "reactive": False,
            "summary": "",
            "tokens_before": None,
            "tokens_after": None,
            "detail": [],
        },
    )
    expect(card).not_to_have_attribute("title", re.compile(r"."))
    expect(card).to_have_js_property("tagName", "DIV")
    expect(card).to_have_text("Context compacted")
    for gone in ("summary", ".lv-compaction-chevron", ".lv-compaction-body"):
        expect(card.locator(gone)).to_have_count(0)


def test_a_run_with_no_reply_puts_its_card_in_a_reply_of_its_own(
    page: Any, site: Site
) -> None:
    card = saved_notice(
        site,
        page,
        {**NOTICE, "detail": ["one", "two", "three"]},
        entries=[{"user": "Long talk"}],
    )
    expect(page.locator(REPLIES)).to_have_count(1)
    expect(page.locator(REPLIES).locator(".lv-compaction")).to_have_count(1)
    expect(card.locator(".lv-compaction-meta")).to_have_text(
        "3.0k → 3.0k tokens · one · two · three"
    )
