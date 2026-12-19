"""Scrolling while a reply streams (``chat/chat.js``): the view keeps to the
bottom as the reply grows; once the reader scrolls up it stops pulling them
down; back at the bottom, it follows again.

The model is a stub in this process (``_chat_core_site.py``) that streams a
long reply in parts, holding between them. Skipped without ``playwright``.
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
)
from ._chat_widgets_site import (
    Site,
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
    with serving_site(tmp_path_factory.mktemp("scroll"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def part(name: str) -> str:
    """A screenful and more of reply, its last line naming it."""
    return "".join(f"{name}, line {i}.\n\n" for i in range(40))


def at_bottom(page: Any) -> None:
    page.wait_for_function(f"() => {GAP} < 2")


def frames(page: Any) -> None:
    """Two frames: a scroll the page schedules for the next one is done."""
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
    )


def scroll_top(page: Any) -> float:
    return float(page.evaluate("() => document.getElementById('transcript').scrollTop"))


def test_the_view_follows_a_reply_until_the_reader_scrolls_up(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    second, third, last = hold(), hold(), hold()
    model.script(
        "scroll-1",
        Step(
            parts=[part("One"), second, part("Two"), third, part("Three"), last, "End."]
        ),
    )
    open_app(page, site.url)
    send(page, "scroll-1: a long one")
    body = replies(page).first.locator(".lv-body")
    expect(body).to_contain_text("One, line 39.")
    at_bottom(page)  # it keeps to the bottom as the reply grows
    expect(page.get_by_text("One, line 39.")).to_be_in_viewport()

    # The reader scrolls up: the reply grows below, the view stays put.
    page.locator("#transcript").hover()
    page.mouse.wheel(0, -900)
    page.wait_for_function(f"() => {GAP} > 600")
    expect(page.locator("#scroll-bottom")).to_have_class(SHOWN)  # a way back down
    expect(page.locator("#scroll-bottom")).to_be_visible()
    top = scroll_top(page)
    second.set()
    expect(body).to_contain_text("Two, line 39.")
    frames(page)
    assert scroll_top(page) == top
    expect(page.get_by_text("Two, line 39.")).not_to_be_in_viewport()

    # Scrolled back to the bottom, it follows again.
    page.mouse.wheel(0, 5000)
    at_bottom(page)
    expect(page.locator("#scroll-bottom")).not_to_have_class(SHOWN)
    # Hidden, it is out of the Tab order (visibility, not just opacity).
    expect(page.locator("#scroll-bottom")).to_be_hidden()
    third.set()
    expect(body).to_contain_text("Three, line 39.")
    at_bottom(page)
    expect(page.get_by_text("Three, line 39.")).to_be_in_viewport()

    # Its end in view. (Not pinned to the last pixel: the footer the settled
    # reply gains may land after the last scroll, or before it.)
    last.set()
    idle(page)
    expect(body.locator("p").last).to_have_text("End.")
    expect(body.locator("p").last).to_be_in_viewport()


def test_open_chat_at_its_latest_goes_to_the_end_and_follows_again(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    second = hold()
    model.script("scroll-2", Step(parts=[part("One"), second, part("Two")]))
    open_app(page, site.url)
    send(page, "scroll-2: a long one")
    body = replies(page).first.locator(".lv-body")
    expect(body).to_contain_text("One, line 39.")
    at_bottom(page)
    chat_id = wait_for_session(page)
    page.locator("#transcript").hover()
    page.mouse.wheel(0, -900)
    page.wait_for_function(f"() => {GAP} > 600")
    top = scroll_top(page)

    # The chat on screen: opening it keeps the reader's place ...
    page.evaluate("id => window.lovia.openChat(id)", chat_id)
    frames(page)
    assert scroll_top(page) == top
    # ... unless its latest is asked for; then the reply is followed again.
    page.evaluate("id => window.lovia.openChat(id, { latest: true })", chat_id)
    at_bottom(page)
    expect(page.locator("#scroll-bottom")).not_to_have_class(SHOWN)
    second.set()
    expect(body).to_contain_text("Two, line 39.")
    at_bottom(page)
    idle(page)
