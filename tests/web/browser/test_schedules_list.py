"""The Scheduled runs list in a real browser: the empty page and its
templates, the rows (grouped by where each stands, what each says), the
active switch, and the ⋯ menu (Run now, Edit, Duplicate, Delete).

A fired run talks to a stub model in this process, whose reply waits until a
test lets it go. Skipped without ``playwright`` (``_harness.py`` says what
runs where).
"""

from __future__ import annotations

import re
import time
from typing import Any

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
)
from . import _schedules_site as fx
from ._schedules_site import (
    DAY,
    DIALOG,
    FAR,
    PAGE,
    TOAST,
    Model,
    Schedules,
    Sent,
    Site,
    dialog,
    events_open,
    menu_item,
    open_page,
    row,
    settle,
)

model, site, sched, page = fx.model, fx.site, fx.sched, fx.page  # the fixtures

pytestmark = pytest.mark.browser


def group(page: Any, name: str) -> Any:
    head = page.locator(".lv-sched-group-head", has_text=re.compile(f"^{name}"))
    return page.locator(f"{PAGE} .lv-sched-group", has=head)


def more(page: Any, name: str) -> None:
    row(page, name).get_by_role("button", name="More actions").click()


# ---- the empty page ---------------------------------------------------------


def test_an_empty_page_offers_three_templates(
    page: Any, site: Site, sched: Schedules
) -> None:
    open_page(page, site)
    empty = page.locator(f"{PAGE} .lv-sched-empty")
    expect(empty.locator(".lv-sched-empty-title")).to_have_text("No schedules yet")
    expect(empty.locator(".lv-sched-empty-text")).to_contain_text(
        "A schedule hands the agent an instruction on its own"
    )
    cards = empty.locator(".lv-sched-template")
    expect(cards.locator(".lv-sched-template-name")).to_have_text(
        ["Morning digest", "Watch CI", "Reminder"]
    )
    expect(cards.locator(".lv-sched-template-when")).to_have_text(
        ["Weekdays at 09:00", "Every 30 min", "Once, tomorrow 09:00"]
    )
    expect(empty.locator(".lv-sched-empty-tip")).to_contain_text(
        "You can also just ask in a chat"
    )
    expect(page.locator(f"{PAGE} .lv-sched-row")).to_have_count(0)


def test_a_template_fills_the_form_and_creating_opens_the_new_schedule(
    page: Any, site: Site, sched: Schedules
) -> None:
    open_page(page, site)
    sent = Sent(page)
    page.locator(".lv-sched-template", has_text="Watch CI").click()
    form = dialog(page)
    expect(form.locator(".lv-sched-form-title")).to_have_text("New schedule")
    expect(form.get_by_label("Name")).to_have_value("Watch CI")
    expect(form.get_by_label("Instruction")).to_have_value(
        re.compile("^Check whether the latest CI run passed")
    )
    expect(form.get_by_label("Name")).to_be_focused()  # the instruction is there
    expect(form.get_by_role("tab", name="Interval")).to_have_attribute(
        "aria-selected", "true"
    )
    expect(form.locator("input[type=number]").first).to_have_value("30")
    expect(form.get_by_role("tab", name="minutes")).to_have_attribute(
        "aria-selected", "true"
    )
    advanced = form.locator("details.lv-sched-advanced")
    expect(advanced).to_have_attribute("open", "")
    expect(advanced.locator(".lv-sched-advanced-set")).to_have_text(
        "until every job has passed · at most 24"
    )
    form.get_by_role("button", name="Create").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    [made] = sched.all()
    expect(page).to_have_url(re.compile(f"view=lovia-schedules/{made['id']}$"))
    expect(page.locator(f"{PAGE} .lv-sched-title")).to_have_text("Watch CI")
    [body] = sent.of("POST", "/api/schedules")
    assert body["name"] == "Watch CI"
    assert (body["trigger_kind"], body["trigger_expr"]) == ("every", "1800")
    assert (body["until"], body["max_fires"]) == ("every job has passed", 24)
    assert body["workspace_root"] == site.folders["ws"]
    assert "expires_at" not in body  # what is unset is left out
    assert (made["until"], made["max_fires"]) == ("every job has passed", 24)


# ---- rows ---------------------------------------------------------------------


