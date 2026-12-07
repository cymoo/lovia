"""Approval cards nobody answered in time (``chat/approvals/chat-approvals.js``,
suspended by ``chat/chat.js``): the run pauses on the card, the card stays
and says so, and answering it — at once, after a reload, or from another
tab — resumes the run.

The server suspends an unanswered card after a second here instead of a
minute (``_approvals_site.py``). The model's turn after the answer is held
until the page follows the resumed run, so what the page shows doesn't
depend on how fast the run ends. Skipped without ``playwright``.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Iterator

import pytest

from ._approvals_site import (
    Model,
    Turn,
    badge,
    card,
    coding,
    decisions,
    fresh_model,  # noqa: F401  (a fixture)
    model,  # noqa: F401  (a fixture)
    rows,
    serving_site,
    shell,
)
from ._chat_widgets_site import Site, idle, open_app, send, wait_for_session
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)

pytestmark = pytest.mark.browser
PAUSED = "Paused · approve to continue"
NOT_SENT = "The decision did not reach the server — try again"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    root = tmp_path_factory.mktemp("suspended")
    with serving_site(root, coding(model.url), suspend_after=1) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def paused(page: Any, site: Site, model: Model, command: str) -> threading.Event:  # noqa: F811
    """A new chat whose run paused on a card for ``command``; the gate its
    next model turn waits on."""
    gate = threading.Event()
    opener = model.fresh()
    model.script(shell(command), Turn(text="Made.", gate=gate))
    open_app(page, site.url)
    send(page, opener)
    expect(card(page)).to_contain_text(PAUSED)
    return gate


def reply(page: Any) -> Any:
    return page.locator("#transcript .lv-turn.lv-assistant .lv-body").last


def test_an_unanswered_card_pauses_its_run_and_approving_resumes_it(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = paused(page, site, model, "touch p1")
    idle(page)  # the run is no longer going
    ask = card(page)
    expect(ask.locator("pre")).to_have_text("touch p1")
    expect(ask.get_by_role("button", name="Approve")).to_be_enabled()
    sent = decisions(page)
    ask.get_by_role("button", name="Approve").click()
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    expect(card(page)).to_have_count(0)
    expect(rows(page).first.locator(".lv-tool-result")).to_have_text(
        "exit code: 0\n(no output)"
    )
    assert [d["decision"] for d in sent] == ["approve"]


def test_a_reload_finds_the_paused_card_under_the_history(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = paused(page, site, model, "touch p2")
    open_app(page, site.url, wait_for_session(page))
    ask = card(page)
    expect(ask).to_contain_text(PAUSED)
    expect(ask.locator("pre")).to_have_text("touch p2")
    expect(ask).to_have_count(1)
    # Drawn with the history, not just asked: the keyboard stays put.
    expect(ask).not_to_be_focused()
    sent = decisions(page)
    ask.get_by_role("button", name="Approve").click()
    expect(card(page)).to_have_count(0)
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    assert [d["decision"] for d in sent] == ["approve"]


def test_denying_a_paused_card_resumes_the_run_with_the_reason(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = paused(page, site, model, "touch p3")
    open_app(page, site.url, wait_for_session(page))
    ask = card(page)
    ask.get_by_role("textbox", name="Reason for denying (optional)").fill("not now")
    ask.get_by_role("button", name="Deny").click()
    expect(card(page)).to_have_count(0)
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    denial = "Tool shell was not approved: not now"
    expect(rows(page).first.locator(".lv-tool-result")).to_have_text(denial)
    assert model.results() == [denial]
    # A reload keeps how the paused card was answered.
    open_app(page, site.url, wait_for_session(page))
    expect(badge(rows(page).first)).to_have_text("Denied")
    expect(badge(rows(page).first)).to_have_attribute("title", "Reason: not now")


def test_a_failed_answer_to_a_reloaded_paused_card_offers_it_again(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = paused(page, site, model, "touch p4")
    open_app(page, site.url, wait_for_session(page))
    page.route("**/api/chat/approve", lambda route: route.abort())
    card(page).get_by_role("button", name="Approve").click()
    expect(page.locator(".lv-toast", has_text=NOT_SENT)).to_be_visible()
    expect(card(page)).to_contain_text(PAUSED)
    page.unroute("**/api/chat/approve")
    card(page).get_by_role("button", name="Approve").click()
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
    gate.set()
    expect(reply(page)).to_have_text("Made.")


def test_a_resumed_run_that_ends_before_the_page_follows_it_is_shown(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    model.script(shell("touch p9"), Turn(text="Made."))
    open_app(page, site.url)
    send(page, "go")
    expect(card(page)).to_contain_text(PAUSED)
    chat_id = wait_for_session(page)
    open_app(page, site.url, chat_id)
    release = held(page, "**/api/chat/reconnect*")
    with page.expect_request("**/api/chat/reconnect*"):
        card(page).get_by_role("button", name="Approve").click()
    # The resumed run ends before the page's reconnect reaches the server.
    # Waiting on the page, not only sleeping: the held request reaches its
    # route only while Playwright runs.
    deadline = time.monotonic() + 10
    while True:
        page.wait_for_timeout(100)
        if not site.api("GET", f"/api/sessions/{chat_id}")["active_run_id"]:
            break
        assert time.monotonic() < deadline, "the resumed run did not end"
    release()
    expect(reply(page)).to_have_text("Made.")
    idle(page)


def test_another_tab_answering_a_paused_card_resumes_the_run_here_too(
    browser: Any,  # noqa: F811
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = paused(page, site, model, "touch p5")
    with new_page(browser) as other:
        open_app(other, site.url, wait_for_session(page))
        expect(card(other)).to_contain_text(PAUSED)
        card(other).get_by_role("button", name="Approve").click()
        expect(card(other)).to_have_count(0)
    expect(card(page)).to_have_count(0)
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
    gate.set()
    expect(reply(page)).to_have_text("Made.")


def test_a_card_that_paused_while_watched_goes_at_the_click(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = paused(page, site, model, "touch p6")
    idle(page)  # the stream that showed it has ended
    release = held(page, "**/api/chat/approve")
    try:
        card(page).get_by_role("button", name="Approve").click()
        expect(card(page)).to_have_count(0, timeout=2000)
    finally:
        release()
        gate.set()
    expect(reply(page)).to_have_text("Made.")


def test_a_failed_answer_to_a_card_that_paused_while_watched_offers_it_again(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = paused(page, site, model, "touch p7")
    idle(page)
    page.route("**/api/chat/approve", lambda route: route.abort())
    card(page).get_by_role("button", name="Approve").click()
    expect(page.locator(".lv-toast", has_text=NOT_SENT)).to_be_visible()
    expect(card(page)).to_contain_text(PAUSED)
    expect(card(page)).to_have_count(1)
    page.unroute("**/api/chat/approve")
    card(page).get_by_role("button", name="Approve").click()
    expect(card(page)).to_have_count(0)
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
    gate.set()
    expect(reply(page)).to_have_text("Made.")


def test_a_failed_answer_to_a_paused_card_keeps_what_it_was_given(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = paused(page, site, model, "touch p8")
    open_app(page, site.url, wait_for_session(page))
    ask = card(page)
    why = ask.get_by_role("textbox", name="Reason for denying (optional)")
    always = ask.get_by_role("checkbox", name="Always allow in this chat:")
    why.fill("not yet")
    always.check()
    page.route("**/api/chat/approve", lambda route: route.abort())
    ask.get_by_role("button", name="Deny").click()
    expect(page.locator(".lv-toast", has_text=NOT_SENT)).to_be_visible()
    expect(ask).to_contain_text(PAUSED)
    expect(why).to_have_value("not yet")
    expect(always).to_be_checked()
    page.unroute("**/api/chat/approve")
    ask.get_by_role("button", name="Deny").click()
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    assert model.results() == ["Tool shell was not approved: not yet"]
