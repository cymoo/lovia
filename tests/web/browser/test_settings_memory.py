"""Settings → Memory in a real browser: the assistant's notes about the user
("About me") and about one project, edited as text and saved as the server
keeps them; the meter that warns before a save drops a line; a project's
Clear; edits kept while Settings is open; and answers that arrive late.

The server lists two projects (``ws``, where new chats open, and ``ws2``).
Every test starts with no notes anywhere. Skipped without ``playwright``
(``_harness.py`` says what runs where).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, urlencode, urlsplit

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
    call,
    checked,
    close_settings,
    config_file,
    go_to,
    open_settings,
    pane,
    pick,
    refuse,
    reopen,
    segment,
    serve,
    settings_page,
    writes_to,
)
from .test_models_pane import error_toasts, toasted

pytestmark = pytest.mark.browser

MEMORY = "/api/memory"
STAMP = r"- \[\d{4}-\d{2}\] "  # the month the server dates a note with


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    root = tmp_path_factory.mktemp("settings-memory")
    with serve(root, config_file(), second_project=True) as s:
        yield s


def _where(site: Site, root: str | None) -> str:
    query = {"agent": "lovia"}
    if root is not None:
        query.update(layer="project", root=root)
    return f"{MEMORY}?{urlencode(query)}"


def notes(site: Site, root: str | None = None) -> str:
    """The notes the server keeps: the user's, or ``root``'s project's."""
    return call(site, "GET", _where(site, root))["content"]


def write_notes(site: Site, content: str, root: str | None = None) -> str:
    return call(site, "PUT", _where(site, root), {"content": content})["content"]


def forget(site: Site) -> None:
    if notes(site):
        write_notes(site, "")
    for root in site.roots:
        if notes(site, root):
            call(site, "DELETE", _where(site, root))


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    forget(site)
    with settings_page(browser, site) as fresh:
        yield fresh
    forget(site)


def editor(page: Any) -> Any:
    return pane(page).get_by_label("Memory notes")


def meter(page: Any) -> Any:
    return pane(page).locator(".lv-memory-meter")


def hint(page: Any) -> Any:
    return pane(page).locator(".lv-memory-hint")


def save_button(page: Any) -> Any:
    return pane(page).get_by_role("button", name="Save", exact=True)


def clear_button(page: Any) -> Any:
    return pane(page).get_by_role("button", name="Clear project memory")


def project(page: Any) -> Any:
    return pane(page).get_by_role("combobox", name="Project")


def scope(page: Any, name: str) -> None:
    pick(pane(page), "Scope", name)
    expect(checked(pane(page), "Scope")).to_have_text(name)


def save(page: Any) -> Any:
    """Click Save and wait for its write to be answered."""
    with page.expect_response(
        lambda r: urlsplit(r.url).path == MEMORY and r.request.method == "PUT"
    ) as answer:
        save_button(page).click()
    return answer.value


def query(request: Any) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(request.url).query).items()}


def user_get(url: str) -> bool:
    return urlsplit(url).path == MEMORY and "layer=project" not in url


# ---- what is drawn ----------------------------------------------------------------


def test_memory_opens_on_about_me_with_its_meter(page: Any, site: Site) -> None:
    load(page, site.url)
    open_settings(page, "Memory")
    expect(segment(pane(page), "Scope").locator(".lv-seg-btn")).to_have_text(
        ["About me", "A project"]
    )
    expect(checked(pane(page), "Scope")).to_have_text("About me")
    expect(project(page)).to_be_hidden()
    expect(hint(page)).to_have_text(
        "Durable facts about you, carried into chats in every project, one per "
        "`- fact` line. Edits apply on save; lines that aren’t bullets are dropped."
    )
    expect(editor(page)).to_be_enabled()
    expect(editor(page)).to_have_value("")
    expect(editor(page)).to_have_attribute("placeholder", "- The user prefers …")
    expect(meter(page)).to_have_text("0 / 4,000 chars")
    expect(meter(page)).not_to_have_class(re.compile(r"\blv-warn\b"))
    expect(save_button(page)).to_be_disabled()
    expect(clear_button(page)).to_be_hidden()  # About me has no Clear


