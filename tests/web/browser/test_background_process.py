"""A background command's page in the Files panel's viewer
(``background/process-view.js``) and the log drawn in it (``background/log-view.js``,
``background/log-text.js``): what it shows over the command's life, its actions,
and that a log page answered late is not drawn into another command's page.

The commands are started by the assistant itself (a stub model calls
``shell`` with ``background: true``); one that waits for the test holds until
``Site.release``. ``_background_site.py`` says how.
Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._background_site import (
    BODY,
    BUTTON,
    INFO,
    LIST,
    NAME,
    Site,
    Step,
    back_to_list,
    expect_clipboard,
    held_command,
    new_chat,
    open_background,
    open_chat,
    open_item,
    serving_site,
    token,
    unfold_ended,
    wait_for,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
    more_action,
    new_page,
)

pytestmark = pytest.mark.browser

LOG = f"{BODY} .lv-log"
NOTE = f"{BODY} .lv-proc-note"  # what the page says instead of a log
LOG_NOTE = f"{BODY} .lv-log > .lv-log-note"  # what the log left out
JUMP = f"{BODY} .lv-log-jump"
META = f"{INFO} .lv-proc-info-meta"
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


_LOG_TEXT = """() => {
    const log = document.querySelector('#files-viewer-body .lv-log');
    if (!log) return null;
    return [...log.querySelectorAll(':scope > .lv-log-block')]
        .map((b) => b.textContent).join('');
}"""


def expect_log(page: Any, text: str, timeout: float = 5000) -> None:
    """The log's lines (not its notes or its button) read ``text``."""
    try:
        page.wait_for_function(
            f"want => ({_LOG_TEXT})() === want", arg=text, timeout=timeout
        )
    except Exception:  # noqa: BLE001 — say what it read instead
        assert page.evaluate(_LOG_TEXT) == text
        raise


def stop_button(page: Any) -> Any:
    return page.locator(INFO).get_by_role("button", name="Stop")


def test_a_running_commands_page_follows_it_to_its_end(page: Any, site: Site) -> None:
    chat, gate = new_chat(), token()
    command = held_command(gate, "hello\\n", "bye\\n", 3)
    site.start_command(chat, command, "Say hi")
    open_chat(page, site, chat)
    open_background(page)
    open_item(page, "Say hi")
    expect(page.locator(NAME)).to_have_text("Say hi")
    expect(page.locator(NAME)).to_have_attribute("title", f"Say hi\n{command}")
    expect(page.locator(f"{INFO} .lv-proc-info-cmd code")).to_have_text(command)
    expect(page.locator(f"{INFO} .lv-proc-info-cwd")).to_have_text(str(site.ws))
    expect(page.locator(META)).to_contain_text(re.compile(r"Running \d+:\d\d"))
    expect(stop_button(page)).to_be_visible()
    expect_log(page, "hello\n")
    expect(page.locator(NOTE)).to_be_hidden()

    site.release(gate)
    expect_log(page, "hello\nbye\n")
    how = page.locator(META).locator("span").last
    expect(how).to_have_text(re.compile(r"^Failed · exit code 3 · \d+:\d\d$"))
    expect(how).to_have_class(DANGER)
    expect(stop_button(page)).to_have_count(0)


def test_output_that_comes_while_the_page_is_open_is_added(
    page: Any, site: Site
) -> None:
    chat, first, second = new_chat(), token(), token()
    command = (
        f"printf 'one\\n'; {wait_for(first)}; printf 'two\\n'; "
        f"{wait_for(second)}; printf 'three\\n'"
    )
    site.start_command(chat, command, "Count")
    open_chat(page, site, chat)
    open_background(page)
    open_item(page, "Count")
    expect_log(page, "one\n")
    site.release(first)
    # Still running: the page asks again on its own (at most every 5 s).
    expect_log(page, "one\ntwo\n", timeout=10_000)
    expect(page.locator(META)).to_contain_text("Running")
    site.release(second)
    expect_log(page, "one\ntwo\nthree\n")
    expect(page.locator(META)).to_contain_text("Done")


