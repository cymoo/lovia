"""A running task's ``send_to_parent`` in the chat that spawned it: a card
from the task — not a report, which says how the task ended — that leads to
the task's page. The task is spawned by the assistant (a stub model), as
``_background_site.py`` says. Skipped without ``playwright``."""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from ._background_site import NAME, Site, Step, new_chat, open_chat, serving_site
from ._harness import browser, expect, new_page  # noqa: F401  (a fixture)

pytestmark = pytest.mark.browser

CARD = ".lv-turn.lv-report details.lv-report-card"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        yield fresh
    site.model.let_go()


def test_a_tasks_message_is_a_card_of_its_own_that_leads_to_the_task(
    page: Any, site: Site
) -> None:
    chat, gate = new_chat(), site.model.gate()
    call = ("send_to_parent", {"message": "Stuck: **A** or B?\nBoth look fine."})
    task = site.spawn(
        chat, "Pick one", Step(call=call), Step(gate=gate, text="Went A.")
    )
    open_chat(page, site, chat)
    card = page.locator(CARD).filter(has_text="Message from task t1")
    expect(card).to_have_count(1)
    expect(card.locator(".lv-context-title")).to_have_text("Message from task t1")
    expect(card.locator(".lv-report-meta")).to_have_text(task["title"])
    # No outcome: the task goes on.
    expect(card.locator(".lv-context-trigger")).to_have_count(0)
    expect(card.locator(".lv-report-preview")).to_have_text("Stuck: A or B?")
    card.locator("summary").click()
    expect(card.locator(".lv-report-body strong")).to_have_text("A")

    # The task's page, opened from the card, without folding it.
    card.get_by_role("button", name="View task").click()
    expect(page.locator(NAME)).to_have_text(task["title"])
    expect(card).to_have_attribute("open", "")

    # Its report comes after, as the report card it always was.
    gate.set()
    report = page.locator(CARD).filter(has_text="Task report")
    expect(report).to_have_count(1, timeout=10_000)
    expect(report.locator(".lv-context-trigger")).to_have_text("Done")
    expect(report.get_by_role("button", name="View task")).to_have_count(0)
    expect(page.locator(CARD)).to_have_count(2)
