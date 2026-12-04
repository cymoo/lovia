"""The agent's plan (``chat/plan.js``): the plan line above the composer
during and after a run, its open list, and the row each plan update leaves
in the reply — as a run draws them and as a reload or another chat finds
them.

The model is a stub in this process (``_chat_widgets_site.py``) whose calls
write the plan a test scripts and wait while a test holds them. Skipped
without ``playwright``.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import (
    Model,
    Site,
    Step,
    chat,
    config,
    fresh_model,  # noqa: F401  (a fixture)
    idle,
    model,  # noqa: F401  (a fixture)
    open_app,
    send,
    serving_site,
    todo,
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)

pytestmark = pytest.mark.browser
PLAN = "#plan"
STEP = "#plan-toggle .lv-plan-step"
COUNT = "#plan-toggle .lv-plan-count"
ROWS = "#transcript .lv-tool--plan .lv-tool-summary"
IDLE = re.compile(r"\blv-idle\b")
DONE = re.compile(r"\blv-done\b")

THREE = [todo("Read", "in_progress", "Reading"), todo("Write"), todo("Ship")]
ONE_DONE = [
    todo("Read", "completed"),
    todo("Write", "in_progress", "Writing"),
    todo("Ship"),
]


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("plan"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def planned(page: Any, site: Site, model: Model, steps: list) -> str:  # noqa: F811
    """A new chat whose one run went through ``steps``; its id."""
    model.steps = steps
    open_app(page, site.url)
    send(page, "make a plan")
    chat_id = wait_for_session(page)
    idle(page)
    return chat_id


def test_the_line_follows_a_run_through_its_plan(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = threading.Event()
    model.steps = [Step(todos=THREE), Step(todos=ONE_DONE, gate=gate), Step()]
    open_app(page, site.url)
    expect(page.locator(PLAN)).to_be_hidden()
    send(page, "make a plan")
    # The first update landed; the run is still going (its next call held).
    expect(page.locator(STEP)).to_have_text("Reading")  # the step's -ing form
    expect(page.locator(COUNT)).to_have_text("0/3")
    expect(page.locator(PLAN)).not_to_have_class(IDLE)
    expect(page.locator("#plan-toggle .lv-plan-mark svg")).to_have_count(1)  # spins
    expect(page.locator("#plan-toggle")).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#plan-list")).to_be_hidden()
    expect(page.locator(ROWS)).to_have_text(["Plan 0/3 · Now “Reading”"])
    gate.set()
    idle(page)
    # Work is left once the run is over: the line stays, muted, its step
    # read as the task it is, waiting (a ring, not a spinner).
    expect(page.locator(PLAN)).to_have_class(IDLE)
    expect(page.locator(STEP)).to_have_text("Write")
    expect(page.locator(COUNT)).to_have_text("1/3")
    expect(page.locator("#plan-toggle .lv-plan-mark svg")).to_have_count(0)
    expect(page.locator(ROWS)).to_have_text(
        ["Plan 0/3 · Now “Reading”", "Plan 1/3 · Now “Writing”"]
    )


def test_a_row_opens_to_the_plan_as_of_its_update(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    planned(page, site, model, [Step(todos=THREE), Step(todos=ONE_DONE), Step()])
    rows = page.locator("#transcript .lv-tool--plan")
    expect(rows).to_have_count(2)
    expect(rows.first).to_have_attribute("data-label", "Plan")
    page.locator("#transcript .lv-turn.lv-assistant details").first.evaluate(
        "d => { d.open = true; d.querySelectorAll('details').forEach(x => x.open = true); }"
    )
    first = rows.nth(0).locator(".lv-plan-list .lv-plan-item")
    expect(first).to_have_text(["Reading", "Write", "Ship"])
    expect(first.nth(0)).to_have_class(re.compile(r"\blv-in_progress\b"))
    second = rows.nth(1).locator(".lv-plan-list .lv-plan-item")
    expect(second).to_have_text(["Read", "Writing", "Ship"])
    expect(second.nth(0)).to_have_class(re.compile(r"\blv-completed\b"))


def test_a_plan_with_nothing_in_progress_names_the_next_step(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    steps = [Step(todos=[todo("Read", "completed"), todo("Write")]), Step()]
    planned(page, site, model, steps)
    expect(page.locator(STEP)).to_have_text("Next: Write")
    expect(page.locator(COUNT)).to_have_text("1/2")
    expect(page.locator(ROWS)).to_have_text(["Plan 1/2 · Next: Write"])


def test_a_plan_finished_in_a_run_says_so_until_the_run_ends(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = threading.Event()
    finished = [todo("Read", "completed"), todo("Write", "completed")]
    model.steps = [Step(todos=THREE), Step(todos=finished), Step(gate=gate)]
    open_app(page, site.url)
    send(page, "make a plan")
    expect(page.locator(STEP)).to_have_text("Plan complete")
    expect(page.locator(COUNT)).to_have_text("2/2")
    expect(page.locator(PLAN)).to_have_class(DONE)
    expect(page.locator(PLAN)).to_be_visible()
    gate.set()
    idle(page)
    expect(page.locator(PLAN)).to_be_hidden()
    expect(page.locator(ROWS).last).to_have_text("Plan 2/2 · All done")


def test_a_cleared_plan_takes_the_line_away(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = threading.Event()
    model.steps = [Step(todos=THREE), Step(todos=[], gate=gate), Step()]
    open_app(page, site.url)
    send(page, "make a plan")
    expect(page.locator(PLAN)).to_be_visible()
    gate.set()
    idle(page)
    expect(page.locator(PLAN)).to_be_hidden()
    expect(page.locator(ROWS)).to_have_text(
        ["Plan 0/3 · Now “Reading”", "Cleared the plan"]
    )


def test_the_open_list_stays_open_across_a_reload(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    chat_id = planned(page, site, model, [Step(todos=ONE_DONE), Step()])
    toggle = page.locator("#plan-toggle")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    items = page.locator("#plan-list .lv-plan-item")
    # No run at it: the step in progress waits, under its task's words.
    expect(items).to_have_text(["Read", "Write", "Ship"])
    expect(items.nth(1)).to_have_class(re.compile(r"\blv-current\b"))
    expect(items.nth(1)).to_have_class(re.compile(r"\blv-pending\b"))
    open_app(page, site.url, chat_id)
    # Read back from the chat's history, still idle, still open.
    expect(page.locator(STEP)).to_have_text("Write")
    expect(page.locator(PLAN)).to_have_class(IDLE)
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(items).to_have_text(["Read", "Write", "Ship"])
    toggle.click()
    expect(page.locator("#plan-list")).to_be_hidden()
    open_app(page, site.url, chat_id)
    expect(page.locator(STEP)).to_have_text("Write")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#plan-list")).to_be_hidden()


def test_escape_closes_the_open_list(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    planned(page, site, model, [Step(todos=ONE_DONE), Step()])
    toggle = page.locator("#plan-toggle")
    toggle.click()
    expect(page.locator("#plan-list")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#plan-list")).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(toggle).to_be_focused()
    # From inside the list (a scroller takes the focus), back to the line.
    toggle.click()
    page.locator("#plan-list").evaluate("el => { el.tabIndex = -1; el.focus(); }")
    page.keyboard.press("Escape")
    expect(page.locator("#plan-list")).to_be_hidden()
    expect(toggle).to_be_focused()


def test_each_chat_keeps_its_list_open_or_closed(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    first = planned(page, site, model, [Step(todos=ONE_DONE), Step()])
    second = planned(page, site, model, [Step(todos=THREE), Step()])
    toggle = page.locator("#plan-toggle")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    toggle.click()
    expect(page.locator("#plan-list")).to_be_visible()
    page.evaluate("id => window.lovia.openSession(id)", first)
    expect(page.locator(STEP)).to_have_text("Write")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#plan-list")).to_be_hidden()
    page.evaluate("id => window.lovia.openSession(id)", second)
    expect(page.locator(STEP)).to_have_text("Read")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    # And so after a reload.
    open_app(page, site.url, first)
    expect(page.locator(STEP)).to_have_text("Write")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    open_app(page, site.url, second)
    expect(page.locator(STEP)).to_have_text("Read")
    expect(toggle).to_have_attribute("aria-expanded", "true")


def test_each_chat_shows_its_own_plan(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    ids = site.chats(chat("No plan here"))
    chat_id = planned(page, site, model, [Step(todos=ONE_DONE), Step()])
    page.evaluate("id => window.lovia.openSession(id)", ids["No plan here"])
    expect(page.locator("#chat-title")).to_have_text("No plan here")
    expect(page.locator(PLAN)).to_be_hidden()
    page.evaluate("id => window.lovia.openSession(id)", chat_id)
    expect(page.locator(STEP)).to_have_text("Write")
    page.evaluate("() => window.lovia.newChat()")
    expect(page.locator(PLAN)).to_be_hidden()


def test_a_chat_left_mid_run_shows_its_live_plan_on_return(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    ids = site.chats(chat("Elsewhere"))
    gate = threading.Event()
    model.steps = [Step(todos=THREE), Step(gate=gate)]
    open_app(page, site.url)
    send(page, "make a plan")
    chat_id = wait_for_session(page)
    expect(page.locator(STEP)).to_have_text("Reading")
    page.evaluate("id => window.lovia.openSession(id)", ids["Elsewhere"])
    expect(page.locator(PLAN)).to_be_hidden()
    page.evaluate("id => window.lovia.openSession(id)", chat_id)
    # Still running: the step reads as being done, not as waiting.
    expect(page.locator(STEP)).to_have_text("Reading")
    expect(page.locator(PLAN)).not_to_have_class(IDLE)
    gate.set()
    idle(page)
    expect(page.locator(PLAN)).to_have_class(IDLE)
    expect(page.locator(STEP)).to_have_text("Read")


def test_a_late_history_does_not_put_its_plan_on_the_chat_opened_since(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    ids = site.chats(chat("Opened after"))
    chat_id = planned(page, site, model, [Step(todos=ONE_DONE), Step()])
    page.evaluate("() => window.lovia.newChat()")
    expect(page.locator(PLAN)).to_be_hidden()
    release = held(page, f"**/api/sessions/{chat_id}*")
    page.evaluate("id => { window.lovia.openSession(id); }", chat_id)
    page.evaluate("id => { window.lovia.openSession(id); }", ids["Opened after"])
    expect(page.locator("#chat-title")).to_have_text("Opened after")
    release()
    expect(page.locator("#chat-title")).to_have_text("Opened after")
    expect(page.locator(PLAN)).to_be_hidden()