def test_rows_are_grouped_by_where_each_stands(
    page: Any, site: Site, sched: Schedules
) -> None:
    now = time.time()
    # Listed newest first: the later one, unless sorted by when they fire.
    sched.add("Sooner one", name="Sooner", next_fire=FAR, created_at=now - 40)
    sched.add("Later one", name="Later", next_fire=FAR + DAY, created_at=now - 30)
    sched.add("Old pause", name="Paused first", active=False, created_at=now - 50)
    sched.add("New pause", name="Paused second", active=False, created_at=now - 10)
    sched.add(
        "Capped",
        name="Capped",
        active=False,
        finished_reason="max fires reached",
        max_fires=3,
        fire_count=3,
    )
    once = time.time() - 3600
    sched.add(
        "Said once",
        name="Said once",
        trigger_kind="at",
        trigger_expr=str(time.time() + DAY),
    )
    sched._sql(  # its moment passed: done without a reason
        "UPDATE chat_schedules SET trigger_expr = ?, next_fire = ?, active = 0 "
        "WHERE name = 'Said once'",
        (str(once), once),
    )
    open_page(page, site)
    active, paused = group(page, "Active"), group(page, "Paused")
    expect(active.locator(".lv-sched-count")).to_have_text("2")
    # Soonest first while active; newest first once paused.
    expect(active.locator(".lv-sched-row-name")).to_have_text(["Sooner", "Later"])
    expect(paused.locator(".lv-sched-row-name")).to_have_text(
        ["Paused second", "Paused first"]
    )
    ended = page.locator(f"{PAGE} details.lv-sched-done")
    expect(ended.locator("summary")).to_have_text(re.compile("^Ended\\s*2$"))
    expect(ended).not_to_have_attribute("open", "")
    expect(row(page, "Capped")).to_be_hidden()
    ended.locator("summary").click()
    expect(ended.locator(".lv-sched-row-name")).to_have_text(["Said once", "Capped"])

    soon = row(page, "Sooner")
    expect(soon).to_have_class(re.compile(r"\blv-active\b"))
    expect(soon.locator(".lv-sched-dot")).to_have_attribute("title", "Active")
    expect(soon.locator(".lv-sched-row-line")).to_have_text(
        "Every 2 days·next 2031-03-04 09:00"
    )
    expect(soon.locator(".lv-sched-standing")).to_have_attribute(
        "title", "2031-03-04 09:00"
    )
    expect(soon.get_by_role("switch")).to_have_attribute("aria-checked", "true")
    expect(soon.get_by_role("switch")).to_have_attribute("aria-label", "Pause")

    held = row(page, "Paused second")
    expect(held.locator(".lv-sched-dot")).to_have_class(re.compile(r"\blv-paused\b"))
    expect(held.locator(".lv-sched-standing")).to_have_text("Paused")
    expect(held.get_by_role("switch")).to_have_attribute("aria-checked", "false")
    expect(held.get_by_role("switch")).to_have_attribute("aria-label", "Resume")

    capped = row(page, "Capped")
    expect(capped.locator(".lv-sched-dot")).to_have_attribute("title", "Ended")
    expect(capped.locator(".lv-sched-standing")).to_have_text(
        "ended — reached its max fires"
    )
    expect(capped.locator(".lv-sched-row-facts")).to_have_text("3/3 fires")
    expect(capped.get_by_role("switch")).to_have_count(0)  # editing resumes it
    expect(capped.get_by_role("button", name="More actions")).to_be_visible()
    said = row(page, "Said once")
    expect(said.locator(".lv-sched-standing")).to_have_text("Ended")
    expect(said.get_by_role("switch")).to_have_count(0)


def test_a_row_says_what_was_set_and_how_its_last_run_went(
    page: Any, site: Site, sched: Schedules
) -> None:
    ids = site.chats({"title": "Home chat"})
    a = sched.add(
        "First line wins\nsecond line",
        trigger_kind="cron",
        trigger_expr="0 9 * * 1-5",
        session_id=ids["Home chat"],
        until="it works",
        max_fires=5,
    )
    b = sched.add("Will fail", name="Failing", trigger_expr=str(2 * DAY))
    sched.add(
        "Pending",
        name="One shot",
        trigger_kind="at",
        trigger_expr=str(FAR),
    )
    sched.run(a, "completed", started=time.time() - 60, took=5)
    sched.run(b, "failed", started=time.time() - 60, took=5, error="boom")
    open_page(page, site)
    first = row(page, "First line wins")  # no name: the first line
    expect(first).to_have_attribute("aria-label", "First line wins")
    expect(first.locator(".lv-sched-row-line")).to_contain_text("Weekdays at 09:00")
    expect(first.locator(".lv-sched-row-facts")).to_have_text(
        "Continues “Home chat” · until it works · 0/5 fires"
    )
    expect(first.locator(".lv-sched-last")).to_have_class(re.compile(r"\blv-ok\b"))
    expect(first.locator(".lv-sched-last")).to_have_attribute(
        "title", "Last run succeeded"
    )
    failing = row(page, "Failing")
    expect(failing.locator(".lv-sched-last")).to_have_class(re.compile(r"\blv-error\b"))
    expect(failing.locator(".lv-sched-last")).to_have_attribute(
        "title", "Last run failed: boom"
    )
    expect(failing.locator(".lv-sched-row-facts")).to_have_count(0)
    # A pending one-shot: its trigger already says when.
    shot = row(page, "One shot")
    expect(shot.locator(".lv-sched-row-line")).to_have_text("Once, 2031-03-04 09:00")
    expect(shot.locator(".lv-sched-standing")).to_have_count(0)
    expect(shot.locator(".lv-sched-last")).to_have_count(0)


