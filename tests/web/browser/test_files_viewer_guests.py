"""Guests in the Files viewer — a command's log, a task's page — beside the
files it shows, pinned before the viewer's rewrite (#638): each tab keeps its
own, a file opened from a guest goes to a file tab and leaves the guest on
Background, and another chat takes the guest away. What a guest's page shows
is ``test_background_*.py``'s.

A real ``lovia web`` with Chromium and a scripted stub model;
``_background_site.py`` says how. Skipped without ``playwright``.
"""

from __future__ import annotations

import base64
from typing import Any, Iterator

import pytest

from ._background_site import (
    BODY,
    LIST,
    NAME,
    Site,
    Step,
    new_chat,
    open_background,
    open_chat,
    open_item,
    serving_site,
    token,
    unfold_ended,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser

LOG = f"{BODY} .lv-log"
PNG_DOT = base64.b64decode(  # 1x1, opaque
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
FILES_TAB, BACKGROUND_TAB = "#files-tab-browse", "#files-tab-background"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        yield fresh
    site.model.let_go()


def file_row(page: Any, path: str) -> Any:
    return page.locator(f'#files-list .lv-file-row[data-path="{path}"]')


def run(site: Site, chat: str, *steps: Step) -> None:
    """A message to ``chat`` whose reply runs ``steps``."""
    word = f"run-{token()}"
    site.model.scripts[word] = [*steps, Step(text="Done.")]
    status, said = site.send(chat, f"Please ({word})")
    assert status == 200, said


def test_a_file_and_a_log_each_keep_their_tab(page: Any, site: Site) -> None:
    chat, name = new_chat(), f"note-{token()}.txt"
    (site.ws / name).write_text("noted\n")
    site.start_command(chat, "printf 'logged\\n'", "Logged")
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Logged")
    expect(page.locator(LOG)).to_contain_text("logged")
    page.click(FILES_TAB)
    expect(page.locator(LOG)).to_have_count(0)
    file_row(page, name).click()
    expect(page.locator(NAME)).to_have_text(name)
    expect(page.locator(BODY)).to_have_text("noted\n")
    page.click(BACKGROUND_TAB)  # its log, as it was left
    expect(page.locator(NAME)).to_have_text("Logged")
    expect(page.locator(LOG)).to_contain_text("logged")
    page.click(FILES_TAB)  # and the file
    expect(page.locator(NAME)).to_have_text(name)
    expect(page.locator(BODY)).to_have_text("noted\n")


def test_a_link_in_a_tasks_report_opens_on_a_file_tab_and_the_task_waits(
    page: Any, site: Site
) -> None:
    chat, name = new_chat(), f"pic-{token()}.png"
    (site.ws / name).write_bytes(PNG_DOT)
    task = site.spawn(chat, "Draw it", Step(text=f"Drew [the picture]({name})."))
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Draw it")
    page.locator(BODY).get_by_role("link", name="the picture").click()
    expect(page.locator(NAME)).to_have_text(name)
    expect(page.locator(BACKGROUND_TAB)).to_have_attribute("aria-selected", "false")
    expect(page.locator(f"{BODY} img.lv-files-img")).to_have_attribute("alt", name)
    page.click(BACKGROUND_TAB)
    expect(page.locator(NAME)).to_have_text(task["title"])


def test_a_link_to_a_note_in_a_tasks_report_opens_it_in_the_viewer(
    page: Any, site: Site
) -> None:
    chat, name = new_chat(), f"note-{token()}.md"
    (site.ws / name).write_text("# Noted\n")
    site.spawn(chat, "Note it", Step(text=f"Wrote [the note]({name})."))
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Note it")
    page.locator(BODY).get_by_role("link", name="the note").click()
    expect(page.locator(NAME)).to_have_text(name)
    expect(page.locator(f"{BODY} .lv-turn .lv-body h1")).to_have_text("Noted")


def test_a_cards_file_opened_over_a_log_leaves_the_log_on_its_tab(
    page: Any, site: Site
) -> None:
    chat, name = new_chat(), f"card-{token()}.txt"
    run(
        site,
        chat,
        Step(call=("write_file", {"path": name, "content": "carded\n"})),
        Step(
            call=(
                "shell",
                {
                    "command": "printf 'beside\\n'",
                    "background": True,
                    "description": "Beside",
                },
            )
        ),
    )
    open_chat(page, site, chat)
    open_background(page)
    unfold_ended(page)
    open_item(page, "Beside")
    expect(page.locator(LOG)).to_contain_text("beside")
    page.locator("#transcript .lv-changed .lv-changed-path").filter(
        has_text=name
    ).click()
    expect(page.locator(NAME)).to_have_text(name)
    expect(page.locator(BODY)).to_have_text("carded\n")
    expect(page.locator(BACKGROUND_TAB)).to_have_attribute("aria-selected", "false")
    page.click(BACKGROUND_TAB)
    expect(page.locator(NAME)).to_have_text("Beside")
    expect(page.locator(LOG)).to_contain_text("beside")


def test_another_chat_takes_the_log_away_for_good(page: Any, site: Site) -> None:
    first, second = new_chat(), new_chat()
    site.start_command(first, "printf 'first\\n'", "First's")
    site.start_command(second, "printf 'second\\n'", "Second's")
    open_chat(page, site, first)
    open_background(page)
    unfold_ended(page)
    open_item(page, "First's")
    expect(page.locator(LOG)).to_contain_text("first")
    page.evaluate("id => window.lovia.openSession(id)", second)
    expect(page.locator(LOG)).to_have_count(0)
    expect(page.locator(LIST)).to_be_visible()
    page.evaluate("id => window.lovia.openSession(id)", first)
    expect(page.locator(LIST)).to_be_visible()
    expect(page.locator("#files-viewer")).to_be_hidden()
