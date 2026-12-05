"""The line over the composer that says how the chat's background work stands
and opens the Background tab, and the tab's Clear finished
(``files/background.js``): which of the four states it shows, that a click
opens and closes the tab, that the topbar keeps only a task's way back, and
that a clear hides what ended — kept on the server, taken back by Undo, and
never what runs or ends later. Also the ended group's failures first.

The work is started by the assistant itself, as in ``_background_site.py``.
Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._background_site import (
    ACTIVE,
    BUTTON,
    ENDED,
    LIST,
    PARENT,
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
    token,
    unfold_ended,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
    new_page,
)

pytestmark = pytest.mark.browser

SLOT = "#bg-strip"
GROUP = "#background-list .lv-files-group-label"
CLEAR = '#background-list [data-part="clear"]'
TOAST = ".lv-toast"
UNDO = ".lv-toast .lv-toast-action"
NAMES = f"{ROWS} .lv-bg-name"
SESSION = re.compile(r"/api/sessions/[^/?]+$")


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        yield fresh
    site.model.let_go()  # a failed test's task does not run into the next


def strip(page: Any) -> Any:
    return page.locator(BUTTON)


def clear(page: Any) -> None:
    def saved(res: Any) -> bool:  # a refresh may GET the same URL meanwhile
        return res.request.method == "PATCH" and bool(SESSION.search(res.url))

    with page.expect_response(saved) as res:
        page.click(CLEAR)
    assert res.value.ok


# ---- The line ---------------------------------------------------------------------


def test_with_nothing_in_the_background_there_is_no_line_and_no_topbar_button(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    assert site.send(chat, "Hello")[0] == 200
    open_chat(page, site, chat)
    expect(page.locator(SLOT)).to_be_hidden()
    expect(strip(page)).to_have_count(0)
    expect(page.locator(PARENT)).to_be_hidden()  # not a task's chat
    expect(page.locator("#tasks-btn")).to_have_count(0)  # the button is gone


def shimmers(page: Any) -> bool:
    text = strip(page).locator(".lv-bg-strip-text")
    return bool(text.evaluate("el => getComputedStyle(el).animationName !== 'none'"))


def test_running_counts_and_only_a_task_at_work_shimmers(page: Any, site: Site) -> None:
    chat = new_chat()
    site.start_command(chat, held_command(token()), "Older")
    site.start_command(chat, held_command(token()), "Newer")
    open_chat(page, site, chat)
    expect(strip(page)).to_have_text("2 background tasks running")
    # Only commands: a dev server runs for hours, nothing moves.
    expect(strip(page)).to_have_attribute("data-tone", "steady")
    assert not shimmers(page)
    expect(page.locator(".lv-topbar")).not_to_contain_text("running")
    gate = site.model.gate()
    site.spawn(chat, "Dig", Step(gate=gate, text="Dug."))
    expect(strip(page)).to_have_text("3 background tasks running")
    expect(strip(page)).to_have_attribute("data-tone", "running")
    assert shimmers(page)
    page.emulate_media(reduced_motion="reduce")
    assert not shimmers(page)
    color = (
        strip(page)
        .locator(".lv-bg-strip-text")
        .evaluate("el => getComputedStyle(el).color")
    )
    assert color != "rgba(0, 0, 0, 0)"  # still readable without the sweep
    gate.set()


def test_ended_says_how_many_ended(page: Any, site: Site) -> None:
    chat = new_chat()
    for title in ("One", "Two", "Three"):
        site.start_command(chat, "printf 'x'", title)
    open_chat(page, site, chat)
    expect(strip(page)).to_have_text("3 background tasks ended")
    expect(strip(page)).to_have_attribute("data-tone", "idle")
    assert not shimmers(page)


def test_a_failure_seen_happening_is_told_until_the_tab_shows_it(
    page: Any, site: Site
) -> None:
    chat, gate = new_chat(), token()
    site.start_command(chat, held_command(gate, code=2), "Unit tests")
    open_chat(page, site, chat)
    expect(strip(page)).to_have_text("1 background task running")
    site.release(gate)
    expect(strip(page)).to_have_text("1 background task failed")
    expect(strip(page)).to_have_attribute("data-tone", "failed")
    open_background(page)
    expect(strip(page)).to_have_text("1 background task ended")


def test_a_task_waiting_on_approval_comes_first(page: Any, site: Site) -> None:
    chat = new_chat()
    site.start_command(chat, held_command(token()), "Serve")
    # Reading a .env asks in every mode: the task waits on the user.
    task = site.spawn(chat, "Read the env", Step(call=("read_file", {"path": ".env"})))
    open_chat(page, site, chat)
    expect(strip(page)).to_have_text("1 background task awaiting your approval")
    expect(strip(page)).to_have_attribute("data-tone", "approval")
    assert site.cancel(task["id"]) == 200
    expect(strip(page)).to_have_text("1 background task running")


def test_the_line_is_plain_text_on_the_messages_left_edge(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    site.start_command(chat, held_command(token()), "Serve")
    open_chat(page, site, chat)
    line = strip(page)
    expect(line).to_be_visible()
    look = line.evaluate(
        """el => {
            const s = getComputedStyle(el);
            return [s.backgroundColor, s.borderTopWidth, s.textDecorationLine];
        }"""
    )
    assert look == ["rgba(0, 0, 0, 0)", "0px", "none"]
    text = line.locator(".lv-bg-strip-text").bounding_box()
    prompt = page.evaluate(
        """() => {
            const el = document.getElementById('prompt');
            const r = el.getBoundingClientRect();
            return { x: r.x + parseFloat(getComputedStyle(el).paddingLeft), y: r.y };
        }"""
    )
    composer = page.locator(".lv-composer-inner").bounding_box()
    assert text and composer
    assert abs(text["x"] - prompt["x"]) <= 1  # starts where the message does
    assert text["height"] < 30  # one line
    assert 0 <= composer["y"] - (text["y"] + text["height"]) <= 16  # just above it


def test_a_click_opens_the_tab_and_closes_it_again(page: Any, site: Site) -> None:
    chat = new_chat()
    site.start_command(chat, held_command(token()), "Serve")
    open_chat(page, site, chat)
    expect(strip(page)).to_have_attribute("aria-expanded", "false")
    strip(page).click()
    expect(page.locator(TAB)).to_have_class(ACTIVE)
    expect(page.locator(LIST)).to_be_visible()
    expect(strip(page)).to_have_attribute("aria-expanded", "true")
    strip(page).click()
    expect(page.locator(LIST)).to_be_hidden()
    expect(strip(page)).to_have_attribute("aria-expanded", "false")


def test_a_tasks_chat_keeps_the_way_back_and_its_own_line(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    task = site.spawn(chat, "Look around", Step(text="Looked."))
    open_chat(page, site, task["id"])
    expect(page.locator(PARENT)).to_have_text("← Back to main chat")
    expect(page.locator(SLOT)).to_be_hidden()  # the task has no work of its own
    page.click(PARENT)
    expect(page).to_have_url(re.compile(f"session={chat}"))
    expect(page.locator(PARENT)).to_be_hidden()
    expect(strip(page)).to_have_text("1 background task ended")


def test_the_line_and_the_mcp_note_both_show_the_line_nearest_the_composer(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    site.start_command(chat, held_command(token()), "Serve")
    open_chat(page, site, chat)
    expect(strip(page)).to_be_visible()
    # The project-MCP note, as project-mcp.js draws it.
    page.evaluate(
        """() => {
            const note = document.getElementById('mcp-pending');
            note.hidden = false;
            note.textContent = 'This project names 1 MCP server';
        }"""
    )
    note = page.locator("#mcp-pending").bounding_box()
    line = strip(page).bounding_box()
    assert note and line
    assert note["y"] + note["height"] <= line["y"]  # above it, not over it


# ---- Clear finished ---------------------------------------------------------------


def test_failed_comes_first_and_the_group_counts_it(page: Any, site: Site) -> None:
    chat = new_chat()
    site.start_command(chat, "exit 5", "Fails")
    site.start_command(chat, "printf 'x'", "Works")  # newer
    open_chat(page, site, chat)
    open_background(page)
    expect(page.locator(GROUP)).to_have_text(["Ended 2 · 1 failed"])
    unfold_ended(page)
    expect(page.locator(NAMES)).to_have_text(["Fails", "Works"])


def test_clear_finished_hides_what_ended_keeps_what_runs_and_undo_brings_it_back(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    site.start_command(chat, "exit 1", "Broke")
    site.start_command(chat, "printf 'x'", "Fine")
    site.start_command(chat, held_command(token()), "Serve")
    open_chat(page, site, chat)
    open_background(page)
    expect(page.locator(GROUP)).to_have_text(["Running 1", "Ended 2 · 1 failed"])
    expect(page.locator(CLEAR)).to_have_attribute("aria-label", "Clear finished")
    expect(page.locator(CLEAR)).to_have_attribute("title", "Clear finished")
    clear(page)
    expect(page.locator(GROUP)).to_have_text(["Running 1"])
    expect(page.locator(NAMES)).to_have_text(["Serve"])
    expect(strip(page)).to_have_text("1 background task running")
    expect(page.locator(TOAST)).to_contain_text("Cleared 2")
    # Hidden only: the records are all still there.
    assert len(site.processes(chat)) == 3
    page.click(UNDO)
    expect(page.locator(GROUP)).to_have_text(["Running 1", "Ended 2 · 1 failed"])
    assert site.get(f"api/sessions/{chat}")["background_cleared_at"] is None


def test_a_clear_is_kept_on_the_chat_across_a_reload(page: Any, site: Site) -> None:
    chat = new_chat()
    site.start_command(chat, "printf 'x'", "Done once")
    site.start_command(chat, held_command(token()), "Serve")
    open_chat(page, site, chat)
    open_background(page)
    clear(page)
    expect(page.locator(GROUP)).to_have_text(["Running 1"])
    assert site.get(f"api/sessions/{chat}")["background_cleared_at"] is not None
    load(page, f"{site.url}?session={chat}")
    expect(page.locator(TAB)).to_have_class(ACTIVE)
    expect(page.locator(NAMES)).to_have_text(["Serve"])
    expect(page.locator(GROUP)).to_have_text(["Running 1"])
    expect(strip(page)).to_have_text("1 background task running")


def test_with_everything_cleared_the_line_goes(page: Any, site: Site) -> None:
    chat = new_chat()
    site.start_command(chat, "printf 'x'", "Only")
    open_chat(page, site, chat)
    open_background(page)
    clear(page)
    expect(page.locator(SLOT)).to_be_hidden()
    expect(page.locator(f"{LIST} .lv-files-empty-title")).to_have_text(
        "Nothing in the background"
    )
    page.click(UNDO)
    expect(strip(page)).to_have_text("1 background task ended")


def test_what_ends_after_a_clear_shows_again(page: Any, site: Site) -> None:
    chat, gate = new_chat(), token()
    site.start_command(chat, "printf 'x'", "Before")
    site.start_command(chat, held_command(gate), "Later")
    open_chat(page, site, chat)
    open_background(page)
    clear(page)
    expect(page.locator(GROUP)).to_have_text(["Running 1"])
    site.release(gate)
    expect(page.locator(GROUP)).to_have_text(["Ended 1"])
    unfold_ended(page)
    expect(page.locator(NAMES)).to_have_text(["Later"])
    expect(strip(page)).to_have_text("1 background task ended")


def test_a_cleared_commands_log_still_opens_from_its_card(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    site.start_command(chat, "printf 'kept\\n'", "Kept log")
    open_chat(page, site, chat)
    open_background(page)
    clear(page)
    expect(row(page, "Kept log")).to_have_count(0)
    page.locator("#transcript .lv-activity > summary").first.click()  # its steps
    page.get_by_role("button", name="View output").click()
    expect(page.locator("#files-viewer-name")).to_have_text("Kept log")
    expect(page.locator("#files-viewer-body")).to_contain_text("kept")


def test_a_cleared_tasks_page_still_opens_from_its_card(page: Any, site: Site) -> None:
    chat = new_chat()
    task = site.spawn(chat, "Look it up", Step(text="Found."))
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    clear(page)
    expect(page.locator(ENDED)).to_have_count(0)
    page.locator("#transcript .lv-activity > summary").first.click()  # its steps
    page.get_by_role("button", name="View task").click()
    expect(page.locator("#files-viewer-name")).to_contain_text("Look it up")
    # Its chat stays where it was: nothing was deleted.
    assert [t["id"] for t in site.tasks(chat)] == [task["id"]]