def test_a_row_opens_its_schedule_by_click_or_key(
    page: Any, site: Site, sched: Schedules
) -> None:
    a = sched.add("Alpha task", name="Alpha")
    b = sched.add("Beta task", name="Beta")
    open_page(page, site)
    row(page, "Alpha").locator(".lv-sched-row-name").click()
    expect(page).to_have_url(re.compile(f"view=lovia-schedules/{a}$"))
    expect(page.locator(f"{PAGE} .lv-sched-title")).to_have_text("Alpha")
    page.locator(".lv-sched-back").click()
    expect(row(page, "Beta")).to_be_visible()
    row(page, "Beta").focus()
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(f"view=lovia-schedules/{b}$"))
    expect(page.locator(f"{PAGE} .lv-sched-title")).to_have_text("Beta")


def test_the_ended_group_stays_open_across_pages(
    page: Any, site: Site, sched: Schedules
) -> None:
    sched.add("Live", name="Live")
    sched.add("Gone", name="Gone", active=False, finished_reason="expired")
    open_page(page, site)
    ended = page.locator(f"{PAGE} details.lv-sched-done")
    ended.locator("summary").click()
    expect(row(page, "Gone")).to_be_visible()
    row(page, "Live").click()
    page.locator(".lv-sched-back").click()
    expect(row(page, "Gone")).to_be_visible()
    expect(row(page, "Gone").locator(".lv-sched-standing")).to_have_text(
        "ended — expired"
    )


# ---- the switch -----------------------------------------------------------------


