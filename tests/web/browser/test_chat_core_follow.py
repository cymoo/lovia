"""Where the transcript's view lands (``chat/chat.js``, its scroll section):
a chat opens at its bottom, and comes back to it on a switch back to a
streaming chat, on a message sent and on the jump-to-bottom button; a
reader who scrolls up, even a little, is not pulled down again.

The model is a stub in this process (``_chat_core_site.py``) that streams a
long reply in parts, holding between them; long chats are seeded into
``lovia web``'s database. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._chat_core_site import (
    Model,
    Step,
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
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
SHOWN = re.compile(r"\blv-visible\b")
# How far the transcript's view is above its bottom.
GAP = """(() => {
    const t = document.getElementById('transcript');
    return t.scrollHeight - t.scrollTop - t.clientHeight;
})()"""


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    with serving_site(tmp_path_factory.mktemp("follow"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def part(name: str) -> str:
    """A screenful and more of reply, its last line naming it."""
    return "".join(f"{name}, line {i}.\n\n" for i in range(40))


def gap(page: Any) -> float:
    return float(page.evaluate(GAP))


def at_bottom(page: Any) -> None:
    page.wait_for_function(f"() => {GAP} < 2")


def frames(page: Any) -> None:
    """Two frames: a scroll the page schedules for the next one is done."""
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
    )


def scroll_top(page: Any) -> float:
    return float(page.evaluate("() => document.getElementById('transcript').scrollTop"))


def scroll_up(page: Any, by: int = 900) -> None:
    page.locator("#transcript").hover()
    page.mouse.wheel(0, -by)
    # Not the whole way: replies scrolled into view may lay out shorter than
    # the placeholder height they counted, and the browser keeps the view on
    # what it shows while the content below shrinks.
    page.wait_for_function(f"() => {GAP} > {by // 2}")


def row_of(page: Any, chat_id: str) -> Any:
    return page.locator(f'#sessions-list .lv-session-item[data-id="{chat_id}"]')


def long_chat(key: str, n: int = 30, answer: Any = part) -> dict:
    """A finished chat of ``n`` exchanges, ``key`` in its first message (the
    model lane its next run takes); ``answer(name)`` is each reply."""
    runs = [
        [{"user": f"{key} question {i}"}, {"assistant": answer(f"Answer {i}")}]
        for i in range(n)
    ]
    return chat("Long", *runs)


def short(name: str) -> str:
    return f"{name}, in a line."


def test_a_long_chat_of_short_replies_opens_at_its_bottom(
    page: Any, site: Site
) -> None:
    ids = site.chats(long_chat("follow-1", 60, short), chat("Elsewhere"))
    open_app(page, site.url, ids["Long"])
    expect(replies(page)).to_have_count(60)
    at_bottom(page)
    expect(page.get_by_text("Answer 59, in a line.")).to_be_in_viewport()
    expect(page.locator("#scroll-bottom")).not_to_have_class(SHOWN)

    # Scrolled up, left and opened again from the sidebar: at the bottom.
    scroll_up(page, 1500)
    expect(page.locator("#scroll-bottom")).to_have_class(SHOWN)
    row_of(page, ids["Elsewhere"]).click()
    expect(page.locator("#chat-title")).to_have_text("Elsewhere")
    # The button went with the chat it was shown for.
    expect(page.locator("#scroll-bottom")).not_to_have_class(SHOWN)
    row_of(page, ids["Long"]).click()
    expect(page.locator("#chat-title")).to_have_text("Long")
    expect(replies(page)).to_have_count(60)
    at_bottom(page)
    expect(page.locator("#scroll-bottom")).not_to_have_class(SHOWN)


def test_a_chat_of_long_replies_opens_short_of_its_bottom(
    page: Any, site: Site
) -> None:
    # Looks wrong: the history lands at `scrollTop = scrollHeight` while the
    # replies off screen still count their placeholder height
    # (`content-visibility: auto` on `.lv-turn.lv-assistant`, 180px); the
    # replies it lands on then lay out to their real height and the browser
    # keeps what is above them still. A chat whose last replies are long
    # opens screens above its end, and nothing brings it down.
    ids = site.chats(long_chat("follow-6"))
    open_app(page, site.url, ids["Long"])
    expect(replies(page)).to_have_count(30)
    expect(page.get_by_text("Answer 29, line 0.")).to_be_attached()
    frames(page)
    frames(page)
    assert gap(page) > 2 * page.evaluate(
        "() => document.getElementById('transcript').clientHeight"
    )
    expect(page.get_by_text("Answer 29, line 39.")).not_to_be_in_viewport()
    expect(users(page).last).not_to_be_in_viewport()
    # The way down is offered.
    expect(page.locator("#scroll-bottom")).to_have_class(SHOWN)
    page.locator("#scroll-bottom").click()
    expect(page.get_by_text("Answer 29, line 39.")).to_be_in_viewport()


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


def test_showing_earlier_turns_above_long_replies_keeps_the_reader_in_place(
    page: Any, site: Site
) -> None:
    # 200 entries: the first window shows the last 150; the replies above
    # and below the reader count a placeholder height until laid out.
    ids = site.chats(long_chat("follow-7", 100, lambda n: part(n)[:400]))
    open_app(page, site.url, ids["Long"])
    expect(users(page)).to_have_count(75)
    earlier = page.get_by_role("button", name="Show earlier messages (50)")
    earlier.scroll_into_view_if_needed()
    page.locator("#transcript").hover()
    page.mouse.wheel(0, -2000)  # all the way up: the reader is at the top
    page.wait_for_function(
        "() => document.getElementById('transcript').scrollTop === 0"
    )
    first = users(page).first.locator(".lv-body")
    expect(first).to_have_text("follow-7 question 25")
    at = top_of(page, "follow-7 question 25")
    earlier.click()
    expect(users(page)).to_have_count(100)
    # Over the frames the turns near the view take to lay out, the turn
    # the reader was at stays where it was, to the pixel.
    for _ in range(10):
        frames(page)
        now = top_of(page, "follow-7 question 25")
        assert abs(now - at) <= 1, f"was {at:.0f}px below the top, now {now:.0f}px"
    expect(users(page).first).not_to_be_in_viewport()
    # Not following: a redraw that keeps the reader's place is no re-pin.
    expect(page.locator("#scroll-bottom")).to_have_class(SHOWN)


def test_a_streaming_chat_left_scrolled_up_is_back_at_its_bottom_on_return(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    ids = site.chats(chat("Elsewhere"))
    second, third = hold(), hold()
    model.script(
        "follow-2", Step(parts=[part("One"), second, part("Two"), third, "End."])
    )
    open_app(page, site.url)
    send(page, "follow-2: a long one")
    body = replies(page).first.locator(".lv-body")
    expect(body).to_contain_text("One, line 39.")
    mine = wait_for_session(page)
    scroll_up(page)

    row_of(page, ids["Elsewhere"]).click()
    expect(page.locator("#chat-title")).to_have_text("Elsewhere")
    second.set()  # it goes on while the page is elsewhere
    row_of(page, mine).click()
    expect(body).to_contain_text("Two, line 39.")
    # Back at the bottom, though it was left scrolled up, and following:
    at_bottom(page)
    expect(page.locator("#scroll-bottom")).not_to_have_class(SHOWN)
    third.set()
    expect(body).to_contain_text("End.")
    at_bottom(page)
    expect(body.locator("p").last).to_be_in_viewport()
    idle(page)


def test_sending_brings_a_reader_far_up_back_down_and_follows_the_reply(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    # Short replies: the chat opens at its bottom with the turns there laid
    # out, so where the send lands is not muddled by the opening's own
    # trouble with long ones (test_a_chat_of_long_replies_opens_short_…).
    # The reply comes in short pieces. A screenful in one piece, landing
    # right after the send, has been seen to leave the view short of the
    # bottom, now and then (3 runs in 11 here): scrollDown() decides
    # whether to keep following a frame after it scrolls, and a reply grown
    # by more than STICKY_SCROLL_PX in that frame reads as the reader having
    # left the bottom. (Looks wrong; not pinned here, being a race.)
    ids = site.chats(long_chat("follow-3", 60, short))
    more = hold()
    model.script("follow-3", Step(parts=["Fresh start.\n\n", more, "More to say.\n\n"]))
    open_app(page, site.url, ids["Long"])
    expect(replies(page)).to_have_count(60)
    at_bottom(page)
    scroll_up(page, 2000)
    top = scroll_top(page)

    send(page, "one more question")
    expect(users(page).last.locator(".lv-body")).to_have_text("one more question")
    body = replies(page).last.locator(".lv-body")
    expect(body).to_contain_text("Fresh start.")
    at_bottom(page)
    assert scroll_top(page) > top + 1000
    expect(users(page).last).to_be_in_viewport()
    more.set()
    expect(body).to_contain_text("More to say.")
    at_bottom(page)
    idle(page)
    expect(body.locator("p").last).to_be_in_viewport()


def test_the_jump_to_bottom_button_takes_the_reader_down_and_follows_again(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    second, third = hold(), hold()
    model.script(
        "follow-4", Step(parts=[part("One"), second, part("Two"), third, part("Three")])
    )
    open_app(page, site.url)
    send(page, "follow-4: a long one")
    body = replies(page).first.locator(".lv-body")
    expect(body).to_contain_text("One, line 39.")
    scroll_up(page)
    jump = page.locator("#scroll-bottom")
    expect(jump).to_have_class(SHOWN)
    # Live: the button says the reply goes on below.
    expect(jump).to_have_class(re.compile(r"\blv-live\b"))
    top = scroll_top(page)
    second.set()
    expect(body).to_contain_text("Two, line 39.")
    frames(page)
    assert scroll_top(page) == top  # not pulled down

    jump.click()
    at_bottom(page)
    expect(jump).not_to_have_class(SHOWN)
    third.set()
    expect(body).to_contain_text("Three, line 39.")
    at_bottom(page)
    expect(page.get_by_text("Three, line 39.")).to_be_in_viewport()
    idle(page)
    expect(jump).not_to_have_class(re.compile(r"\blv-live\b"))


def test_a_small_scroll_up_near_the_bottom_also_stops_the_following(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    second, third = hold(), hold()
    model.script(
        "follow-5", Step(parts=[part("One"), second, part("Two"), third, "End."])
    )
    open_app(page, site.url)
    send(page, "follow-5: a long one")
    body = replies(page).first.locator(".lv-body")
    expect(body).to_contain_text("One, line 39.")
    at_bottom(page)
    page.locator("#transcript").hover()
    page.mouse.wheel(0, -60)
    page.wait_for_function(f"() => {GAP} > 30")
    top = scroll_top(page)
    # Within reach of the bottom: no button offered yet.
    expect(page.locator("#scroll-bottom")).not_to_have_class(SHOWN)

    second.set()
    expect(body).to_contain_text("Two, line 39.")
    frames(page)
    # Not pulled down: the view stays where the reader left it, the new
    # part below it.
    assert scroll_top(page) == top
    assert gap(page) > 600
    expect(page.get_by_text("Two, line 39.")).not_to_be_in_viewport()
    # The button that would take them down is still not shown: nothing
    # tells it the reply grew below. (Looks wrong: updateScrollButton runs
    # on scroll events and on the transcript's own children changing, not
    # on a reply growing.)
    expect(page.locator("#scroll-bottom")).not_to_have_class(SHOWN)
    third.set()
    idle(page)
