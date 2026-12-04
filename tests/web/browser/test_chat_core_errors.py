"""A run that fails for good (``chat/chat.js``): its notice once, in the
reply under the message it failed on, with the way to the model settings
when the cause is fixed there, and the line saying the next message carries
on; reopening the chat still says why (#576), and the next message does
carry on (#560), taking the offer to carry on off the failed reply.

The model is a stub in this process (``_chat_core_site.py``) that refuses
a call with 401, as a provider does a wrong API key. Skipped without
``playwright``.
"""

from __future__ import annotations

import json
from typing import Any, Iterator

import pytest

from ._chat_core_site import (
    Model,
    Step,
    busy,
    fresh_model,  # noqa: F401  (a fixture)
    hold,
    model,  # noqa: F401  (a fixture)
    nothing_spins,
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
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
AUTH = "Authentication with the model provider failed — check the API key and base URL."
CONTINUE = "The run was interrupted. Send a message to continue where it stopped."


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    with serving_site(tmp_path_factory.mktemp("errors"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def says_why_once(page: Any) -> None:
    """The failed reply, last in the transcript, under the message: one
    notice, the raw error a click away, and the ways on."""
    expect(users(page)).to_have_count(1)
    expect(replies(page)).to_have_count(1)
    turns = page.locator("#transcript > .lv-turn")
    expect(turns).to_have_count(2)
    expect(turns.nth(1)).to_have_class("lv-turn lv-assistant")
    notices = page.locator("#transcript .lv-error-notice")
    expect(notices).to_have_count(1)
    reply = replies(page).first
    notice = reply.locator(".lv-error-notice")
    expect(notice.locator(".lv-error-notice-main > div").first).to_have_text(AUTH)
    details = notice.locator("details")
    expect(details.locator("div")).to_be_hidden()
    details.locator("summary").click()
    expect(details.locator("div")).to_contain_text("Incorrect API key provided")
    expect(page.locator("#transcript .lv-retry-row")).to_have_count(1)
    expect(reply.locator(".lv-continue-hint")).to_have_text(CONTINUE)
    expect(reply.get_by_role("button", name="Model settings")).to_be_visible()
    expect(page.get_by_role("button", name="Retry")).to_have_count(0)
    nothing_spins(page)


def test_a_failed_run_says_why_once_and_how_to_fix_it(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    model.script("errors-1", Step(status=401))
    open_app(page, site.url)
    send(page, "errors-1: begin")
    idle(page)
    says_why_once(page)
    # The message was taken: it stays in the chat, not back in the composer.
    expect(page.locator("#prompt")).to_have_value("")

    replies(page).first.get_by_role("button", name="Model settings").click()
    expect(page.get_by_role("tab", name="Models", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )


def test_a_reopened_chat_still_says_why_its_run_failed(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    model.script("errors-2", Step(status=401))
    open_app(page, site.url)
    send(page, "errors-2: begin")
    idle(page)
    chat_id = wait_for_session(page)
    expect(page.locator("#transcript .lv-error-notice")).to_have_count(1)

    open_app(page, site.url, chat_id)
    expect(users(page).first.locator(".lv-body")).to_have_text("errors-2: begin")
    says_why_once(page)


def test_the_next_message_carries_a_failed_chat_on(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    model.script("errors-3", Step(status=401), Step(text="Working again."))
    open_app(page, site.url)
    send(page, "errors-3: begin")
    idle(page)
    expect(page.locator("#transcript .lv-retry-row")).to_have_count(1)

    send(page, "try again")
    expect(replies(page).last.locator(".lv-body")).to_have_text("Working again.")
    idle(page)
    expect(users(page)).to_have_count(2)
    expect(users(page).nth(1).locator(".lv-body")).to_have_text("try again")
    nothing_spins(page)
    # The chat went on from the failed message: the model read both, in order
    # (with no reply between them, they reach it as one user turn).
    last = model.calls("errors-3")[-1]["messages"]
    said = " ".join(json.dumps(m["content"]) for m in last if m.get("role") == "user")
    assert 0 <= said.find("errors-3: begin") < said.find("try again"), said


def test_the_offer_to_carry_on_goes_once_a_message_does(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    answer = hold()
    model.script("errors-4", Step(status=401), Step(parts=["On ", answer, "again."]))
    open_app(page, site.url)
    send(page, "errors-4: begin")
    idle(page)
    hint = page.locator("#transcript .lv-continue-hint")
    expect(hint).to_have_text(CONTINUE)
    settings = page.locator("#transcript").get_by_role("button", name="Model settings")
    expect(settings).to_be_visible()

    send(page, "carry on")
    # Taken up while the run goes, not only once it is done.
    busy(page)
    expect(hint).to_have_count(0)
    expect(settings).to_have_count(0)
    answer.set()
    expect(replies(page).last.locator(".lv-body")).to_have_text("On again.")
    idle(page)
    expect(hint).to_have_count(0)
