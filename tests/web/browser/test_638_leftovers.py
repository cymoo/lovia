"""Four bugs left over from moving pages to Preact (#638), each pinned by a
test that failed before its fix: Settings → Models' Duplicate busy while its
copy is made, a schedule's switch sending one request at a time, a menu
opened right after a scroll it caused staying open, and Settings → Skills
saving a change made while another is on its way.

Two servers: Settings' (``_settings_site.py``) and the sidebar's, which the
Scheduled runs page shares (``test_sidebar.py``). No model is ever called.
Skipped without ``playwright``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
    new_page,
)
from ._schedules_site import PAGE as SCHEDULES
from ._schedules_site import Schedules, Sent
from ._schedules_site import open_page as open_schedules
from ._schedules_site import row as schedule_row
from ._settings_site import (
    Site as SettingsSite,
    at,
    bodies,
    config_file,
    hold_first,
    open_settings,
    pane,
    refuse,
    saved,
    serve,
    settings_page,
    writes_to,
)
from .test_models_pane import ROW, error_toasts, labelled, names, toasted
from .test_sidebar import (
    EVENTS_OPEN,
    Site,
    chat,
    events_open,
    open_app,
    row,
    serving_site,
    settle,
    view_menu,
)

pytestmark = pytest.mark.browser
MENU = ".lv-popup-menu"
SKILLS = "/api/config/skills"


@pytest.fixture(scope="module")
def skill_dirs(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    root = tmp_path_factory.mktemp("leftover-skills")
    dirs = [root / name for name in ("first", "second", "spare")]
    for d in dirs:
        d.mkdir()
    return dirs


@pytest.fixture(scope="module")
def settings(
    tmp_path_factory: pytest.TempPathFactory, skill_dirs: list[Path]
) -> Iterator[SettingsSite]:
    config = config_file(skills={"dirs": [str(d) for d in skill_dirs[:2]]})
    with serve(tmp_path_factory.mktemp("leftover-settings"), config) as s:
        yield s


@pytest.fixture
def settings_tab(browser: Any, settings: SettingsSite) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, settings) as fresh:
        yield fresh


@pytest.fixture(scope="module")
def sidebar(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    # The model is never called: nothing here sends a message or fires a run.
    root = tmp_path_factory.mktemp("leftover-sidebar")
    with serving_site(root, "http://127.0.0.1:9/v1") as s:
        yield s


@pytest.fixture
def app(browser: Any, sidebar: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        yield fresh


# ---- Settings → Models: Duplicate --------------------------------------------------


def test_duplicate_is_disabled_until_its_copy_is_made(
    settings_tab: Any, settings: SettingsSite
) -> None:
    page = settings_tab
    load(page, settings.url)
    open_settings(page, "Models")
    expect(page.locator(ROW)).to_have_count(2)
    sent = writes_to(page, "/api/config/models/alpha/duplicate")
    release = held(page, "**/api/config/models/alpha/duplicate")
    duplicate = page.locator(ROW).nth(0).get_by_role("button", name="Duplicate")
    duplicate.click()
    expect(duplicate).to_be_disabled()  # busy: it can't be pressed again
    release()
    expect(labelled(page, "Display name")).to_have_value("Alpha copy")
    assert len(sent) == 1
    pane(page).get_by_role("button", name="Back", exact=True).click()
    expect(pane(page).locator(".lv-model-row-name")).to_have_text(
        names("Alpha", "Beta", "Alpha copy")
    )
    # Refused, it is pressable again, with the keyboard's focus given back.
    beta = page.locator(ROW).nth(1).get_by_role("button", name="Duplicate")
    refuse(page, "/api/config/models/beta/duplicate", "no room for a copy")
    beta.focus()
    page.keyboard.press("Enter")
    toasted(page, "no room for a copy", error=True)
    expect(beta).to_be_enabled()
    expect(beta).to_be_focused()
    assert error_toasts(page) == ["no room for a copy"]


# ---- Scheduled runs: the switch ----------------------------------------------------


@pytest.mark.parametrize("where", ["row", "page"])
def test_a_switch_pressed_twice_while_its_request_is_out_sends_one(
    app: Any, sidebar: Site, where: str
) -> None:
    page = app
    sched = Schedules(sidebar)
    sched.clear()
    sid = sched.add("Task", name="Task")
    open_schedules(page, sidebar, sid if where == "page" else "")
    scope = schedule_row(page, "Task") if where == "row" else page.locator(SCHEDULES)
    switch = scope.get_by_role("switch")
    expect(switch).to_have_attribute("aria-checked", "true")
    sent = Sent(page)
    release = held(page, f"**/api/schedules/{sid}")
    switch.click()
    switch.click()
    expect(switch).to_be_focused()  # ignored, not disabled: focus stays
    release()
    expect(switch).to_have_attribute("aria-checked", "false")
    assert sent.of("PATCH", sid) == [{"active": False}]
    assert sched.get(sid)["active"] is False
    # Answered, it is the switch's again.
    switch.click()
    expect(switch).to_have_attribute("aria-checked", "true")
    assert sent.of("PATCH", sid) == [{"active": False}, {"active": True}]


# ---- menus: a scroll made before one opened ----------------------------------------


def test_tab_onto_a_half_hidden_menu_button_then_enter_opens_the_menu(
    app: Any, sidebar: Site
) -> None:
    page = app
    sidebar.chats(*(chat(f"Chat {i}") for i in range(40)))
    page.set_viewport_size({"width": 1200, "height": 500})
    open_app(page, sidebar)
    events_open(page)
    view_menu(page, "One list")  # every chat in one list, which scrolls
    expect(page.locator(MENU)).to_have_count(0)
    settle(page)
    # The row cut by the list's bottom edge.
    title = page.evaluate(
        """() => {
          const list = document.querySelector('#sessions-list');
          const edge = list.getBoundingClientRect().bottom;
          const cut = [...list.querySelectorAll('.lv-session-item')].find((r) => {
            const b = r.getBoundingClientRect();
            return b.top < edge && b.bottom > edge;
          });
          return cut?.querySelector('.lv-session-title').textContent ?? null;
        }"""
    )
    assert title, "the test needs a row half out of view"
    cut = row(page, title)
    cut.locator(".lv-session-main").evaluate("(b) => b.focus({ preventScroll: true })")
    top = page.evaluate("() => document.querySelector('#sessions-list').scrollTop")
    # Tab onto its ⋯ scrolls it into view; Enter follows within the frame.
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    settle(page)
    scrolled = page.evaluate("() => document.querySelector('#sessions-list').scrollTop")
    assert scrolled > top, "the test needs Tab to scroll the list"
    expect(page.locator(MENU)).to_be_visible()
    expect(page.locator(MENU).get_by_role("menuitem", name="Pin")).to_be_focused()
    expect(cut.locator(".lv-session-more")).to_have_attribute("aria-expanded", "true")
    # A scroll from then on still closes it.
    page.locator("#sessions-list").evaluate("(l) => l.scrollBy(0, 40)")
    expect(page.locator(MENU)).to_have_count(0)


# ---- Settings → Skills: a change while a save is out --------------------------------


def test_a_skills_change_made_while_a_save_is_out_is_saved_after_it(
    settings_tab: Any, settings: SettingsSite, skill_dirs: list[Path]
) -> None:
    page = settings_tab
    first, second, spare = (str(d) for d in skill_dirs)
    load(page, settings.url)
    open_settings(page, "Skills")
    rows = pane(page).locator(".lv-skills-root")
    expect(rows.locator(".lv-skills-path")).to_have_text([first, second])
    sent = writes_to(page, SKILLS)
    release = hold_first(page, SKILLS)
    pane(page).locator(".lv-skills-add input").fill(spare)
    pane(page).get_by_role("button", name="＋ Add directory").click()
    rows.filter(has_text=second).get_by_role("button", name="Remove").click()
    release(2)
    # The removal is made on the list the add left, after it.
    assert bodies(sent) == [{"dirs": [first, second, spare]}, {"dirs": [first, spare]}]
    expect(rows.locator(".lv-skills-path")).to_have_text([first, spare])
    assert saved(page, settings)["skills"]["dirs"] == [first, spare]
    assert error_toasts(page) == []


def test_a_queued_skills_change_builds_on_a_write_whose_config_read_failed(
    settings_tab: Any, settings: SettingsSite, skill_dirs: list[Path]
) -> None:
    page = settings_tab
    first, second, spare = (str(d) for d in skill_dirs)
    load(page, settings.url)
    open_settings(page, "Skills")
    rows = pane(page).locator(".lv-skills-root")
    expect(rows.locator(".lv-skills-path")).to_have_text([first, second])
    sent = writes_to(page, SKILLS)
    release = hold_first(page, SKILLS)
    pane(page).locator(".lv-skills-add input").fill(spare)
    pane(page).get_by_role("button", name="＋ Add directory").click()
    rows.filter(has_text=second).get_by_role("button", name="Remove").click()
    # Every config read fails until the removal is sent: the one after the
    # add's write (and any an event asks for) leaves the config as it was.
    failed: list[Any] = []

    def fail_until_sent(route: Any) -> None:
        if len(sent) >= 2 or route.request.method != "GET":
            route.fallback()
            return
        failed.append(route)
        error = {"code": "internal", "message": "config unreadable"}
        route.fulfill(status=500, json={"detail": error})

    page.route(at("/api/config"), fail_until_sent)
    release(2)
    assert failed, "the test needs the config read to fail"
    # The removal is made on the list the add's write left, not on the stale config.
    assert bodies(sent) == [{"dirs": [first, second, spare]}, {"dirs": [first, spare]}]
    expect(rows.locator(".lv-skills-path")).to_have_text([first, spare])
    assert saved(page, settings)["skills"]["dirs"] == [first, spare]


def test_a_skills_change_in_a_pane_built_again_waits_for_the_older_save(
    settings_tab: Any, settings: SettingsSite, skill_dirs: list[Path]
) -> None:
    page = settings_tab
    first, second, spare = (str(d) for d in skill_dirs)
    load(page, settings.url)
    open_settings(page, "Skills")
    rows = pane(page).locator(".lv-skills-root")
    expect(rows.locator(".lv-skills-path")).to_have_text([first, second])
    sent = writes_to(page, SKILLS)
    release = hold_first(page, SKILLS)
    pane(page).locator(".lv-skills-add input").fill(spare)
    pane(page).get_by_role("button", name="＋ Add directory").click()
    # Its tab clicked again, Settings builds the pane anew: the add still out.
    pane(page).locator(".lv-skills-add input").evaluate(
        "(i) => { i.dataset.old = '1'; }"
    )
    page.get_by_role("tab", name="Skills", exact=True).click()
    expect(pane(page).locator(".lv-skills-add input[data-old]")).to_have_count(0)
    expect(rows.locator(".lv-skills-path")).to_have_text([first, second])
    rows.filter(has_text=second).get_by_role("button", name="Remove").click()
    release(2)
    assert bodies(sent) == [{"dirs": [first, second, spare]}, {"dirs": [first, spare]}]
    # The pane built again reads the list once nothing is left on its way.
    expect(rows.locator(".lv-skills-path")).to_have_text([first, spare])
    assert saved(page, settings)["skills"]["dirs"] == [first, spare]
    assert error_toasts(page) == []