def test_the_meter_counts_and_warns_before_a_save_drops_a_line(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page, "Memory")
    editor(page).fill("- likes tea")
    expect(meter(page)).to_have_text("11 / 4,000 chars")
    expect(meter(page)).not_to_have_class(re.compile(r"\blv-warn\b"))
    expect(save_button(page)).to_be_enabled()
    editor(page).fill("- likes tea\nno bullet\nnor this")
    expect(meter(page)).to_have_text(
        "30 / 4,000 chars · 2 non-bullet lines will be dropped"
    )
    expect(meter(page)).to_have_class(re.compile(r"\blv-warn\b"))
    editor(page).fill("- " + "x" * 3999)
    expect(meter(page)).to_have_text("4,001 / 4,000 chars")
    expect(meter(page)).to_have_class(re.compile(r"\blv-warn\b"))
    editor(page).fill("")
    expect(meter(page)).to_have_text("0 / 4,000 chars")
    expect(save_button(page)).to_be_disabled()  # as saved again


# ---- About me ---------------------------------------------------------------------


def test_about_me_saves_and_shows_the_notes_as_the_server_keeps_them(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page, "Memory")
    sent = writes_to(page, MEMORY)
    editor(page).fill("- likes tea\n- likes tea\nnot a bullet")
    answer = save(page)
    assert answer.ok
    assert [r.post_data_json for r in sent] == [
        {"content": "- likes tea\n- likes tea\nnot a bullet"}
    ]
    assert query(sent[0]) == {"agent": "lovia"}
    toasted(page, "Memory saved")
    # Deduplicated, the non-bullet dropped, dated: what the server stored.
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}likes tea$"))
    assert re.fullmatch(rf"{STAMP}likes tea", notes(site))
    expect(meter(page)).not_to_have_class(re.compile(r"\blv-warn\b"))
    expect(save_button(page)).to_be_disabled()
    reopen(page, "Memory")
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}likes tea$"))
    expect(save_button(page)).to_be_disabled()


def test_cmd_or_ctrl_enter_saves(page: Any, site: Site) -> None:
    load(page, site.url)
    open_settings(page, "Memory")
    sent = writes_to(page, MEMORY)
    editor(page).click()
    page.keyboard.press("ControlOrMeta+Enter")  # nothing to save: nothing sent
    expect(editor(page)).to_have_value("")
    editor(page).fill("- likes tea")
    with page.expect_response(lambda r: urlsplit(r.url).path == MEMORY):
        page.keyboard.press("ControlOrMeta+Enter")
    assert [r.post_data_json for r in sent] == [{"content": "- likes tea"}]
    toasted(page, "Memory saved")
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}likes tea$"))


def test_edits_are_kept_while_settings_is_open_and_dropped_on_closing(
    page: Any, site: Site
) -> None:
    write_notes(site, "- saved fact")
    load(page, site.url)
    open_settings(page, "Memory")
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}saved fact$"))
    editor(page).fill("- typed fact")
    go_to(page, "General")
    go_to(page, "Memory")
    expect(editor(page)).to_have_value("- typed fact")
    expect(save_button(page)).to_be_enabled()
    close_settings(page)
    open_settings(page, "Memory")
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}saved fact$"))
    expect(save_button(page)).to_be_disabled()
    assert re.fullmatch(rf"{STAMP}saved fact", notes(site))


def test_a_refused_save_says_why_and_keeps_what_was_typed(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page, "Memory")
    refuse(page, MEMORY, "the notes are too long")
    editor(page).fill("- likes tea")
    save_button(page).click()
    toasted(page, "the notes are too long", error=True)
    expect(editor(page)).to_have_value("- likes tea")
    expect(editor(page)).to_be_enabled()
    expect(save_button(page)).to_be_enabled()
    assert notes(site) == ""


def test_notes_that_could_not_load_say_so_and_cannot_be_edited(
    page: Any, site: Site
) -> None:
    refuse(page, MEMORY, "memory is unavailable", status=500, method="GET")
    load(page, site.url)
    open_settings(page, "Memory")
    expect(meter(page)).to_have_text("memory is unavailable")
    expect(meter(page)).to_have_class(re.compile(r"\blv-warn\b"))
    expect(editor(page)).to_be_disabled()
    expect(save_button(page)).to_be_disabled()


# ---- a project ----------------------------------------------------------------------


