"""A long chat (``chat/chat.js``): it opens on its latest turns, "Show
earlier messages" brings the older ones in above with the view kept where it
was, waits out a run, and keeps both the turns streamed since the chat was
loaded (#297) and what its last run left under it (#578).

Chats are seeded into ``lovia web``'s database; the model is a stub in this
process (``_chat_core_site.py``). Skipped without ``playwright``.
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from ._chat_core_site import (
    Model,
    Step,
    busy,
    fresh_model,  # noqa: F401  (a fixture)
    hold,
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
EARLIER = "Show earlier messages (50)"
AUTH = "Authentication with the model provider failed — check the API key and base URL."


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    with serving_site(tmp_path_factory.mktemp("history"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def long_chat(page: Any, site: Site, key: str) -> None:
    """A chat of ``EXCHANGES`` answered questions, open."""
    runs = [
        [{"user": f"{key} question {i}"}, {"assistant": f"Answer {i}."}]
        for i in range(EXCHANGES)
    ]
    ids = site.chats(chat("Long", *runs))
    open_app(page, site.url, ids["Long"])
    expect(page.locator("#chat-title")).to_have_text("Long")


def earlier(page: Any) -> Any:
    return page.get_by_role("button", name=EARLIER)


def test_a_long_chat_opens_on_its_latest_turns_and_loads_the_rest(
    page: Any,
    site: Site,
) -> None:
    long_chat(page, site, "history-1")
    expect(users(page)).to_have_count(75)
    expect(users(page).first.locator(".lv-body")).to_have_text("history-1 question 25")
    expect(replies(page).last.locator(".lv-body")).to_have_text("Answer 99.")
    expect(replies(page).last).to_be_in_viewport()  # opened at the bottom
    expect(earlier(page)).to_be_enabled()

    earlier(page).scroll_into_view_if_needed()
    at = top_of(page, "history-1 question 25")
    earlier(page).click()
    expect(users(page)).to_have_count(EXCHANGES)
    expect(users(page).first.locator(".lv-body")).to_have_text("history-1 question 0")
    expect(users(page).nth(25).locator(".lv-body")).to_have_text(
        "history-1 question 25"
    )
    expect(replies(page)).to_have_count(EXCHANGES)
    expect(earlier(page)).to_have_count(0)
    # The view stays on what it showed: the turn that was at the top is
    # where it was, with what came in above it, out of view.
    stays_at(page, "history-1 question 25", at)
    expect(users(page).first).not_to_be_in_viewport()
    expect(replies(page).last).not_to_be_in_viewport()


# Where the user turn saying `text` starts, below the transcript's top.
TOP_OF = """(text) => {
    const view = document.getElementById('transcript');
    const turn = [...view.querySelectorAll('.lv-turn.lv-user')]
        .find((t) => t.querySelector('.lv-body')?.textContent.trim() === text);
    return turn ? turn.getBoundingClientRect().top - view.getBoundingClientRect().top : null;
}"""


def top_of(page: Any, text: str) -> float:
    at = page.evaluate(TOP_OF, text)
    assert at is not None, f"no turn says {text!r}"
    return float(at)


def stays_at(page: Any, text: str, at: float) -> None:
    """Wait (3s at most) until that turn is back where it was, give or take
    a pixel."""
    try:
        page.wait_for_function(
            f"([text, at]) => {{ const now = ({TOP_OF})(text); "
            "return now !== null && Math.abs(now - at) <= 1; }",
            arg=[text, at],
            timeout=3000,
        )
    except Exception as err:  # Playwright's TimeoutError
        raise AssertionError(
            f"{text!r} was {at:.0f}px below the top, now {top_of(page, text):.0f}px"
        ) from err


def test_loading_earlier_waits_out_a_run(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    long_chat(page, site, "history-2")
    more = hold()
    model.script("history-2", Step(parts=["Live ", more, "reply."]))
    send(page, "one more")
    busy(page)
    expect(earlier(page)).to_be_disabled()
    expect(earlier(page)).to_have_attribute(
        "title", "Available once the answer is done"
    )
    more.set()
    idle(page)
    expect(earlier(page)).to_be_enabled()


def test_loading_earlier_keeps_the_turns_streamed_since_the_chat_opened(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    long_chat(page, site, "history-3")
    model.script("history-3", Step(text="Fresh reply."))
    send(page, "a new question")
    expect(replies(page).last.locator(".lv-body")).to_have_text("Fresh reply.")
    idle(page)

    earlier(page).click()
    expect(users(page)).to_have_count(EXCHANGES + 1)
    expect(users(page).first.locator(".lv-body")).to_have_text("history-3 question 0")
    expect(users(page).last.locator(".lv-body")).to_have_text("a new question")
    expect(replies(page).last.locator(".lv-body")).to_have_text("Fresh reply.")
    expect(replies(page)).to_have_count(EXCHANGES + 1)


def test_loading_earlier_keeps_why_the_last_run_failed(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    long_chat(page, site, "history-4")
    model.script("history-4", Step(status=401))
    send(page, "this one fails")
    idle(page)
    expect(page.locator("#transcript .lv-error-notice")).to_have_count(1)

    open_app(page, site.url, str(page.evaluate("() => window.lovia.state.sessionId")))
    notice = page.locator("#transcript .lv-error-notice")
    expect(notice).to_have_count(1)
    earlier(page).click()
    expect(users(page)).to_have_count(EXCHANGES + 1)
    expect(notice).to_have_count(1)
    expect(notice.locator(".lv-error-notice-main > div").first).to_have_text(AUTH)
    # Under the message it failed on, last.
    expect(page.locator("#transcript > .lv-turn").last).to_contain_text(AUTH)
    expect(page.locator("#transcript .lv-retry-row")).to_have_count(1)