def test_a_log_behind_a_closed_panel_catches_up_when_shown_again(
    page: Any, site: Site
) -> None:
    chat, gate = new_chat(), token()
    site.start_command(chat, held_command(gate, "a\\n", "b\\n"), "Hidden")
    open_chat(page, site, chat)
    open_background(page)
    open_item(page, "Hidden")
    expect_log(page, "a\n")
    page.click(BUTTON)  # the panel closes, the log stays its tab's
    expect(page.locator(BUTTON)).to_have_attribute("aria-expanded", "false")
    site.release(gate)
    expect(page.locator(BUTTON)).to_have_text("1 background task ended")
    page.click(BUTTON)
    expect(page.locator(NAME)).to_have_text("Hidden")
    expect_log(page, "a\nb\n")
    expect(page.locator(META)).to_contain_text("Done")


def test_stop_on_a_commands_page_stops_it(page: Any, site: Site) -> None:
    chat = new_chat()
    proc = site.start_command(chat, held_command(token(), "up\\n"), "Serve")
    open_chat(page, site, chat)
    open_background(page)
    open_item(page, "Serve")
    expect_log(page, "up\n")
    kill = f"**/api/sessions/{chat}/processes/{proc['process_id']}/kill"
    with page.expect_request(kill) as asked:
        stop_button(page).click()
    assert asked.value.method == "POST"
    how = page.locator(META).locator("span").last
    expect(how).to_have_text(re.compile(r"^Stopped by you · \d+:\d\d$"))
    expect(how).not_to_have_class(DANGER)  # stopped is not failed
    expect(stop_button(page)).to_have_count(0)
    (listed,) = site.processes(chat)
    assert (listed["status"], listed["ended_by"]) == ("killed", "user")


def test_a_command_the_assistant_stopped_says_so(page: Any, site: Site) -> None:
    chat = new_chat()
    proc = site.start_command(chat, held_command(token(), "up\\n"), "Dev server")
    word = f"kill-{token()}"
    kill = Step(call=("kill_process", {"process_id": proc["process_id"]}))
    site.model.scripts[word] = [kill, Step(text="Stopped it.")]
    assert site.send(chat, f"Stop it ({word})")[0] == 200
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    expect(page.locator(f"{LIST} .lv-bg-line")).to_have_text(
        ["Stopped by the assistant"]
    )
    open_item(page, "Dev server")
    how = page.locator(META).locator("span").last
    expect(how).to_have_text(re.compile(r"^Stopped by the assistant · \d+:\d\d$"))
    expect_log(page, "up\n")


def test_copy_command_copy_log_and_download(page: Any, site: Site) -> None:
    chat = new_chat()
    command = "printf 'alpha\\nbeta\\n'"
    proc = site.start_command(chat, command, "Greek")
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Greek")
    expect_log(page, "alpha\nbeta\n")
    page.locator(INFO).get_by_role("button", name="Copy command").click()
    expect(page.locator(".lv-toast")).to_contain_text("Content copied")
    expect_clipboard(page, command)
    more_action(page, "Copy content")  # the viewer's own Copy: the log
    expect_clipboard(page, "alpha\nbeta\n")
    href = page.get_attribute("#files-download", "href") or ""
    assert href.endswith(f"/api/sessions/{chat}/processes/{proc['process_id']}/log")


def test_the_viewers_more_menu_copies_the_command(page: Any, site: Site) -> None:
    chat = new_chat()
    command = "printf 'gamma\\n'"
    site.start_command(chat, command, "Menu copy")
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Menu copy")
    expect_log(page, "gamma\n")
    page.click("#files-more")  # the guest's own entry, under what folded there
    page.get_by_role("menuitem", name="Copy command").click()
    expect(page.locator(".lv-toast")).to_contain_text("Content copied")
    expect_clipboard(page, command)


def test_a_command_without_output_says_so(page: Any, site: Site) -> None:
    chat = new_chat()
    site.start_command(chat, "true", "Nothing to say")
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Nothing to say")
    expect(page.locator(NOTE)).to_have_text("No output")
    expect(page.locator(NOTE)).to_be_visible()
    expect(page.locator(META)).to_contain_text("Done")


