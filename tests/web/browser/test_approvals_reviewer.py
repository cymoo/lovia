"""A call the agent's reviewer approved (``approval_handler``, asked before
the card): no card, and its row's badge says the reviewer approved it —
live, after a reload, and under a call id an earlier call already used.

The model is a stub in this process (``_approvals_site.py``); the server's
reviewer approves a command whose arguments say "reviewed". Skipped without
``playwright``.
"""

from __future__ import annotations

import itertools
import re
from typing import Any, Iterator

import pytest

from ._approvals_site import (
    Model,
    Turn,
    badge,
    card,
    coding,
    fresh_model,  # noqa: F401  (a fixture)
    hold_review,
    model,  # noqa: F401  (a fixture)
    rows,
    serving_site,
    shell,
)
from ._chat_widgets_site import Site, idle, open_app, send, wait_for_session
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
BY_REVIEWER = "The reviewer approved this call"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    root = tmp_path_factory.mktemp("reviewer")
    with serving_site(root, coding(model.url), reviewer=True) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def reply(page: Any) -> Any:
    return page.locator("#transcript .lv-turn.lv-assistant .lv-body").last


def test_a_call_the_reviewer_approved_runs_with_no_card(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    opener = model.fresh()
    model.script(shell("touch reviewed.txt"), Turn(text="Made."))
    open_app(page, site.url)
    send(page, opener)
    expect(reply(page)).to_have_text("Made.")
    expect(page.locator("#transcript .lv-approval")).to_have_count(0)
    row = rows(page).first
    expect(badge(row)).to_have_text("Approved")
    expect(badge(row)).to_have_attribute("title", BY_REVIEWER)
    expect(row.locator(".lv-tool-result")).to_have_text("exit code: 0\n(no output)")
    # A reload draws the same badge, from what the server kept.
    open_app(page, site.url, wait_for_session(page))
    again = rows(page).first
    expect(badge(again)).to_have_text("Approved")
    expect(badge(again)).to_have_attribute("title", BY_REVIEWER)


def test_a_reused_call_id_gets_a_badge_of_its_own(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    # A provider that names every call call_0: the first is approved by the
    # person on its card, the next by the reviewer, under the same id.
    model.ids = itertools.repeat(0)
    try:
        opener = model.fresh()
        model.script(
            shell("touch mine.txt"),
            Turn(text="First."),
            shell("touch reviewed.txt"),
            Turn(text="Second."),
        )
        open_app(page, site.url)
        send(page, opener)
        card(page).get_by_role("button", name="Approve").click()
        expect(reply(page)).to_have_text("First.")
        idle(page)
        send(page, "again")
        expect(reply(page)).to_have_text("Second.")
        first, second = rows(page).nth(0), rows(page).nth(1)
        expect(badge(second)).to_have_text("Approved")
        expect(badge(second)).to_have_attribute("title", BY_REVIEWER)
        # The person's approval on the earlier call stays theirs.
        expect(badge(first)).to_have_text("Approved")
        expect(badge(first)).not_to_have_attribute("title", re.compile("."))
        # After a reload: the server keeps the last settlement under the id,
        # and it goes on the last call that has it.
        open_app(page, site.url, wait_for_session(page))
        expect(badge(rows(page).nth(1))).to_have_attribute("title", BY_REVIEWER)
    finally:
        model.ids = itertools.count(1000)


def test_a_call_a_mode_switch_refused_before_its_card_gets_a_row_of_its_own(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    # While the reviewer thinks, the chat goes View only: the new mode
    # refuses the call, settled with no card ever drawn — under the id an
    # earlier, approved call already used.
    model.ids = itertools.repeat(0)
    try:
        opener = model.fresh()
        model.script(
            shell("touch mine.txt"),
            Turn(text="First."),
            shell("touch held.txt"),
            Turn(text="Second."),
        )
        open_app(page, site.url)
        send(page, opener)
        card(page).get_by_role("button", name="Approve").click()
        expect(reply(page)).to_have_text("First.")
        idle(page)
        send(page, "again")
        with hold_review(site):
            page.click("#mode-chip")
            menu = page.locator(".lv-mode-menu", has_text="Permission mode")
            # The PATCH answers once the live run is on the new mode.
            with page.expect_response(
                lambda r: "/api/sessions/" in r.url and r.request.method == "PATCH"
            ):
                menu.get_by_role("menuitemradio", name="View only").click()
        expect(reply(page)).to_have_text("Second.")
        expect(page.locator("#transcript .lv-approval")).to_have_count(0)
        expect(rows(page)).to_have_count(2)
        first, second = rows(page).nth(0), rows(page).nth(1)
        # The refused call's own row, with its own details and badge.
        expect(second.locator("summary")).to_contain_text("touch held.txt")
        expect(second.locator(".lv-tool-result")).to_contain_text("not approved")
        expect(badge(second)).to_have_text("Denied")
        expect(badge(second)).to_have_attribute(
            "title", "Decided by the permission mode the chat was switched to"
        )
        # The person's approval of the earlier call stays as it was.
        expect(badge(first)).to_have_text("Approved")
        expect(badge(first)).not_to_have_attribute("title", re.compile("."))
    finally:
        model.ids = itertools.count(2000)
