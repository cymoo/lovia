"""Settings → Assistant in a real browser: the custom instructions (with
their own Save), the permission mode a new chat starts in and the commands
it runs without asking, and the capability switches — each saved as it is
changed, one save at a time — and what a read-only config or a launch that
fixed the permissions leaves of it.

Skipped without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
)
from ._settings_site import (
    Site,
    at,
    bodies,
    checked,
    config_file,
    go_to,
    hold_first,
    open_settings,
    pane,
    pick,
    refuse,
    reopen,
    saved,
    segment,
    serve,
    settings_page,
    writes_to,
)
from .test_models_pane import error_toasts, settled, toasted

pytestmark = pytest.mark.browser

PUT = "/api/config/assistant"
MODE = "Permission mode for new chats"
CAPABILITIES = [
    "Web search",
    "Long-term memory",
    "Background tasks",
    "Suggest follow-up questions",
]


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serve(tmp_path_factory.mktemp("settings-assistant"), config_file()) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        yield fresh


def instructions(page: Any) -> Any:
    return pane(page).get_by_label("Custom instructions")


def save_button(page: Any) -> Any:
    return pane(page).get_by_role("button", name="Save", exact=True)


def switch(page: Any, name: str) -> Any:
    return pane(page).get_by_role("switch", name=name, exact=True)


def commands(page: Any) -> Any:
    return pane(page).get_by_role("group", name="Commands that run without asking")


def mode_note(page: Any) -> Any:
    return pane(page).locator(".lv-assistant-card-note")


def assistant(page: Any, site: Site) -> dict[str, Any]:
    return saved(page, site)["assistant"]


def saving(page: Any) -> Any:
    """Wait for the next save to be answered."""
    return page.expect_response(
        lambda r: r.url.endswith(PUT) and r.request.method == "PUT"
    )


def open_assistant(page: Any) -> None:
    open_settings(page, "Assistant")
    expect(instructions(page)).to_be_visible()


# ---- what is drawn ----------------------------------------------------------------


def test_assistant_shows_where_every_new_chat_starts(page: Any, site: Site) -> None:
    load(page, site.url)
    open_assistant(page)
    expect(pane(page).locator(".lv-cfg-pane-title")).to_have_text("Assistant")
    expect(pane(page).locator(".lv-skills-intro")).to_have_text(
        "Where a new chat starts, for every chat."
    )
    expect(pane(page).get_by_role("note")).to_have_count(0)
    expect(instructions(page)).to_have_value("")
    expect(instructions(page)).to_have_attribute(
        "placeholder", "e.g. Lead with the answer; keep it short."
    )
    expect(save_button(page)).to_be_disabled()
    expect(segment(pane(page), MODE).locator(".lv-seg-btn")).to_have_text(
        ["View only", "Edit in workspace", "Full access"]
    )
    expect(checked(pane(page), MODE)).to_have_text("Edit in workspace")
    expect(mode_note(page)).to_have_text(
        "Edits files inside the workspace and reads outside it. Asks before "
        "running commands. Each chat can pick its own in the composer."
    )
    expect(commands(page)).to_be_visible()
    expect(commands(page).get_by_role("switch")).to_have_count(2)
    for name in ("Inspection", "Dev tools"):
        expect(switch(page, name)).to_have_attribute("aria-checked", "true")
    expect(pane(page).locator(".lv-cfg-switch-row .lv-cfg-label")).to_have_text(
        ["Inspection", "Dev tools", *CAPABILITIES]
    )
    for name in CAPABILITIES:
        expect(switch(page, name)).to_have_attribute("aria-checked", "true")
        expect(switch(page, name)).to_be_enabled()
    expect(pane(page).locator(".lv-cfg-footnote")).to_contain_text(
        "Switches and the mode save as you change them"
    )


# ---- the instructions -----------------------------------------------------------------


def test_instructions_have_a_save_of_their_own_live_once_they_differ(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_assistant(page)
    sent = writes_to(page, PUT)
    instructions(page).fill("Answer in French.")
    expect(save_button(page)).to_be_enabled()
    instructions(page).fill("")  # as saved: nothing to save
    expect(save_button(page)).to_be_disabled()
    instructions(page).fill("Answer in French.")
    with saving(page):
        save_button(page).click()
    assert bodies(sent) == [{"instructions": "Answer in French."}]
    toasted(page, "Saved — applies from the next run")
    expect(save_button(page)).to_be_disabled()
    assert assistant(page, site)["instructions"] == "Answer in French."
    reopen(page, "Assistant")
    expect(instructions(page)).to_have_value("Answer in French.")
    expect(save_button(page)).to_be_disabled()


# ---- the permission mode ------------------------------------------------------------


def test_a_mode_is_saved_as_picked_and_says_what_it_allows(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_assistant(page)
    sent = writes_to(page, PUT)
    with saving(page):
        pick(pane(page), MODE, "Full access")
    assert bodies(sent) == [{"mode": "trusted"}]
    expect(mode_note(page)).to_have_text(
        re.compile(r"^Runs commands and reads or writes")
    )
    # Commands run without asking anyway: their list is hidden, not greyed.
    expect(commands(page)).to_be_hidden()
    assert assistant(page, site)["mode"] == "trusted"
    reopen(page, "Assistant")
    expect(checked(pane(page), MODE)).to_have_text("Full access")
    expect(commands(page)).to_be_hidden()
    with saving(page):
        pick(pane(page), MODE, "View only")
    expect(mode_note(page)).to_have_text(
        "Reads files inside the workspace. No writes, no commands. Each chat can "
        "pick its own in the composer."
    )
    expect(commands(page)).to_be_hidden()
    with saving(page):
        pick(pane(page), MODE, "Edit in workspace")
    expect(commands(page)).to_be_visible()
    assert bodies(sent) == [
        {"mode": "trusted"},
        {"mode": "readonly"},
        {"mode": "coding"},
    ]
    assert error_toasts(page) == []


def test_commands_run_without_asking_save_as_switched(page: Any, site: Site) -> None:
    load(page, site.url)
    open_assistant(page)
    sent = writes_to(page, PUT)
    with saving(page):
        switch(page, "Dev tools").click()
    expect(switch(page, "Dev tools")).to_have_attribute("aria-checked", "false")
    assert bodies(sent) == [{"auto_allow": ["read-only"]}]
    with saving(page):
        switch(page, "Inspection").click()
    assert bodies(sent)[-1] == {"auto_allow": []}
    assert assistant(page, site)["auto_allow"] == []
    reopen(page, "Assistant")
    expect(switch(page, "Inspection")).to_have_attribute("aria-checked", "false")
    expect(switch(page, "Dev tools")).to_have_attribute("aria-checked", "false")
    # A whole row is the switch's.
    with saving(page):
        pane(page).locator(".lv-cfg-switch-row", has_text="Dev tools").locator(
            ".lv-cfg-hint"
        ).click()
    assert bodies(sent)[-1] == {"auto_allow": ["dev-tools"]}


# ---- the capabilities ---------------------------------------------------------------


def test_each_capability_saves_as_switched_and_its_row_toggles_it(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_assistant(page)
    sent = writes_to(page, PUT)
    with saving(page):
        switch(page, "Web search").click()
    with saving(page):
        pane(page).locator(".lv-cfg-switch-row", has_text="Background tasks").locator(
            ".lv-cfg-label"
        ).click()
    with saving(page):
        switch(page, "Suggest follow-up questions").click()
    assert bodies(sent) == [
        {"search": False},
        {"subagents": False},
        {"followups": False},
    ]
    a = assistant(page, site)
    assert (a["search"], a["subagents"], a["followups"], a["memory"]) == (
        False,
        False,
        False,
        True,
    )
    reopen(page, "Assistant")
    for name, on in zip(CAPABILITIES, ("false", "true", "false", "false")):
        expect(switch(page, name)).to_have_attribute("aria-checked", on)
    with saving(page):
        switch(page, "Web search").click()
    assert bodies(sent)[-1] == {"search": True}


def test_memory_switched_off_takes_its_tab_away_from_settings(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_assistant(page)
    expect(page.get_by_role("tab", name="Memory")).to_have_count(1)
    with saving(page):
        switch(page, "Long-term memory").click()
    reopen(page)
    expect(page.get_by_role("tab", name="General")).to_be_visible()
    expect(page.get_by_role("tab", name="Memory")).to_have_count(0)
    go_to(page, "Assistant")
    with saving(page):
        switch(page, "Long-term memory").click()
    reopen(page)
    expect(page.get_by_role("tab", name="Memory")).to_have_count(1)


# ---- refusals and late answers ---------------------------------------------------


def test_a_refused_change_says_why_and_shows_what_is_saved_keeping_the_typing(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_assistant(page)
    refuse(page, PUT, "the assistant is busy")
    instructions(page).fill("Typed, not saved.")
    switch(page, "Web search").click()
    toasted(page, "the assistant is busy", error=True)
    expect(switch(page, "Web search")).to_have_attribute("aria-checked", "true")
    expect(instructions(page)).to_have_value("Typed, not saved.")
    expect(save_button(page)).to_be_enabled()
    pick(pane(page), MODE, "Full access")
    toasted(page, "the assistant is busy", error=True)
    expect(checked(pane(page), MODE)).to_have_text("Edit in workspace")
    expect(commands(page)).to_be_visible()
    assert assistant(page, site)["search"] is True
    assert assistant(page, site)["mode"] == "coding"


def test_changes_are_saved_one_at_a_time_in_the_order_made(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_assistant(page)
    sent = writes_to(page, PUT)
    release = held(page, at(PUT))
    switch(page, "Web search").click()
    switch(page, "Suggest follow-up questions").click()
    expect(switch(page, "Suggest follow-up questions")).to_have_attribute(
        "aria-checked", "false"
    )
    settled(page)
    assert bodies(sent) == [{"search": False}]  # the second waits for the first
    with page.expect_response(
        lambda r: (
            r.url.endswith(PUT) and r.request.post_data_json == {"followups": False}
        )
    ):
        release()
    assert bodies(sent) == [{"search": False}, {"followups": False}]
    a = assistant(page, site)
    assert (a["search"], a["followups"]) == (False, False)
    expect(switch(page, "Web search")).to_have_attribute("aria-checked", "false")
    assert error_toasts(page) == []


def test_a_change_saved_behind_a_refused_one_is_shown_as_saved(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_assistant(page)
    release = hold_first(page, PUT, status=400, message="the assistant is busy")
    instructions(page).fill("Typed, not saved.")
    switch(page, "Web search").click()
    pick(pane(page), MODE, "Full access")
    release(2)
    toasted(page, "the assistant is busy", error=True)
    a = assistant(page, site)
    assert (a["search"], a["mode"]) == (True, "trusted")
    expect(checked(pane(page), MODE)).to_have_text("Full access")
    expect(commands(page)).to_be_hidden()
    expect(switch(page, "Web search")).to_have_attribute("aria-checked", "true")
    expect(instructions(page)).to_have_value("Typed, not saved.")
    assert error_toasts(page) == ["the assistant is busy"]


def test_a_change_answered_after_leaving_the_tab_is_kept(page: Any, site: Site) -> None:
    load(page, site.url)
    open_assistant(page)
    release = held(page, at(PUT))
    switch(page, "Background tasks").click()
    go_to(page, "About")
    release()
    assert assistant(page, site)["subagents"] is False
    go_to(page, "Assistant")
    expect(switch(page, "Background tasks")).to_have_attribute("aria-checked", "false")
    assert error_toasts(page) == []


# ---- what the server lets change ---------------------------------------------------


def test_a_read_only_config_says_so_and_offers_nothing_to_change(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    with (
        serve(tmp_path, config_file(), read_only=True) as ro,
        settings_page(browser, ro) as page,
    ):
        load(page, ro.url)
        open_assistant(page)
        expect(pane(page).get_by_role("note")).to_contain_text(
            "config.json isn't writable, so these settings are view-only."
        )
        expect(instructions(page)).to_be_disabled()
        expect(save_button(page)).to_be_disabled()
        for radio in segment(pane(page), MODE).locator("input").all():
            expect(radio).to_be_disabled()
        for name in ("Inspection", "Dev tools", *CAPABILITIES):
            expect(switch(page, name)).to_be_disabled()
        expect(pane(page).locator(".lv-cfg-footnote")).to_have_count(0)
        sent = writes_to(page, PUT)
        pane(page).locator(".lv-cfg-switch-row", has_text="Web search").locator(
            ".lv-cfg-label"
        ).click()
        expect(switch(page, "Web search")).to_have_attribute("aria-checked", "true")
        assert sent == []


def test_permissions_fixed_at_launch_are_said_instead_of_offered(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    with (
        serve(tmp_path, config_file(), args=("--readonly",)) as locked,
        settings_page(browser, locked) as page,
    ):
        load(page, locked.url)
        open_assistant(page)
        expect(pane(page).get_by_role("note")).to_have_text(
            "This server was started with --readonly: every run is View only, "
            "and this can’t be changed here."
        )
        expect(segment(pane(page), MODE)).to_have_count(0)
        expect(commands(page)).to_have_count(0)
        # The rest still changes.
        for name in CAPABILITIES:
            expect(switch(page, name)).to_be_enabled()
        with saving(page):
            switch(page, "Web search").click()
        assert saved(page, locked)["assistant"]["search"] is False