def test_the_switch_pauses_and_resumes_without_opening_the_row(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Task", name="Task")
    open_page(page, site)
    sent = Sent(page)
    row(page, "Task").get_by_role("switch").click()
    paused = group(page, "Paused")
    expect(paused.locator(".lv-sched-row-name")).to_have_text(["Task"])
    expect(row(page, "Task").get_by_role("switch")).to_have_attribute(
        "aria-checked", "false"
    )
    expect(page).to_have_url(re.compile("view=lovia-schedules$"))
    assert sent.of("PATCH", sid) == [{"active": False}]
    assert sched.get(sid)["active"] is False
    row(page, "Task").get_by_role("switch").click()
    expect(group(page, "Active").locator(".lv-sched-row-name")).to_have_text(["Task"])
    expect(row(page, "Task").locator(".lv-sched-standing")).to_have_text(
        re.compile("^next ")
    )
    assert sent.of("PATCH", sid) == [{"active": False}, {"active": True}]
    assert sched.get(sid)["active"] is True


def test_the_switch_keeps_the_focus_as_its_row_moves(
    page: Any, site: Site, sched: Schedules
) -> None:
    sched.add("Task", name="Task")
    sched.add("Other", name="Other", active=False)
    open_page(page, site)
    switch = row(page, "Task").get_by_role("switch")
    switch.click()
    expect(group(page, "Paused").locator(".lv-sched-row-name")).to_have_text(
        ["Other", "Task"]
    )
    expect(switch).to_be_focused()
    for key, on, where in (("Space", "true", "Active"), ("Enter", "false", "Paused")):
        page.keyboard.press(key)
        expect(switch).to_have_attribute("aria-checked", on)
        name = group(page, where).locator(".lv-sched-row-name", has_text="Task")
        expect(name).to_be_visible()
        expect(switch).to_be_focused()


def test_the_switch_leaves_the_focus_put_elsewhere_meanwhile(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Task", name="Task")
    sched.add("Other", name="Other", active=False)
    open_page(page, site)
    release = held(page, f"**/api/schedules/{sid}")
    row(page, "Task").get_by_role("switch").click()
    row(page, "Other").focus()
    release()
    expect(group(page, "Paused").locator(".lv-sched-row-name")).to_have_text(
        ["Other", "Task"]
    )
    settle(page)
    expect(row(page, "Other")).to_be_focused()


def test_a_switch_on_a_schedule_deleted_elsewhere_says_so_and_drops_the_row(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Task", name="Task")
    sched.add("Other", name="Other")
    open_page(page, site)
    expect(row(page, "Task")).to_be_visible()
    site.api("DELETE", f"/api/schedules/{sid}")
    row(page, "Task").get_by_role("switch").click()
    expect(page.locator(TOAST)).to_contain_text("schedule not found")
    expect(row(page, "Task")).to_have_count(0)
    expect(row(page, "Other")).to_be_visible()


# ---- the ⋯ menu ---------------------------------------------------------------


def test_the_menu_offers_run_edit_duplicate_and_delete(
    page: Any, site: Site, sched: Schedules
) -> None:
    sched.add("Task", name="Task")
    open_page(page, site)
    more(page, "Task")
    menu = page.locator(".lv-popup-menu")
    expect(menu.get_by_role("menuitem")).to_have_text(
        ["Run now", "Edit", "Duplicate", "Delete"]
    )
    expect(menu.locator("[role=separator]")).to_have_count(1)
    expect(menu_item(page, "Delete")).to_have_class(re.compile(r"\blv-danger\b"))
    expect(page).to_have_url(re.compile("view=lovia-schedules$"))  # not the row


def test_run_now_shows_the_run_live_until_it_ends(
    page: Any, site: Site, sched: Schedules, model: Model
) -> None:
    sid = sched.add("Check the weather", name="Weather")
    open_page(page, site)
    events_open(page)
    sent = Sent(page)
    more(page, "Weather")
    menu_item(page, "Run now").click()
    expect(page.locator(TOAST)).to_contain_text("Started — running in the background")
    assert sent.of("POST", f"{sid}/run") == [None]
    weather = row(page, "Weather")
    expect(weather).to_have_class(re.compile(r"\blv-running\b"))
    expect(weather.locator(".lv-sched-dot")).to_have_attribute("title", "Running")
    expect(weather.locator(".lv-sched-standing")).to_have_text("running now")
    # Still listed with the active ones, and still switchable.
    expect(group(page, "Active").locator(".lv-sched-row-name")).to_have_text(
        ["Weather"]
    )
    expect(weather.get_by_role("switch")).to_have_attribute("aria-checked", "true")
    expect(weather.get_by_role("button", name="Watch")).to_be_visible()
    model.gate.set()
    expect(weather).to_have_class(re.compile(r"\blv-active\b"))
    expect(weather.get_by_role("button", name="Watch")).to_have_count(0)
    expect(weather.locator(".lv-sched-last")).to_have_attribute(
        "title", "Last run succeeded"
    )


def test_watch_opens_the_running_chat(page: Any, site: Site, sched: Schedules) -> None:
    sid = sched.add("Check the weather", name="Weather")
    open_page(page, site)
    events_open(page)
    fired = site.api("POST", f"/api/schedules/{sid}/run")["session_id"]
    weather = row(page, "Weather")
    weather.get_by_role("button", name="Watch").click()
    expect(page).to_have_url(re.compile(f"session={fired}"))
    expect(page.locator("#chat-title")).to_have_text("Check the weather")


def test_run_now_while_a_run_goes_on_says_it_did_not_fire(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Check the weather", name="Weather")
    open_page(page, site)
    events_open(page)
    site.api("POST", f"/api/schedules/{sid}/run")
    expect(row(page, "Weather")).to_have_class(re.compile(r"\blv-running\b"))
    more(page, "Weather")
    menu_item(page, "Run now").click()
    toast = page.locator(f"{TOAST}.lv-toast-error")
    expect(toast).to_contain_text("not fired: previous run still active")


def test_edit_from_the_menu_saves_and_redraws_the_row(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Old words", name="Old name", trigger_expr=str(2 * DAY))
    open_page(page, site)
    sent = Sent(page)
    more(page, "Old name")
    menu_item(page, "Edit").click()
    form = dialog(page)
    expect(form.locator(".lv-sched-form-title")).to_have_text("Edit schedule")
    expect(form.locator(".lv-sched-form-sub")).to_have_text("Old name")
    expect(form.get_by_label("Name")).to_have_value("Old name")
    expect(form.get_by_label("Instruction")).to_have_value("Old words")
    form.get_by_label("Name").fill("New name")
    form.get_by_role("button", name="Save").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    expect(row(page, "New name")).to_be_visible()
    expect(row(page, "Old name")).to_have_count(0)
    expect(page).to_have_url(re.compile("view=lovia-schedules$"))
    [body] = sent.of("PATCH", sid)
    assert body["name"] == "New name"
    assert (body["trigger_kind"], body["trigger_expr"]) == ("every", str(2 * DAY))
    assert "workspace_root" not in body and "workspace_mode" not in body


def test_duplicate_opens_a_new_form_as_a_copy(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add(
        "Copy me",
        name="Original",
        trigger_kind="cron",
        trigger_expr="15 7 * * 0,6",
        until="done",
    )
    open_page(page, site)
    sent = Sent(page)
    more(page, "Original")
    menu_item(page, "Duplicate").click()
    form = dialog(page)
    expect(form.locator(".lv-sched-form-title")).to_have_text("New schedule")
    expect(form.get_by_label("Name")).to_have_value("Original (copy)")
    expect(form.get_by_label("Instruction")).to_have_value("Copy me")
    expect(form.get_by_role("tab", name="Daily")).to_have_attribute(
        "aria-selected", "true"
    )
    pressed = form.locator(".lv-sched-day[aria-pressed=true]")
    expect(pressed).to_have_text(["Sa", "Su"])
    expect(form.locator("input[type=time]")).to_have_value("07:15")
    form.get_by_role("button", name="Create").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    copy = next(s for s in sched.all() if s["id"] != sid)
    expect(page).to_have_url(re.compile(f"view=lovia-schedules/{copy['id']}$"))
    assert (copy["name"], copy["trigger_expr"], copy["until"]) == (
        "Original (copy)",
        "15 7 * * 0,6",
        "done",
    )
    [body] = sent.of("POST", "/api/schedules")
    assert "id" not in body
    assert sched.get(sid)["name"] == "Original"


def test_delete_asks_first_and_cancel_keeps_it(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Task", name="Doomed")
    sched.add("Other", name="Kept")
    open_page(page, site)
    sent = Sent(page)
    more(page, "Doomed")
    menu_item(page, "Delete").click()
    confirm = page.locator("dialog.lv-custom-dialog")
    expect(confirm).to_contain_text(
        "Delete “Doomed” and its run history? The chats it ran in stay."
    )
    # It says what it does, in the danger look: not "OK".
    expect(confirm.get_by_role("button")).to_have_text(["Cancel", "Delete"])
    expect(confirm.get_by_role("button", name="Delete")).to_have_class(
        re.compile(r"\blv-btn-danger\b")
    )
    confirm.get_by_role("button", name="Cancel").click()
    expect(confirm).to_have_count(0)
    expect(row(page, "Doomed")).to_be_visible()
    assert sent.of("DELETE") == []
    more(page, "Doomed")
    menu_item(page, "Delete").click()
    page.locator("dialog.lv-custom-dialog").get_by_role("button", name="Delete").click()
    expect(row(page, "Doomed")).to_have_count(0)
    expect(row(page, "Kept")).to_be_visible()
    assert len(sent.of("DELETE", sid)) == 1
    assert [s["name"] for s in sched.all()] == ["Kept"]


def test_deleting_one_already_gone_says_nothing(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Task", name="Doomed")
    sched.add("Other", name="Kept")
    open_page(page, site)
    expect(row(page, "Doomed")).to_be_visible()
    site.api("DELETE", f"/api/schedules/{sid}")
    more(page, "Doomed")
    menu_item(page, "Delete").click()
    page.locator("dialog.lv-custom-dialog").get_by_role("button", name="Delete").click()
    expect(row(page, "Doomed")).to_have_count(0)
    expect(row(page, "Kept")).to_be_visible()
    # Now, not "within 5 s": a toast leaves by itself after a while.
    assert page.locator(f"{TOAST}.lv-toast-error").count() == 0


def test_new_schedule_opens_an_empty_form(
    page: Any, site: Site, sched: Schedules
) -> None:
    open_page(page, site)
    page.locator(PAGE).get_by_role("button", name="New schedule").click()
    form = dialog(page)
    expect(form.locator(".lv-sched-form-title")).to_have_text("New schedule")
    expect(form.locator(".lv-sched-form-sub")).to_have_text(
        "Have the agent carry out an instruction on its own, on time"
    )
    expect(form.get_by_label("Name")).to_have_value("")
    expect(form.get_by_label("Instruction")).to_have_value("")
    expect(form.get_by_label("Instruction")).to_be_focused()


def test_a_list_that_fails_to_load_says_so(
    page: Any, site: Site, sched: Schedules
) -> None:
    sched.add("Task", name="Task")
    page.route(re.compile(r"/api/schedules$"), lambda route: route.abort())
    open_page(page, site)
    expect(page.locator("#view .lv-sched-muted")).to_have_text(
        "Couldn’t load schedules."
    )
    expect(page.locator(f"{PAGE} .lv-sched-row")).to_have_count(0)