def test_a_log_drops_escapes_and_shows_a_redrawn_line_as_it_ended(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    command = (
        "printf '\\033[31mred\\033[0m\\n10%%\\r50%%\\r100%%\\n'; "
        "head -c 2100 /dev/zero | tr '\\0' a"
    )
    site.start_command(chat, command, "Progress")
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Progress")
    # The unfinished last line shows too, cut past 2,000 characters.
    expect_log(page, "red\n100%\n" + "a" * 2000 + " … (+100)")


def test_a_long_log_says_what_it_left_out_and_follows_its_end(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    # 1.2 M characters: past what is kept of a command (1 M), and far past the
    # lines a log shows (5,000).
    site.start_command(chat, "yes 0123456789 | head -c 1200000", "Lots")
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Lots")
    expect(page.locator(LOG_NOTE)).to_have_text(
        "… 200,000 earlier characters left out · "
        "Showing the newest 5,000 lines; download for all that is kept"
    )
    body = page.locator(BODY)
    at_end = "el => el.scrollHeight - el.scrollTop - el.clientHeight < 24"
    page.wait_for_function(f"() => ({at_end})(document.querySelector('{BODY}'))")
    expect(page.locator(JUMP)).to_be_hidden()
    # Pages still arriving pull the log back to its end, so scroll up until
    # one stays: on a slow runner the last page can land after the first try.
    page.wait_for_function(
        f"""() => {{
            const body = document.querySelector('{BODY}');
            body.scrollTop = 0;
            return !document.querySelector('{JUMP}').hidden;
        }}"""
    )
    expect(page.locator(JUMP)).to_be_visible()
    expect(page.locator(JUMP)).to_have_text("Jump to latest")
    page.click(JUMP)
    expect(page.locator(JUMP)).to_be_hidden()
    assert body.evaluate(at_end)


_SETTLED = """sel => new Promise((ok) => {
    // The scroller's height unchanged for ten frames in a row: what late
    // layout there was (blocks coming into view) is over.
    const el = document.querySelector(sel);
    let last = -1, same = 0, frames = 0;
    const tick = () => {
        same = el.scrollHeight === last ? same + 1 : 0;
        last = el.scrollHeight;
        if (same >= 10 || ++frames > 300) return ok(frames);
        requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
})"""

_LINES_SHOWN = """() => {
    const log = document.querySelector('#files-viewer-body .lv-log');
    const text = [...log.querySelectorAll(':scope > .lv-log-block')]
        .map((b) => b.textContent).join('');
    return text.replace(/\\n$/, '').split('\\n').length;
}"""


def test_a_big_log_of_long_lines_opens_at_its_end_and_shows_what_it_says(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    # 13,000 lines of 92 characters, wrapped in the panel: the blocks out of
    # view stand for one row a line, and come into view taller than that.
    words = " ".join(["abcdefghij"] * 7) + " abcdefghi"
    command = (
        f"awk 'BEGIN {{ for (i = 1; i <= 13000; i++) "
        f'printf "line %05d {words}\\n", i }}\''
    )
    site.start_command(chat, command, "Long lines")
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Long lines")
    expect(page.locator(LOG_NOTE)).to_contain_text("Showing the newest 5,000 lines")
    page.wait_for_function(f"() => ({_LOG_TEXT})()?.endsWith('line 13000 {words}\\n')")
    page.evaluate(_SETTLED, BODY)
    body = page.locator(BODY)
    left = "el => el.scrollHeight - el.scrollTop - el.clientHeight"
    assert body.evaluate(left) < 24
    expect(page.locator(JUMP)).to_be_hidden()
    # As many lines as the note says, not a block's worth more.
    assert page.evaluate(_LINES_SHOWN) == 5000
    # Away from the end, the way back shows.
    body.evaluate("el => { el.scrollTop = el.scrollHeight / 2; }")
    expect(page.locator(JUMP)).to_be_visible()
    page.click(JUMP)
    page.evaluate(_SETTLED, BODY)
    assert body.evaluate(left) < 24
    expect(page.locator(JUMP)).to_be_hidden()


def test_closing_the_reader_gives_the_keyboard_back_to_what_opened_it(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    site.start_command(chat, held_command(token(), "read me\\n"), "Reader")
    page.set_viewport_size({"width": 1400, "height": 900})
    open_chat(page, site, chat)
    open_background(page)
    open_item(page, "Reader")
    expect_log(page, "read me\n")
    # The panel is narrow: "Expand view" is folded into "⋯", and its item
    # goes with the menu.
    expect(page.locator("#files-fullscreen")).to_be_hidden()
    page.click("#files-more")
    page.get_by_role("menuitem", name="Expand view").click()
    expect(page.locator("#file-modal")).to_have_attribute("open", "")
    expect(page.locator("#file-modal-body .lv-log")).to_contain_text("read me")
    page.keyboard.press("Escape")
    expect(page.locator("#file-modal")).not_to_have_attribute("open", "")
    expect(page.locator("#files-more")).to_be_focused()
    expect_log(page, "read me\n")  # the log is back in the page


def test_the_page_comes_back_with_its_tab_and_not_after_a_reload(
    page: Any, site: Site
) -> None:
    chat, gate = new_chat(), token()
    site.start_command(chat, held_command(gate, "kept\\n"), "Parked")
    open_chat(page, site, chat)
    open_background(page)
    open_item(page, "Parked")
    expect_log(page, "kept\n")
    page.click("#files-tab-browse")
    expect(page.locator(LOG)).to_have_count(0)
    page.click("#files-tab-background")  # the tab's log, as it was left
    expect(page.locator(NAME)).to_have_text("Parked")
    expect_log(page, "kept\n")
    site.release(gate)
    expect(page.locator(META)).to_contain_text("Done")
    load(page, f"{site.url}?session={chat}")  # a reload brings back the list
    expect(page.locator(LIST)).to_be_visible()
    expect(page.locator(LOG)).to_have_count(0)


def test_a_late_log_page_is_not_drawn_into_the_next_commands_page(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    first = site.start_command(chat, "printf 'first log\\n'", "First")
    site.start_command(chat, "printf 'second log\\n'", "Second")
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    output = f"**/processes/{first['process_id']}/output*"
    release = held(page, output)
    with page.expect_request(output):
        open_item(page, "First")
    back_to_list(page)
    open_item(page, "Second")
    expect_log(page, "second log\n")
    release()
    expect(page.locator(NAME)).to_have_text("Second")
    expect_log(page, "second log\n")


def test_a_command_moved_at_its_timeout_says_so_on_its_card(
    page: Any, site: Site
) -> None:
    chat = new_chat()
    gate = token()
    site.start_command(chat, held_command(gate, "so far\\n"), "Slow", timeout=1)
    open_chat(page, site, chat)
    page.locator("#transcript .lv-activity > summary").click()  # its steps
    moved = page.locator("#transcript .lv-tool-moved")
    expect(moved).to_have_text("Moved to the background after 1 s · View output")
    # The card's body is the output alone: its line already says the rest.
    page.locator("#transcript .lv-tool > summary").click()
    expect(page.locator("#transcript .lv-tool-result")).to_have_text("so far")
    moved.get_by_role("button", name="View output").click()
    expect(page.locator("#files-tab-background")).to_have_class(
        re.compile(r"\blv-active\b")
    )
    expect(page.locator(NAME)).to_have_text("Slow")
    expect_log(page, "so far\n")
    site.release(gate)


def test_a_shell_cards_view_output_opens_its_page(page: Any, site: Site) -> None:
    chat = new_chat()
    site.start_command(chat, "printf 'from the card\\n'", "Carded")
    open_chat(page, site, chat)
    page.locator("#transcript .lv-activity > summary").click()  # its steps
    page.get_by_role("button", name="View output").click()
    expect(page.locator("#files-tab-background")).to_have_class(
        re.compile(r"\blv-active\b")
    )
    expect(page.locator(NAME)).to_have_text("Carded")
    expect_log(page, "from the card\n")