def test_a_projects_notes_are_its_own(page: Any, site: Site) -> None:
    ws, ws2 = site.roots
    write_notes(site, "- about me")
    write_notes(site, "- uses pytest", ws2)
    load(page, site.url)
    open_settings(page, "Memory")
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}about me$"))
    gets: list[Any] = []
    page.on(
        "request",
        lambda r: (
            gets.append(r)
            if urlsplit(r.url).path == MEMORY and r.method == "GET"
            else None
        ),
    )
    scope(page, "A project")
    # The open chat's folder first; the other on the list.
    expect(project(page)).to_be_visible()
    expect(project(page).locator("option")).to_have_text(["ws", "ws2"])
    expect(project(page)).to_have_value(ws)
    expect(hint(page)).to_have_text(re.compile("^Carried only into chats in “ws”: "))
    expect(editor(page)).to_have_value("")
    expect(editor(page)).to_have_attribute("placeholder", "- This project uses …")
    expect(clear_button(page)).to_be_visible()
    assert query(gets[-1]) == {"agent": "lovia", "layer": "project", "root": ws}
    project(page).select_option(ws2)
    expect(hint(page)).to_have_text(re.compile("^Carried only into chats in “ws2”: "))
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}uses pytest$"))
    # Typed and saved in ws2: there alone.
    sent = writes_to(page, MEMORY)
    editor(page).fill("- uses pytest\n- uses ruff")
    save(page)
    assert query(sent[0]) == {"agent": "lovia", "layer": "project", "root": ws2}
    assert re.fullmatch(rf"{STAMP}uses pytest\n{STAMP}uses ruff", notes(site, ws2))
    assert notes(site, ws) == ""
    # Each scope was loaded once: going back asks nothing.
    asked = len(gets)
    scope(page, "About me")
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}about me$"))
    expect(clear_button(page)).to_be_hidden()
    assert len(gets) == asked


def test_one_save_saves_every_scope_edited(page: Any, site: Site) -> None:
    ws, ws2 = site.roots
    load(page, site.url)
    open_settings(page, "Memory")
    editor(page).fill("- about me")
    scope(page, "A project")
    expect(editor(page)).to_have_value("")
    editor(page).fill("- about ws")
    project(page).select_option(ws2)
    expect(editor(page)).to_have_value("")
    expect(save_button(page)).to_be_enabled()  # unsaved edits elsewhere
    sent = writes_to(page, MEMORY)
    save_button(page).click()
    toasted(page, "Memory saved")
    assert sorted(r.post_data_json["content"] for r in sent) == [
        "- about me",
        "- about ws",
    ]
    assert re.fullmatch(rf"{STAMP}about me", notes(site))
    assert re.fullmatch(rf"{STAMP}about ws", notes(site, ws))
    assert notes(site, ws2) == ""
    expect(save_button(page)).to_be_disabled()


def test_clear_asks_first_then_forgets_the_project(page: Any, site: Site) -> None:
    ws, _ = site.roots
    write_notes(site, "- uses pytest", ws)
    load(page, site.url)
    open_settings(page, "Memory")
    scope(page, "A project")
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}uses pytest$"))
    sent = writes_to(page, MEMORY)
    clear_button(page).click()
    confirm = page.locator("dialog.lv-custom-dialog", has_text="Clear the memory of")
    expect(confirm).to_contain_text(
        "Clear the memory of “ws”? This project’s notes and its past-chat recall "
        "are deleted for good. The chats themselves stay."
    )
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_have_count(0)
    expect(page.locator("dialog.lv-dialog-xl")).to_have_count(1)  # Settings stays
    assert sent == []
    assert notes(site, ws) != ""
    clear_button(page).click()
    with page.expect_response(lambda r: r.request.method == "DELETE"):
        confirm.get_by_role("button", name="OK").click()
    assert [r.method for r in sent] == ["DELETE"]
    assert query(sent[0]) == {"agent": "lovia", "layer": "project", "root": ws}
    toasted(page, "Cleared the memory of “ws”")
    expect(editor(page)).to_have_value("")
    expect(save_button(page)).to_be_disabled()
    assert notes(site, ws) == ""


