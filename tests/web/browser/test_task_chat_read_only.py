"""A subagent task's chat is view-only (``chat/read-only.js``): a line where
the message box was, with the way back; its approval card and Stop still
work, and nothing offers to edit, regenerate or send.

The model is a stub in this process (``_approvals_site.py``): the chat's turn
starts a task, whose own turns ask to run a command. Skipped without
``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._approvals_site import (
    Model,
    Turn,
    card,
    coding,
    fresh_model,  # noqa: F401  (a fixture)
    model,  # noqa: F401  (a fixture)
    serving_site,
    shell,
)
from ._chat_widgets_site import Site, open_app, send, wait_for_session
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
NOTE = "#read-only-note"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    conf = coding(model.url, subagents=True)
    with serving_site(tmp_path_factory.mktemp("readonly"), conf) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def in_task(page: Any, site: Site, model: Model, name: str) -> str:  # noqa: F811
    """Open the chat of a task that waits to ``touch`` a file of its name;
    the id of the chat that started it."""
    opener = model.fresh()
    model.script(
        Turn(calls=[("spawn_subagent", {"prompt": f"{name}: make the file"})]),
        Turn(text="Started."),
    )
    model.script(shell(f"touch {name}"), Turn(text=f"{name} done."), lane=name)
    open_app(page, site.url)
    send(page, opener)
    chat_id = wait_for_session(page)
    page.locator("#task-approvals").get_by_role("button", name="Open task").click()
    expect(page).not_to_have_url(re.compile(chat_id))
    expect(card(page)).to_be_visible()
    return chat_id


def test_a_task_chat_is_view_only_and_its_card_is_still_answered(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    chat_id = in_task(page, site, model, "ALPHA")
    note = page.locator(NOTE)
    expect(note).to_be_visible()
    expect(note).to_contain_text("View only — send instructions from the main chat.")
    for gone in ("#prompt", "#send", "#attach"):
        expect(page.locator(gone)).to_be_hidden()
    # The run waits on its card: Stop is there, at the line's end.
    stop = page.locator("#stop")
    expect(stop).to_be_visible()
    line, button = note.bounding_box(), stop.bounding_box()
    assert button["x"] >= line["x"] + line["width"] - 1
    assert (
        abs((button["y"] + button["height"] / 2) - (line["y"] + line["height"] / 2))
        < 12
    )

    # Nothing gets a message in: not a card's or an extension's send either.
    page.evaluate("window.lovia.send('do something else')")
    expect(page.locator(".lv-toast", has_text="View only")).to_have_count(1)
    expect(page.locator("#transcript", has_text="do something else")).to_have_count(0)

    card(page).get_by_role("button", name="Approve").click()
    expect(page.locator("#transcript .lv-body").last).to_have_text("ALPHA done.")
    expect(stop).to_be_hidden()
    expect(note).to_be_visible()
    expect(page.locator(".lv-btn-edit, .lv-btn-regen")).to_have_count(0)
    expect(page.locator(".lv-followups button")).to_have_count(0)

    # A reload finds it the same.
    page.reload(wait_until="domcontentloaded")
    expect(page.locator(NOTE)).to_be_visible()
    expect(page.locator("#prompt")).to_be_hidden()
    expect(page.locator(".lv-btn-edit, .lv-btn-regen")).to_have_count(0)

    # The line's way back, and the chat it leads to takes messages.
    page.locator(NOTE).get_by_role("button", name="Back to main chat").click()
    expect(page).to_have_url(re.compile(chat_id))
    expect(page.locator(NOTE)).to_be_hidden()
    expect(page.locator("#prompt")).to_be_visible()


def test_stop_ends_a_tasks_run_from_its_chat_and_a_new_chat_takes_messages(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    in_task(page, site, model, "BETA")
    page.locator("#stop").click()
    expect(page.locator("#stop")).to_be_hidden()
    expect(card(page)).to_have_count(0)
    expect(page.locator(NOTE)).to_be_visible()
    # Left for a new chat: that one is nobody's task.
    page.evaluate("window.lovia.newChat()")
    expect(page.locator(NOTE)).to_be_hidden()
    expect(page.locator("#prompt")).to_be_visible()
    expect(page.locator("#parent-btn")).to_be_hidden()
