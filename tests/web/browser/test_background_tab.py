"""The Files panel's Background tab and the line over the composer that opens
it (``background/background.js``): what the chat's commands and tasks are said to be
doing as they start, run and end; the unseen-failure flag; Stop from a row;
what a reload keeps; and that a list answered late — or a stop's answer — is
not drawn over the next chat's.

The work is started by the assistant itself (a stub model calls ``shell``
with ``background: true``, or ``spawn_subagent``), while the page looks on or
before it opens. ``_background_site.py`` says how.
Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._background_site import (
    ACTIVE,
    BUTTON,
    COUNT,
    ENDED,
    LIST,
    ROWS,
    TAB,
    Site,
    Step,
    held_command,
    new_chat,
    open_background,
    open_chat,
    row,
    serving_site,
    settle,
    token,
    unfold_ended,
    wait_for,
)
from ._files_panel_site import nothing_newer
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
    new_page,
)

pytestmark = pytest.mark.browser

WRAP = "#bg-strip"
GROUP = "#background-list .lv-files-group-label"  # "Running n", "Ended n"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        yield fresh
    site.model.let_go()  # a failed test's task does not run into the next


def line(page: Any, title: str) -> Any:
    """A row's second line: what it does now, or how it ended."""
    return row(page, title).locator(".lv-bg-line")


def stop(page: Any, title: str) -> Any:
    return row(page, title).locator('[data-part="stop"]')


def switch_chat(page: Any, chat: str) -> None:
    page.evaluate("id => window.lovia.openSession(id)", chat)


