"""A run the page leaves and finds again (``chat/chat.js``): a reload mid-run
reattaches and shows the run going on, then finishing once; a switch to
another chat and back does the same; a stream whose connection drops is
picked up again without a second bubble.

The model is a stub in this process (``_chat_core_site.py``) that holds its
reply while a test reloads, switches or cuts the page's stream. Skipped
without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._chat_core_site import (
    Model,
    Step,
    busy,
    cut,
    fresh_model,  # noqa: F401  (a fixture)
    hold,
    model,  # noqa: F401  (a fixture)
    nothing_spins,
    replies,
    stop_button,
    users,
    wrap_streams,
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
RUNNING = re.compile(r"\blv-running\b")
ACTIVE = re.compile(r"\blv-active\b")


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    with serving_site(tmp_path_factory.mktemp("reload"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def row(page: Any, title: str) -> Any:
    name = page.locator(".lv-session-title", has_text=re.compile(f"^{title}$"))
    return page.locator("#sessions-list .lv-session-item").filter(has=name)


def mid_run(page: Any, site: Site, model: Model, key: str) -> Any:  # noqa: F811  (shadows the imported fixture)
    """A run on screen in a new chat, "Before " said and the rest held; the
    Event that lets it go."""
    more = hold()
    model.script(key, Step(parts=["Before ", more, "after."]))
    open_app(page, site.url)
    send(page, f"{key}: begin")
    expect(replies(page).first.locator(".lv-body")).to_have_text("Before")
    return more


def finishes_once(page: Any, key: str) -> None:
    expect(replies(page).first.locator(".lv-body")).to_have_text("Before after.")
    idle(page)
    expect(users(page)).to_have_count(1)
    expect(users(page).first.locator(".lv-body")).to_have_text(f"{key}: begin")
    expect(replies(page)).to_have_count(1)
    expect(replies(page).first.locator(".lv-body")).to_have_count(1)
    expect(
        replies(page).first.get_by_role("button", name="Copy message")
    ).to_have_count(1)
    nothing_spins(page)


def test_a_reload_mid_run_follows_the_run_to_its_end(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = mid_run(page, site, model, "reload-1")
    chat_id = wait_for_session(page)
    open_app(page, site.url, chat_id)
    # Found again where it was: what it said so far, still going.
    expect(replies(page)).to_have_count(1)
    expect(replies(page).first.locator(".lv-body")).to_have_text("Before")
    busy(page)
    expect(stop_button(page)).to_be_visible()
    more.set()
    finishes_once(page, "reload-1")


def test_a_chat_left_mid_run_is_followed_again_on_return(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    site.chats(chat("Elsewhere"))
    more = mid_run(page, site, model, "reload-2")
    mine = page.locator(
        f'#sessions-list .lv-session-item[data-id="{wait_for_session(page)}"]'
    )
    expect(mine).to_have_count(1)

    row(page, "Elsewhere").click()
    expect(page.locator("#chat-title")).to_have_text("Elsewhere")
    # The other chat as it is: none of the run on screen there.
    expect(users(page)).to_have_count(1)
    expect(users(page).first.locator(".lv-body")).to_have_text("About Elsewhere")
    expect(replies(page).first.locator(".lv-body")).to_have_text("Answer on Elsewhere.")
    nothing_spins(page)
    # The run goes on without the page.
    expect(mine).to_have_class(RUNNING)

    mine.click()
    expect(mine).to_have_class(ACTIVE)
    expect(replies(page).first.locator(".lv-body")).to_have_text("Before")
    busy(page)
    more.set()
    finishes_once(page, "reload-2")
    expect(mine).not_to_have_class(RUNNING)


def test_a_dropped_stream_is_picked_up_without_a_second_bubble(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    wrap_streams(page)
    more = mid_run(page, site, model, "reload-3")
    wait_for_session(page)
    cut(page)
    expect(page.get_by_text("Connection lost — reconnecting…")).to_be_visible()
    # Back on the run: what it said, still going, in the bubble it had.
    busy(page)
    expect(replies(page)).to_have_count(1)
    expect(replies(page).first.locator(".lv-body")).to_have_text("Before")
    expect(stop_button(page)).to_be_visible()
    more.set()
    finishes_once(page, "reload-3")
    expect(page.locator("#transcript .lv-error-notice")).to_have_count(0)
    expect(page.locator("#reconnect-row")).to_have_count(0)
