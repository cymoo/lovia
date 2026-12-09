"""A subagent task's page in the Files panel's viewer (``background/task-view.js``):
what it was asked, what it is doing, what it reported or how it failed; its
Stop and its way to the task's own chat; and that a summary answered late is
not drawn into another task's page.

The tasks are spawned by the assistant itself (a stub model calls
``spawn_subagent``), and their own runs answer as each test scripts them; a
run that waits on a gate stays at work until the test lets it go.
``_background_site.py`` says how. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._background_site import (
    BODY,
    BUTTON,
    INFO,
    NAME,
    PARENT,
    Site,
    Step,
    back_to_list,
    expect_clipboard,
    new_chat,
    open_background,
    open_chat,
    open_item,
    row,
    serving_site,
    token,
    unfold_ended,
    wait_for,
)
from ._files_panel_site import nothing_newer
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    more_action,
    new_page,
)

pytestmark = pytest.mark.browser

STATUS = f"{INFO} .lv-proc-info-meta > span:first-child"
ACTIONS = f"{INFO} .lv-proc-info-actions"
PROMPT = f"{BODY} details.lv-task-prompt"
STEP = f"{BODY} .lv-task-step"
ANSWER_HEAD = f"{BODY} .lv-task-answer-head"
ANSWER = f"{BODY} .lv-turn .lv-body"
NOTE = f"{BODY} .lv-proc-note"
DANGER = re.compile(r"\blv-danger\b")


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.context.grant_permissions(["clipboard-read", "clipboard-write"])
        yield fresh
    site.model.let_go()  # a failed test's task does not run into the next


def action(page: Any, name: str) -> Any:
    return page.locator(ACTIONS).get_by_role("button", name=name)


def test_a_running_tasks_page_follows_it_to_its_report(page: Any, site: Site) -> None:
    chat, gate = new_chat(), site.model.gate()
    report = "All **good**: nothing to fix."
    task = site.spawn(chat, "Look around", Step(gate=gate, text=report))
    open_chat(page, site, chat)
    open_background(page)
    open_item(page, "Look around")
    expect(page.locator(NAME)).to_have_text(task["title"])
    expect(page.locator(STATUS)).to_have_text(re.compile(r"^Running \d+:\d\d$"))
    expect(action(page, "Stop")).to_be_visible()
    expect(action(page, "Open full chat")).to_be_visible()
    expect(page.locator(f"{PROMPT} > summary")).to_have_text("What it was asked")
    expect(page.locator(PROMPT)).not_to_have_attribute("open", "")
    expect(page.locator(f"{PROMPT} .lv-task-prompt-body")).to_have_text(task["title"])
    expect(page.locator(STEP)).to_have_text("Thinking…")
    expect(page.locator(ANSWER_HEAD)).to_have_count(0)

    gate.set()
    expect(page.locator(STATUS)).to_have_text(re.compile(r"^Done · \d+:\d\d$"))
    expect(page.locator(STATUS)).not_to_have_class(DANGER)
    expect(action(page, "Stop")).to_have_count(0)
    expect(action(page, "Open full chat")).to_be_visible()
    expect(page.locator(STEP)).to_be_hidden()
    expect(page.locator(ANSWER_HEAD)).to_have_text("Report")
    # Drawn as Markdown, as a reply is.
    expect(page.locator(ANSWER)).to_have_text("All good: nothing to fix.")
    expect(page.locator(f"{ANSWER} strong")).to_have_text("good")
    more_action(page, "Copy content")  # the viewer's Copy: the report
    expect(page.locator(".lv-toast")).to_contain_text("Content copied")
    expect_clipboard(page, report)


def test_a_tasks_step_shows_on_its_row_and_its_page_as_it_moves(
    page: Any, site: Site
) -> None:
    chat, gate, go = new_chat(), site.model.gate(), token()
    call = ("shell", {"command": wait_for(go), "description": "Wait for the go"})
    site.spawn(chat, "Slow task", Step(gate=gate, call=call), Step(text="Waited."))
    open_chat(page, site, chat)
    open_background(page)
    step_line = row(page, "Slow task").locator(".lv-bg-line")
    expect(step_line).to_have_text("Thinking…")
    gate.set()  # now in its command: no event says so, the list asks again
    expect(step_line).to_have_text("Wait for the go", timeout=10_000)
    open_item(page, "Slow task")
    expect(page.locator(STEP)).to_have_text("Wait for the go")
    site.release(go)
    expect(page.locator(STATUS)).to_have_text(re.compile(r"^Done · \d+:\d\d$"))
    expect(page.locator(STEP)).to_be_hidden()
    expect(page.locator(ANSWER)).to_have_text("Waited.")


def test_a_failed_tasks_page_says_how_it_failed(page: Any, site: Site) -> None:
    chat = new_chat()
    site.spawn(chat, "Break it", Step(status=400))
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Break it")
    expect(page.locator(STATUS)).to_have_text(re.compile(r"^Failed · \d+:\d\d$"))
    expect(page.locator(STATUS)).to_have_class(DANGER)
    expect(action(page, "Stop")).to_have_count(0)
    expect(page.locator(ANSWER_HEAD)).to_have_text("Failed")
    expect(page.locator(ANSWER)).to_contain_text("the stub said no")


def test_stop_on_a_tasks_page_asks_once_more(page: Any, site: Site) -> None:
    chat, gate = new_chat(), site.model.gate()
    task = site.spawn(chat, "Take long", Step(gate=gate, text="Too late."))
    open_chat(page, site, chat)
    open_background(page)
    open_item(page, "Take long")
    stop = page.locator(ACTIONS).locator("button").first
    expect(stop).to_have_text("Stop")
    asked: list[str] = []
    page.on("request", lambda r: asked.append(r.url) if "/chat/cancel" in r.url else 0)
    stop.click()
    expect(stop).to_have_text("Confirm stop")
    expect(stop).to_have_class(re.compile(r"\blv-btn-danger\b"))
    assert asked == []  # nothing sent on the first click
    with page.expect_request("**/api/chat/cancel*") as cancel:
        stop.click()
    assert cancel.value.url.endswith(f"session_id={task['id']}")
    # Off the live runs at once; over once the model's reply in flight ends.
    expect(page.locator(STATUS)).to_have_text("Stopping")
    expect(action(page, "Stop")).to_have_count(0)
    gate.set()
    expect(page.locator(STATUS)).to_have_text(re.compile(r"^Cancelled · \d+:\d\d$"))
    expect(page.locator(ANSWER_HEAD)).to_have_count(0)  # its last words: no report


def test_escape_takes_back_a_tasks_page_confirm_stop_and_keeps_the_page(
    page: Any, site: Site
) -> None:
    chat, gate = new_chat(), site.model.gate()
    site.spawn(chat, "Wait here", Step(gate=gate, text="Waited."))
    open_chat(page, site, chat)
    open_background(page)
    open_item(page, "Wait here")
    stop = page.locator(ACTIONS).locator("button").first
    stop.click()
    expect(stop).to_have_text("Confirm stop")
    page.keyboard.press("Escape")
    # At once (the question lapses on its own after 4 s), and the page stays.
    expect(stop).to_have_text("Stop", timeout=1000)
    expect(stop).to_be_focused()
    expect(page.locator(NAME)).to_contain_text("Wait here")


def test_open_full_chat_goes_to_the_tasks_chat_and_back(page: Any, site: Site) -> None:
    chat = new_chat()
    task = site.spawn(chat, "Report back", Step(text="Reported."))
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Report back")
    action(page, "Open full chat").click()
    expect(page).to_have_url(re.compile(f"session={task['id']}"))
    expect(page.locator("#transcript")).to_contain_text("Reported.")
    expect(page.locator(PARENT)).to_have_text("Back to main chat")
    expect(
        page.locator(BUTTON)
    ).to_be_hidden()  # the task's chat has no work of its own
    page.click(PARENT)
    expect(page).to_have_url(re.compile(f"session={chat}"))
    expect(page.locator(PARENT)).to_be_hidden()
    expect(page.locator(BUTTON)).to_have_text("1 background task ended")


def test_a_late_summary_is_not_drawn_into_the_next_tasks_page(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    first = site.spawn(chat, "First task", Step(text="First report."))
    second = site.spawn(chat, "Second task", Step(text="Second report."))
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    summary = f"**/api/sessions/{first['id']}/summary"
    release = held(page, summary)
    with page.expect_request(summary):
        open_item(page, "First task")
    back_to_list(page)
    open_item(page, "Second task")
    expect(page.locator(ANSWER)).to_have_text("Second report.")
    # A newer summary of the second task could otherwise put right what the
    # late one drew before the test looks.
    with nothing_newer(page, f"**/api/sessions/{second['id']}/summary"):
        release()
        expect(page.locator(NAME)).to_contain_text("Second task")
        expect(page.locator(ANSWER)).to_have_text("Second report.")
        expect(page.locator(f"{PROMPT} .lv-task-prompt-body")).to_contain_text(
            "Second task"
        )


def test_a_spawn_cards_view_task_opens_its_page(page: Any, site: Site) -> None:
    chat = new_chat()
    site.spawn(chat, "From the card", Step(text="Carded."))
    open_chat(page, site, chat)
    page.locator("#transcript .lv-activity > summary").first.click()  # its steps
    page.get_by_role("button", name="View task").click()
    expect(page.locator("#files-tab-background")).to_have_class(
        re.compile(r"\blv-active\b")
    )
    expect(page.locator(NAME)).to_contain_text("From the card")
    expect(page.locator(ANSWER)).to_have_text("Carded.")
    expect(page.locator(NOTE)).to_be_hidden()