def test_with_nothing_in_the_background_there_is_no_button_and_the_tab_says_so(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    assert site.send(chat, "Hello")[0] == 200
    open_chat(page, site, chat)
    expect(page.locator(WRAP)).to_be_hidden()
    page.click("#files-btn")
    page.click(TAB)
    expect(page.locator(TAB)).to_have_class(ACTIVE)
    expect(page.locator(f"{LIST} .lv-files-empty-title")).to_have_text(
        "Nothing in the background"
    )
    expect(page.locator(f"{LIST} .lv-files-empty")).to_contain_text(
        "This chat’s subagent tasks and background commands show here."
    )
    expect(page.locator(COUNT)).to_have_text("")


def test_the_button_and_the_list_say_what_runs_and_what_ended(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    site.start_command(chat, held_command(token(), "listening\\n"), "Serve")
    site.start_command(chat, "printf 'x'")  # no title: shown as its command
    site.start_command(chat, "exit 3", "Broken")
    open_chat(page, site, chat)
    button = page.locator(BUTTON)
    expect(button).to_have_text("1 background task running")
    expect(button).to_have_attribute("data-tone", "steady")  # commands only
    expect(button).to_have_attribute("aria-expanded", "false")
    open_background(page)
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(page.locator(COUNT)).to_have_text("1")  # the tab counts what runs

    expect(page.locator(GROUP)).to_have_text(["Running 1", "Ended 2 · 1 failed"])
    expect(page.locator(ENDED)).to_have_attribute("aria-expanded", "false")
    expect(page.locator(ROWS)).to_have_count(1)  # the ended ones folded
    expect(line(page, "Serve")).to_have_text("listening")
    expect(row(page, "Serve").locator(".lv-bg-clock")).to_have_text(
        re.compile(r"^\d+:\d\d$")
    )
    expect(stop(page, "Serve")).to_have_attribute("aria-label", "Stop")
    unfold_ended(page)
    # Newest first.
    expect(page.locator(f"{ROWS} .lv-bg-name")).to_have_text(
        ["Serve", "Broken", "printf 'x'"]
    )
    expect(line(page, "Broken")).to_have_text("Failed · exit code 3")
    expect(line(page, "printf 'x'")).to_have_count(0)  # done: nothing to add
    expect(row(page, "printf 'x'").locator(".lv-bg-title")).to_have_class(
        re.compile(r"\blv-code\b")
    )
    expect(row(page, "Broken").locator(".lv-bg-title")).not_to_have_class(
        re.compile(r"\blv-code\b")
    )
    for ended in ("Broken", "printf 'x'"):
        expect(stop(page, ended)).to_have_count(0)
        expect(row(page, ended).locator(".lv-bg-clock")).to_have_text(
            re.compile(r"^\d+:\d\d$")
        )
    button.click()  # and closes the panel again
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(page.locator(LIST)).to_be_hidden()


def test_a_command_that_starts_and_ends_while_watched_moves_to_ended(
    page: Any, site: Site
) -> None:
    chat, gate = new_chat(), token()
    assert site.send(chat, "Hello")[0] == 200
    open_chat(page, site, chat)
    page.click("#files-btn")
    page.click(TAB)
    expect(page.locator(f"{LIST} .lv-files-empty-title")).to_be_visible()
    site.start_command(chat, held_command(gate), "Build")
    expect(row(page, "Build")).to_be_visible()
    expect(page.locator(GROUP)).to_have_text(["Running 1"])
    expect(page.locator(COUNT)).to_have_text("1")
    expect(page.locator(BUTTON)).to_have_text("1 background task running")
    site.release(gate)
    expect(page.locator(GROUP)).to_have_text(["Ended 1"])
    expect(page.locator(ENDED)).to_have_attribute("aria-expanded", "false")
    expect(page.locator(COUNT)).to_have_text("")
    expect(page.locator(BUTTON)).to_have_text("1 background task ended")
    expect(page.locator(BUTTON)).to_have_attribute("data-tone", "idle")


def test_a_failure_while_the_list_is_away_is_flagged_until_seen(
    page: Any, site: Site
) -> None:
    chat, gate = new_chat(), token()
    site.start_command(chat, held_command(gate, code=2), "Tests")
    open_chat(page, site, chat)
    button = page.locator(BUTTON)
    expect(button).to_have_text("1 background task running")
    site.release(gate)
    expect(button).to_have_attribute("data-tone", "failed")
    expect(button).to_have_text("1 background task failed")
    open_background(page)
    # Opened where the failure is, and seen.
    expect(page.locator(ENDED)).to_have_attribute("aria-expanded", "true")
    expect(line(page, "Tests")).to_have_text("Failed · exit code 2")
    expect(button).to_have_attribute("data-tone", "idle")
    expect(button).to_have_text("1 background task ended")


def test_a_failed_command_reads_the_same_in_its_card_and_its_row(
    page: Any, site: Site
) -> None:
    # The card's mark said "Exit code 5" in amber; the row, "Failed · exit
    # code 5" in red.
    chat, gate = new_chat(), token()
    site.start_command(chat, held_command(gate, code=5), "Lint")
    open_chat(page, site, chat)
    site.release(gate)
    mark = page.locator("details.lv-process-card .lv-context-trigger")
    expect(mark).to_have_text("Failed · exit code 5")
    open_background(page)
    expect(line(page, "Lint")).to_have_text("Failed · exit code 5")
    red = line(page, "Lint").evaluate("el => getComputedStyle(el).color")
    expect(mark).to_have_css("color", red)


def test_a_task_that_fails_while_watched_is_flagged_too(page: Any, site: Site) -> None:
    chat, gate = new_chat(), site.model.gate()
    site.spawn(chat, "Doomed", Step(gate=gate, status=400))
    open_chat(page, site, chat)
    button = page.locator(BUTTON)
    expect(button).to_have_attribute("data-tone", "running")
    gate.set()
    expect(button).to_have_attribute("data-tone", "failed")
    open_background(page)
    expect(page.locator(ENDED)).to_have_attribute("aria-expanded", "true")
    expect(line(page, "Doomed")).to_have_text("Failed")
    expect(button).to_have_attribute("data-tone", "idle")


def test_a_failure_that_was_over_before_the_page_opened_is_not_news(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    site.start_command(chat, "exit 4", "Old news")
    open_chat(page, site, chat)
    button = page.locator(BUTTON)
    expect(button).to_have_text("1 background task ended")
    expect(button).to_have_attribute("data-tone", "idle")
    open_background(page)
    expect(page.locator(ENDED)).to_have_attribute("aria-expanded", "false")


def test_stop_on_a_command_row_stops_it_at_once(page: Any, site: Site) -> None:
    chat = new_chat()
    proc = site.start_command(chat, held_command(token(), "up\\n"), "Serve")
    open_chat(page, site, chat)
    open_background(page)
    kill = f"**/api/sessions/{chat}/processes/{proc['process_id']}/kill"
    with page.expect_request(kill):
        stop(page, "Serve").click()
    expect(page.locator(GROUP)).to_have_text(["Ended 1"])
    unfold_ended(page)
    expect(line(page, "Serve")).to_have_text("Stopped by you")
    expect(page.locator(BUTTON)).to_have_attribute("data-tone", "idle")
    (listed,) = site.processes(chat)
    assert (listed["status"], listed["ended_by"]) == ("killed", "user")


def test_stop_on_a_task_row_asks_once_more(page: Any, site: Site) -> None:
    chat, gate = new_chat(), site.model.gate()
    task = site.spawn(chat, "Dig deep", Step(gate=gate, text="Found it."))
    open_chat(page, site, chat)
    button = page.locator(BUTTON)
    expect(button).to_have_text("1 background task running")
    expect(button).to_have_attribute("data-tone", "running")  # a task at work
    open_background(page)
    expect(line(page, "Dig deep")).to_have_text("Thinking…")
    asked: list[str] = []
    page.on("request", lambda r: asked.append(r.url) if "/chat/cancel" in r.url else 0)
    stop(page, "Dig deep").click()
    expect(stop(page, "Dig deep")).to_have_text("Confirm stop")
    settle(page)
    assert asked == []  # nothing sent on the first click
    with page.expect_request("**/api/chat/cancel*") as cancel:
        stop(page, "Dig deep").click()
    assert cancel.value.url.endswith(f"session_id={task['id']}")
    expect(line(page, "Dig deep")).to_have_text("Stopping")
    expect(stop(page, "Dig deep")).to_have_count(0)
    gate.set()  # the reply in flight ends: the stop is over
    expect(page.locator(GROUP)).to_have_text(["Ended 1"])
    unfold_ended(page)
    expect(line(page, "Dig deep")).to_have_text("Cancelled")


def test_a_running_commands_row_shows_its_newest_line_as_it_prints(
    page: Any, site: Site
) -> None:
    chat, first, second = new_chat(), token(), token()
    command = f"printf 'one\\n'; {wait_for(first)}; printf 'two\\n'; {wait_for(second)}"
    site.start_command(chat, command, "Printer")
    open_chat(page, site, chat)
    open_background(page)
    expect(line(page, "Printer")).to_have_text("one")
    site.release(first)
    # No event tells of output: the list asks again while it is on screen.
    expect(line(page, "Printer")).to_have_text("two", timeout=10_000)
    site.release(second)


def test_escape_takes_back_a_task_rows_confirm_stop_at_once(
    page: Any, site: Site
) -> None:
    chat, gate = new_chat(), site.model.gate()
    site.spawn(chat, "Hold on", Step(gate=gate, text="Held."))
    open_chat(page, site, chat)
    open_background(page)
    asked: list[str] = []
    page.on("request", lambda r: asked.append(r.url) if "/chat/cancel" in r.url else 0)
    stop(page, "Hold on").click()
    expect(stop(page, "Hold on")).to_have_text("Confirm stop")
    expect(stop(page, "Hold on")).to_be_focused()
    page.keyboard.press("Escape")
    # At once: well before the question would lapse on its own (4 s).
    expect(stop(page, "Hold on")).to_have_attribute("aria-label", "Stop", timeout=1000)
    expect(stop(page, "Hold on")).to_be_focused()
    expect(page.locator(TAB)).to_have_class(ACTIVE)  # the panel stays
    settle(page)
    assert asked == []


def test_after_a_rows_stop_the_keyboard_stays_in_the_list(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    site.start_command(chat, held_command(token(), "a\\n"), "Older")
    site.start_command(chat, held_command(token(), "b\\n"), "Newer")
    open_chat(page, site, chat)
    open_background(page)
    expect(page.locator(f"{ROWS} .lv-bg-name")).to_have_text(["Newer", "Older"])
    stop(page, "Newer").click()
    expect(page.locator(GROUP)).to_have_text(["Running 1", "Ended 1"])
    # It went to the folded group: the row now in its place has the keyboard.
    expect(row(page, "Older").locator(".lv-bg-main")).to_be_focused()
    stop(page, "Older").click()
    expect(page.locator(GROUP)).to_have_text(["Ended 2"])
    expect(page.locator(ENDED)).to_be_focused()  # no row left in its place


def test_a_page_opened_from_a_row_takes_the_keyboard_and_gives_it_back(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    site.start_command(chat, held_command(token(), "up\\n"), "Keyed")
    open_chat(page, site, chat)
    open_background(page)
    main = row(page, "Keyed").locator(".lv-bg-main")
    main.focus()
    page.keyboard.press("Enter")
    expect(page.locator("#files-viewer-name")).to_have_text("Keyed")
    expect(page.locator("#files-viewer-back")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator(LIST)).to_be_visible()
    expect(main).to_be_focused()


def test_a_task_waiting_on_approval_comes_first_and_says_so(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    # Reading a .env asks in every mode: the task waits on the user.
    asks = Step(call=("read_file", {"path": ".env"}))
    task = site.spawn(chat, "Read the env", asks)
    site.start_command(chat, held_command(token()), "Later command")
    open_chat(page, site, chat)
    button = page.locator(BUTTON)
    expect(button).to_have_text("1 background task awaiting your approval")
    expect(button).to_have_attribute("data-tone", "approval")
    open_background(page)
    # Waiting on the user first, though the command started later.
    expect(page.locator(f"{ROWS} .lv-bg-name").first).to_contain_text("Read the env")
    expect(line(page, "Read the env")).to_have_text("Needs approval")
    expect(row(page, "Read the env").locator(".lv-bg-clock")).to_have_count(0)
    expect(stop(page, "Read the env")).to_have_count(1)
    assert site.cancel(task["id"]) == 200


def test_a_reload_keeps_the_tab_and_its_list(page: Any, site: Site) -> None:
    chat = new_chat()
    site.start_command(chat, held_command(token(), "on\\n"), "Watcher")
    open_chat(page, site, chat)
    open_background(page)
    expect(line(page, "Watcher")).to_have_text("on")
    load(page, f"{site.url}?session={chat}")
    expect(page.locator(TAB)).to_have_class(ACTIVE)
    expect(line(page, "Watcher")).to_have_text("on")
    expect(page.locator(BUTTON)).to_have_attribute("aria-expanded", "true")


def test_switching_chats_shows_the_other_chats_work_and_drops_a_late_list(
    page: Any, site: Site
) -> None:
    first, second = new_chat(), new_chat()
    site.start_command(first, held_command(token()), "Alpha")
    site.start_command(second, "printf 'b'", "Beta")
    open_chat(page, site, first)
    open_background(page)
    expect(row(page, "Alpha")).to_be_visible()
    listing = f"**/api/sessions/{first}/processes"
    release = held(page, listing)
    with page.expect_request(listing):
        page.click("#files-tab-browse")
        page.click(TAB)  # coming back to the tab asks for the list again
    switch_chat(page, second)
    expect(page.locator(GROUP)).to_have_text(["Ended 1"])
    unfold_ended(page)
    expect(page.locator(f"{ROWS} .lv-bg-name")).to_have_text(["Beta"])
    # A newer list of the second chat could otherwise put right what the late
    # one drew before the test looks.
    with nothing_newer(page, f"**/api/sessions/{second}/processes"):
        release()
        expect(page.locator(f"{ROWS} .lv-bg-name")).to_have_text(["Beta"])
        expect(page.locator(GROUP)).to_have_text(["Ended 1"])
        expect(page.locator(COUNT)).to_have_text("")


def test_a_late_stop_answer_is_not_drawn_into_the_next_chat(
    page: Any, site: Site
) -> None:
    first, second = new_chat(), new_chat()
    site.start_command(first, held_command(token()), "Alpha")
    site.start_command(second, held_command(token()), "Beta")
    open_chat(page, site, first)
    open_background(page)
    kill = f"**/api/sessions/{first}/processes/*/kill"
    release = held(page, kill)
    with page.expect_request(kill):
        stop(page, "Alpha").click()
    switch_chat(page, second)
    expect(page.locator(f"{ROWS} .lv-bg-name")).to_have_text(["Beta"])
    with nothing_newer(page, f"**/api/sessions/{second}/processes"):
        release()
        expect(page.locator(f"{ROWS} .lv-bg-name")).to_have_text(["Beta"])
        expect(page.locator(GROUP)).to_have_text(["Running 1"])
        expect(page.locator(BUTTON)).to_have_text("1 background task running")
