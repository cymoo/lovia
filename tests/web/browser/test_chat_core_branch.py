"""The branch button in a reply's footer (``chat/chat.js``,
``renderBranchButton``): offered once the reply has settled and its cut is
known, and a click opens a new chat holding the chat up to that reply.

The model is a stub in this process (``_chat_core_site.py``). Skipped
without ``playwright``.
"""

from __future__ import annotations

import json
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
    config,
    idle,
    open_app,
    send,
    serving_site,
    session_id,
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
BRANCH = "Branch in new chat"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    with serving_site(tmp_path_factory.mktemp("branch"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def branch(turn: Any) -> Any:
    return turn.locator(".lv-turn-footer").get_by_role("button", name=BRANCH)


def test_a_reply_branches_into_a_new_chat_that_ends_with_it(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    site.chats()
    more = hold()
    model.script(
        "branch-1", Step(text="First answer."), Step(parts=["Second ", more, "answer."])
    )
    open_app(page, site.url)
    send(page, "branch-1: first")
    expect(replies(page).first.locator(".lv-body")).to_have_text("First answer.")
    idle(page)
    source = wait_for_session(page)
    # The last reply branches into a copy of the whole chat.
    expect(branch(replies(page).first)).to_have_count(1)

    send(page, "second")
    expect(replies(page).nth(1).locator(".lv-body")).to_have_text("Second")
    # Neither a reply still going nor the one above it, whose cut (the new
    # turn's name) the run has not sent yet.
    expect(branch(replies(page).nth(1))).to_have_count(0)
    expect(branch(replies(page).first)).to_have_count(0)
    more.set()
    idle(page)
    expect(branch(replies(page).first)).to_have_count(1)
    expect(branch(replies(page).nth(1))).to_have_count(1)
    ref = users(page).nth(1).get_attribute("data-ref")
    assert ref

    replies(page).first.hover()  # a footer's actions show on hover
    with page.expect_request("**/fork") as asked:
        branch(replies(page).first).click()
    assert json.loads(asked.value.post_data) == {"ref": ref}
    assert asked.value.url.endswith(f"/api/sessions/{source}/fork")
    # The new chat is opened, holding the chat up to the reply.
    page.wait_for_function("(id) => window.lovia.state.sessionId !== id", arg=source)
    expect(users(page)).to_have_count(1)
    expect(users(page).first.locator(".lv-body")).to_have_text("branch-1: first")
    expect(replies(page)).to_have_count(1)
    expect(replies(page).first.locator(".lv-body")).to_have_text("First answer.")
    expect(page.locator("#sessions-list .lv-session-item")).to_have_count(2)
    branched = session_id(page)
    expect(
        page.locator(f'#sessions-list .lv-session-item[data-id="{branched}"]')
    ).to_have_class("lv-session-item lv-active")
    # The source is as it was.
    source_chat = site.api("GET", f"/api/sessions/{source}")
    said = [e["content"] for e in source_chat["entries"] if e["role"] == "user"]
    assert said == ["branch-1: first", "second"]


def test_the_last_reply_branches_into_a_copy_of_the_whole_chat(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    site.chats()
    model.script("branch-2", Step(text="First answer."), Step(text="Second answer."))
    open_app(page, site.url)
    send(page, "branch-2: first")
    idle(page)
    send(page, "second")
    expect(replies(page).nth(1).locator(".lv-body")).to_have_text("Second answer.")
    idle(page)
    source = wait_for_session(page)

    replies(page).nth(1).hover()
    with page.expect_request("**/fork") as asked:
        branch(replies(page).nth(1)).click()
    assert json.loads(asked.value.post_data) == {}
    page.wait_for_function("(id) => window.lovia.state.sessionId !== id", arg=source)
    expect(users(page)).to_have_count(2)
    expect(replies(page).nth(1).locator(".lv-body")).to_have_text("Second answer.")