def test_a_refused_clear_says_why_and_keeps_the_notes(page: Any, site: Site) -> None:
    ws, _ = site.roots
    write_notes(site, "- uses pytest", ws)
    load(page, site.url)
    open_settings(page, "Memory")
    scope(page, "A project")
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}uses pytest$"))
    refuse(page, MEMORY, "the archive is locked", method="DELETE")
    clear_button(page).click()
    page.locator("dialog.lv-custom-dialog").get_by_role("button", name="OK").click()
    toasted(page, "the archive is locked", error=True)
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}uses pytest$"))
    expect(clear_button(page)).to_be_enabled()


def test_memory_opens_on_the_project_it_is_asked_for(page: Any, site: Site) -> None:
    _, ws2 = site.roots
    load(page, site.url)
    page.evaluate(
        """async (root) => {
            const main = document.querySelector('script[src$="js/main.js"]').src;
            const mod = await import(new URL('settings/settings.js', main).href);
            mod.openSettings('memory', { root });
        }""",
        ws2,
    )
    expect(checked(pane(page), "Scope")).to_have_text("A project")
    expect(project(page)).to_have_value(ws2)
    expect(hint(page)).to_have_text(re.compile("^Carried only into chats in “ws2”: "))


def test_the_project_starts_as_the_new_chats_folder(page: Any, site: Site) -> None:
    _, ws2 = site.roots
    page.add_init_script(f"sessionStorage.setItem('lovia-workspace', {ws2!r})")
    load(page, site.url)
    open_settings(page, "Memory")
    expect(checked(pane(page), "Scope")).to_have_text("About me")
    scope(page, "A project")
    expect(project(page)).to_have_value(ws2)


def test_with_one_project_its_name_is_in_the_hint_and_no_list(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    with serve(tmp_path, config_file()) as one, settings_page(browser, one) as page:
        load(page, one.url)
        open_settings(page, "Memory")
        scope(page, "A project")
        expect(hint(page)).to_have_text(
            re.compile("^Carried only into chats in “ws”: ")
        )
        expect(project(page)).to_be_hidden()
        expect(clear_button(page)).to_be_visible()


# ---- answers that arrive late ----------------------------------------------------------


def test_notes_answered_after_a_scope_switch_stay_out_of_view(
    page: Any, site: Site
) -> None:
    ws, _ = site.roots
    write_notes(site, "- about me")
    write_notes(site, "- about ws", ws)
    release = held(page, user_get)
    load(page, site.url)
    open_settings(page, "Memory")
    expect(meter(page)).to_have_text("Loading…")
    expect(editor(page)).to_be_disabled()
    expect(save_button(page)).to_be_disabled()
    scope(page, "A project")
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}about ws$"))
    release()
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}about ws$"))
    expect(hint(page)).to_have_text(re.compile("^Carried only into chats in “ws”: "))
    scope(page, "About me")
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}about me$"))


def test_while_a_save_is_on_its_way_the_pane_holds_still(page: Any, site: Site) -> None:
    load(page, site.url)
    open_settings(page, "Memory")
    scope(page, "A project")
    expect(editor(page)).to_be_enabled()
    editor(page).fill("- uses pytest")
    release = held(page, at(MEMORY))
    save_button(page).click()
    expect(editor(page)).to_be_disabled()
    expect(save_button(page)).to_be_disabled()
    expect(clear_button(page)).to_be_disabled()
    for radio in segment(pane(page), "Scope").locator("input").all():
        expect(radio).to_be_disabled()
    expect(project(page)).to_be_disabled()
    release()
    toasted(page, "Memory saved")
    expect(editor(page)).to_be_enabled()
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}uses pytest$"))
    expect(project(page)).to_be_enabled()
    expect(clear_button(page)).to_be_enabled()
    for radio in segment(pane(page), "Scope").locator("input").all():
        expect(radio).to_be_enabled()


def test_a_save_answered_after_leaving_the_tab_is_shown_on_coming_back(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page, "Memory")
    editor(page).fill("- likes tea")
    release = held(page, at(MEMORY))
    save_button(page).click()
    go_to(page, "Appearance")
    release()
    toasted(page, "Memory saved")
    go_to(page, "Memory")
    expect(editor(page)).to_have_value(re.compile(rf"^{STAMP}likes tea$"))
    expect(save_button(page)).to_be_disabled()
    assert error_toasts(page) == []
