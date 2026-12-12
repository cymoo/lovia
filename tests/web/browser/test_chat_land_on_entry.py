"""Opening a chat at a message (#855): a content hit in the sidebar search,
and ``lovia.openChat(id, { entry })``, load earlier history until the message
is drawn, scroll it into view and flash it once. An entry the chat no longer
has just opens the chat.

Chats are seeded into ``lovia web``'s database (run ids ``run-<chat>-<n>``);
the model is a stub in this process. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._chat_core_site import (
    Model,
    model,  # noqa: F401  (a fixture)
    replies,
    users,
)
from ._chat_widgets_site import (
    Site,
    chat,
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

pytestmark = pytest.mark.browser
EXCHANGES = 100  # 200 entries: the first window shows the last 150
FLASH = re.compile(r"\blv-flash\b")


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    with serving_site(tmp_path_factory.mktemp("land"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def seed(site: Site) -> dict[str, str]:
    """A long chat whose question 3 is the only "papaya", and a short one."""
    runs = [
        [
            {"user": "a question about papaya" if i == 3 else f"question {i}"},
            {"assistant": f"Answer {i}."},
        ]
        for i in range(EXCHANGES)
    ]
    return site.chats(chat("Long", *runs), chat("Short"))


def in_view(page: Any, locator: Any) -> bool:
    return locator.evaluate(
        """(el) => {
          const box = el.getBoundingClientRect();
          const view = document.getElementById('transcript').getBoundingClientRect();
          return box.top >= view.top && box.bottom <= view.bottom;
        }"""
    )


def open_at(page: Any, chat_id: str, run: str, index: int) -> None:
    page.evaluate(
        "([id, run, index]) => window.lovia.openChat(id, { entry: { run, index } })",
        [chat_id, run, index],
    )


def test_a_content_hit_lands_on_the_message_it_was_found_in(
    page: Any, site: Site
) -> None:
    ids = seed(site)
    open_app(page, site.url, ids["Short"])
    search = page.get_by_role("searchbox", name="Search chats")
    search.fill("papaya")
    search.press("Enter")
    hit = page.locator(".lv-session-main.lv-said")
    expect(hit).to_contain_text("papaya")
    hit.click()
    expect(page.locator("#chat-title")).to_have_text("Long")
    # Question 3 sits far above the first window: the window reaches back to it.
    found = users(page).filter(has_text="a question about papaya").locator(".lv-bubble")
    expect(found).to_have_count(1)
    expect(found).to_have_class(FLASH)
    assert in_view(page, found)
    # Once: the wash is gone after its 1.5 s.
    expect(found).not_to_have_class(FLASH, timeout=3000)


def test_open_chat_lands_on_an_answer_and_on_the_chat_on_screen(
    page: Any, site: Site
) -> None:
    ids = seed(site)
    long_id = ids["Long"]
    open_app(page, site.url, ids["Short"])
    open_at(page, long_id, f"run-{long_id}-5", 1)
    answer = page.locator(".lv-body", has_text="Answer 5.")
    expect(answer).to_have_class(FLASH)
    assert in_view(page, answer)
    # The chat on screen: no reload, the window reaches back again.
    open_at(page, long_id, f"run-{long_id}-1", 0)
    question = users(page).filter(has_text="question 1").first.locator(".lv-bubble")
    expect(question).to_have_class(FLASH)
    assert in_view(page, question)


def test_landing_in_the_chat_on_screen_keeps_the_turns_streamed_since(
    page: Any, site: Site
) -> None:
    ids = seed(site)
    long_id = ids["Long"]
    open_app(page, site.url, long_id)
    send(page, "a new question")  # the stub says "Done."
    expect(replies(page).last.locator(".lv-body")).to_have_text("Done.")
    idle(page)
    open_at(page, long_id, f"run-{long_id}-1", 0)
    question = users(page).filter(has_text="question 1").first.locator(".lv-bubble")
    expect(question).to_have_class(FLASH)
    # The window was redrawn from a fresh copy: the new exchange is still there.
    expect(users(page).last.locator(".lv-body")).to_have_text("a new question")
    expect(replies(page).last.locator(".lv-body")).to_have_text("Done.")


def press_back(page: Any, turn: Any) -> None:
    turn.hover()  # the footer shows on hover
    turn.locator('button[aria-label="Back here"]').click()


def test_a_message_action_lands_on_its_message_by_entry(page: Any, site: Site) -> None:
    """``msg.entry`` names the message the action was pressed on: a question
    and a reply drawn from history, and those of a run that just finished
    (named by its refs frame)."""
    ids = seed(site)
    open_app(page, site.url, ids["Long"])
    page.evaluate(
        """() => lovia.registerMessageAction('back', {
            label: 'Back here',
            when: (m) => m.entry !== null,
            run: (m) => lovia.openChat(m.sessionId, { entry: m.entry }),
        })"""
    )
    flashed = page.locator(".lv-flash")
    press_back(page, replies(page).filter(has_text="Answer 98."))
    expect(flashed).to_have_count(1)
    expect(flashed).to_have_text("Answer 98.")
    press_back(page, users(page).filter(has_text="question 97"))
    expect(flashed).to_have_count(1)
    expect(flashed).to_contain_text("question 97")

    send(page, "a new question")  # the stub says "Done."
    expect(replies(page).last.locator(".lv-body")).to_have_text("Done.")
    idle(page)
    press_back(page, replies(page).last)
    expect(flashed).to_have_count(1)
    expect(flashed).to_have_text("Done.")
    press_back(page, users(page).last)
    expect(flashed).to_have_count(1)
    expect(flashed).to_contain_text("a new question")


def test_an_entry_the_chat_no_longer_has_just_opens_it(page: Any, site: Site) -> None:
    ids = seed(site)
    long_id = ids["Long"]
    open_app(page, site.url, ids["Short"])
    open_at(page, long_id, f"run-{long_id}-5", 7)  # past the run's last entry
    expect(page.locator("#chat-title")).to_have_text("Long")
    expect(users(page)).to_have_count(75)  # the latest window, at its end
    expect(page.locator(".lv-flash")).to_have_count(0)
    assert in_view(page, page.locator(".lv-body", has_text="Answer 99."))
