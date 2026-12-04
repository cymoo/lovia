"""A schedule's own page in a real browser (its facts, its run history and
opening a run's chat, its actions, the notes of an ended or running one), and
the open chat's schedules button in the top bar.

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
    load,
)
from . import _schedules_site as fx
from ._schedules_site import (
    DAY,
    DIALOG,
    FAR,
    PAGE,
    TOAST,
    VIEW,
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

from .test_sidebar import row as chat_row

model, site, sched, page = fx.model, fx.site, fx.sched, fx.page  # the fixtures

pytestmark = pytest.mark.browser

HEAD = f"{PAGE} .lv-sched-head"
NOTE = f"{PAGE} .lv-sched-note"
RUNS = f"{PAGE} .lv-sched-run"
CHIP = "#chat-schedules-btn"
PROBLEM = ".lv-sched-form-foot .lv-sched-form-problem"  # within the form


def no_error_toast(page: Any) -> None:
    """What the form refuses it says in the form: never in a toast."""
    settle(page)
    # Counted now: a toast leaves by itself, so waiting for none proves nothing.
    assert page.locator(f"{TOAST}.lv-toast-error").count() == 0


def stamp(epoch: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch))


def fact(page: Any, label: str) -> Any:
    """The value a schedule's Settings list gives ``label``."""
    return page.locator(f"{PAGE} .lv-sched-facts dt:text-is('{label}') + dd")


def section(page: Any, title: str) -> Any:
    head = page.locator(".lv-sched-section-title", has_text=title)
    return page.locator(f"{PAGE} .lv-sched-section", has=head)


# ---- what it says ---------------------------------------------------------------


def test_the_page_says_what_was_set(page: Any, site: Site, sched: Schedules) -> None:
    ids = site.chats({"title": "Home chat"})
    created = FAR - 30 * DAY
    sid = sched.add(
        "Summarize the news",
        name="Digest",
        trigger_kind="cron",
        trigger_expr="0 9 * * 1-5",
        session_id=ids["Home chat"],
        until="nothing is new",
        max_fires=5,
        expires_at=FAR + DAY,
        fire_count=2,
        next_fire=FAR,
        created_at=created,
    )
    open_page(page, site, sid)
    expect(page.locator(f"{HEAD} .lv-sched-title")).to_have_text("Digest")
    sub = page.locator(f"{HEAD} .lv-sched-sub")
    expect(sub).to_have_text("Weekdays at 09:00 · next 2031-03-04 09:00")
    expect(sub.locator(".lv-sched-dot")).to_have_class(re.compile(r"\blv-active\b"))
    actions = page.locator(f"{HEAD} .lv-sched-actions")
    expect(actions.get_by_role("button", name="Run now")).to_be_visible()
    expect(actions.locator(".lv-sched-switch")).to_have_text("Active")
    expect(actions.get_by_role("switch")).to_have_attribute("aria-checked", "true")
    expect(page.locator(".lv-sched-back")).to_have_text("Scheduled runs")
    expect(page.locator(f"{PAGE} .lv-sched-prompt")).to_have_text("Summarize the news")
    expect(page.locator(f"{PAGE} .lv-sched-facts dt")).to_have_text(
        ["When", "Runs in", "Results", "Stops when", "Limits", "Created"]
    )
    expect(fact(page, "When")).to_have_text("Weekdays at 09:00")
    expect(fact(page, "When")).to_have_attribute("title", "cron 0 9 * * 1-5")
    expect(fact(page, "Runs in")).to_have_text("Agent’s directory")
    expect(fact(page, "Results")).to_have_text("Continues “Home chat”")
    expect(fact(page, "Stops when")).to_have_text("nothing is new")
    expect(fact(page, "Limits")).to_have_text(f"2/5 fires · expires {stamp(FAR + DAY)}")
    expect(fact(page, "Created")).to_have_text(stamp(created))
    expect(section(page, "Run history").locator(".lv-sched-muted")).to_have_text(
        "No runs yet."
    )
    expect(page.locator(NOTE)).to_have_count(0)


def test_a_fresh_chat_schedule_in_a_folder_says_where_it_runs(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add(
        "Tidy up",
        name="Tidy",
        workspace_root=site.folders["other"],
        workspace_mode="trusted",
    )
    open_page(page, site, sid)
    expect(fact(page, "Runs in")).to_have_text("other · Full access")
    expect(fact(page, "Runs in")).to_have_attribute("title", site.folders["other"])
    expect(fact(page, "Results")).to_have_text("A new chat each run")
    expect(fact(page, "Stops when")).to_have_count(0)
    expect(fact(page, "Limits")).to_have_count(0)


def test_a_long_instruction_folds_until_show_all(
    page: Any, site: Site, sched: Schedules
) -> None:
    long = "\n".join(f"Step {i}: do the thing." for i in range(1, 41))
    a = sched.add(long, name="Long")
    b = sched.add("Short one", name="Short")
    open_page(page, site, a)
    prompt = section(page, "Instruction")
    show = prompt.get_by_role("button", name="Show all")
    expect(show).to_be_visible()
    expect(prompt.locator(".lv-sched-prompt")).not_to_have_class(
        re.compile(r"\blv-open\b")
    )
    show.click()
    expect(prompt.locator(".lv-sched-prompt")).to_have_class(re.compile(r"\blv-open\b"))
    expect(show).to_have_count(0)
    open_page(page, site, b)
    expect(page.locator(f"{PAGE} .lv-sched-prompt")).to_have_text("Short one")
    expect(section(page, "Instruction").get_by_role("button")).to_have_count(0)


# ---- run history ------------------------------------------------------------------


def test_the_history_lists_each_run_newest_first(
    page: Any, site: Site, sched: Schedules
) -> None:
    ids = site.chats({"title": "Fired chat"})
    sid = sched.add("Task", name="Task")
    hour = 3600
    sched.run(
        sid,
        "completed",
        started=FAR - 1 * hour,
        took=12,
        session_id=ids["Fired chat"],
        tokens=1234,
    )
    sched.run(sid, "failed", started=FAR - 2 * hour, took=3, error="boom")
    sched.run(sid, "skipped", started=FAR - 3 * hour, error="previous run still live")
    sched.run(sid, "cancelled", started=FAR - 4 * hour, took=150)
    sched.run(sid, "interrupted", started=FAR - 5 * hour, took=89)
    sched.run(sid, "waiting", started=FAR - 6 * hour)
    open_page(page, site, sid)
    runs = page.locator(RUNS)
    expect(runs.locator(".lv-sched-run-status")).to_have_text(
        [
            "Succeeded",
            "Failed",
            "Skipped",
            "Stopped",
            "Interrupted",
            "Awaiting approval",
        ]
    )
    expect(runs.locator(".lv-sched-run-detail")).to_have_text(
        ["12s · 1,234 tokens", "boom", "previous run still live", "3 min", "89s", ""]
    )
    expect(runs.first).to_have_class(re.compile(r"\blv-completed\b"))
    when = runs.first.locator(".lv-sched-run-when")
    expect(when).to_have_text(stamp(FAR - hour))
    expect(when).to_have_attribute(
        "title", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(FAR - hour))
    )
    expect(runs.nth(1).locator(".lv-sched-run-detail")).to_have_attribute(
        "title", "boom"
    )
    # Only a run that reached a chat offers it.
    expect(runs.get_by_role("button", name="Open chat")).to_have_count(1)
    runs.first.get_by_role("button", name="Open chat").click()
    expect(page).to_have_url(re.compile(f"session={ids['Fired chat']}"))
    expect(page.locator("#chat-title")).to_have_text("Fired chat")


def test_the_history_shows_more_on_asking(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Task", name="Task")
    for i in range(25):
        sched.run(sid, "completed", started=FAR - i * 60, took=1)
    open_page(page, site, sid)
    runs = page.locator(RUNS)
    expect(runs).to_have_count(20)
    asked: list[str] = []
    page.on("request", lambda r: asked.append(r.url) if "/runs" in r.url else None)
    page.get_by_role("button", name="Show more").click()
    expect(runs).to_have_count(25)
    expect(page.get_by_role("button", name="Show more")).to_have_count(0)
    assert any("limit=40" in u for u in asked)


def test_a_history_that_fails_to_load_says_so(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Task", name="Task")
    page.route(re.compile(r"/api/schedules/[^/]+/runs"), lambda r: r.abort())
    open_page(page, site, sid)
    expect(section(page, "Run history").locator(".lv-sched-muted")).to_have_text(
        "Couldn’t load the run history."
    )
    expect(page.locator(f"{HEAD} .lv-sched-title")).to_have_text("Task")


# ---- actions ---------------------------------------------------------------------


def test_the_switch_pauses_it_here(page: Any, site: Site, sched: Schedules) -> None:
    sid = sched.add("Task", name="Task")
    open_page(page, site, sid)
    sent = Sent(page)
    page.locator(HEAD).get_by_role("switch").click()
    actions = page.locator(f"{HEAD} .lv-sched-actions")
    expect(actions.locator(".lv-sched-switch")).to_have_text("Paused")
    expect(actions.get_by_role("switch")).to_have_attribute("aria-checked", "false")
    expect(actions.get_by_role("switch")).to_have_attribute("aria-label", "Resume")
    expect(page.locator(f"{HEAD} .lv-sched-sub")).to_have_text("Every 2 days · Paused")
    expect(page.locator(f"{HEAD} .lv-sched-dot")).to_have_class(
        re.compile(r"\blv-paused\b")
    )
    assert sent.of("PATCH", sid) == [{"active": False}]


def test_run_now_here_shows_the_run_until_it_ends(
    page: Any, site: Site, sched: Schedules, model: Model
) -> None:
    sid = sched.add("Check the weather", name="Weather")
    open_page(page, site, sid)
    events_open(page)
    page.locator(HEAD).get_by_role("button", name="Run now").click()
    expect(page.locator(TOAST)).to_contain_text("Started — running in the background")
    note = page.locator(NOTE)
    expect(note).to_contain_text("A run is in progress.")
    expect(page.locator(f"{HEAD} .lv-sched-sub")).to_contain_text("running now")
    expect(page.locator(RUNS).locator(".lv-sched-run-status")).to_have_text(["Running"])
    model.gate.set()
    expect(note).to_have_count(0)
    expect(page.locator(RUNS).locator(".lv-sched-run-status")).to_have_text(
        ["Succeeded"]
    )
    got = sched.get(sid)
    assert got["last_status"] == "ok"
    page.locator(RUNS).get_by_role("button", name="Open chat").click()
    expect(page).to_have_url(re.compile(f"session={got['last_session_id']}"))


def test_watch_in_the_running_note_opens_its_chat(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Check the weather", name="Weather")
    open_page(page, site, sid)
    events_open(page)
    fired = site.api("POST", f"/api/schedules/{sid}/run")["session_id"]
    page.locator(NOTE).get_by_role("button", name="Watch").click()
    expect(page).to_have_url(re.compile(f"session={fired}"))
    expect(page.locator("#chat-title")).to_have_text("Check the weather")


def test_its_menu_has_no_run_now_and_delete_goes_back_to_the_list(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Task", name="Doomed")
    sched.add("Other", name="Kept")
    open_page(page, site, sid)
    page.locator(HEAD).get_by_role("button", name="More actions").click()
    menu = page.locator(".lv-popup-menu")
    expect(menu.get_by_role("menuitem")).to_have_text(["Edit", "Duplicate", "Delete"])
    menu_item(page, "Delete").click()
    page.locator("dialog.lv-custom-dialog").get_by_role("button", name="Delete").click()
    expect(page).to_have_url(re.compile("view=lovia-schedules$"))
    expect(row(page, "Kept")).to_be_visible()
    expect(row(page, "Doomed")).to_have_count(0)
    assert [s["name"] for s in sched.all()] == ["Kept"]


def test_edit_here_saves_and_redraws_the_page(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Old words", name="Task")
    open_page(page, site, sid)
    page.locator(HEAD).get_by_role("button", name="More actions").click()
    menu_item(page, "Edit").click()
    form = dialog(page)
    form.get_by_label("Instruction").fill("New words")
    form.get_by_role("button", name="Save").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page.locator(f"{PAGE} .lv-sched-prompt")).to_have_text("New words")
    expect(page).to_have_url(re.compile(f"view=lovia-schedules/{sid}$"))
    assert sched.get(sid)["input"] == "New words"


def test_a_schedule_gone_elsewhere_opens_the_list(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Task", name="Gone")
    sched.add("Other", name="Kept")
    site.api("DELETE", f"/api/schedules/{sid}")
    open_page(page, site, sid)
    expect(page).to_have_url(re.compile("view=lovia-schedules$"))
    expect(row(page, "Kept")).to_be_visible()


def test_the_back_link_opens_the_list(page: Any, site: Site, sched: Schedules) -> None:
    sid = sched.add("Task", name="Task")
    open_page(page, site, sid)
    page.locator(".lv-sched-back").click()
    expect(page).to_have_url(re.compile("view=lovia-schedules$"))
    expect(row(page, "Task")).to_be_visible()


# ---- an ended schedule ----------------------------------------------------------


def test_an_ended_schedule_says_why_and_editing_runs_it_again(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add(
        "Task",
        name="Capped",
        active=False,
        finished_reason="max fires reached",
        max_fires=3,
        fire_count=3,
    )
    open_page(page, site, sid)
    note = page.locator(NOTE)
    expect(note).to_contain_text("This schedule has ended: reached its max fires.")
    expect(note.locator(".lv-sched-note-hint")).to_have_text(
        "Raise “Max fires” to let it run again."
    )
    expect(page.locator(f"{HEAD} .lv-sched-sub")).to_have_text(
        "Every 2 days · ended — reached its max fires"
    )
    expect(page.locator(HEAD).get_by_role("switch")).to_have_count(0)
    sent = Sent(page)
    note.get_by_role("button", name="Edit to run again").click()
    form = dialog(page)
    expect(form.locator(".lv-sched-form-title")).to_have_text("Edit schedule")
    advanced = form.locator("details.lv-sched-advanced")
    expect(advanced).to_have_attribute("open", "")
    form.get_by_role("button", name="Save").click()
    expect(form.locator(PROBLEM)).to_have_text("Raise “Max fires” to let it run again.")
    no_error_toast(page)
    expect(form).to_be_visible()
    assert sent.of("PATCH") == []
    form.get_by_label("Max fires").fill("5")
    form.get_by_role("button", name="Save").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    expect(note).to_have_count(0)
    expect(page.locator(HEAD).get_by_role("switch")).to_have_attribute(
        "aria-checked", "true"
    )
    [body] = sent.of("PATCH", sid)
    assert (body["active"], body["max_fires"]) == (True, 5)
    got = sched.get(sid)
    assert (got["active"], got["finished_reason"]) == (True, None)


def test_an_ended_one_shot_needs_a_later_time(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add(
        "Remind me", name="Reminder", trigger_kind="at", trigger_expr=str(FAR)
    )
    past = time.time() - DAY
    sched._sql(
        "UPDATE chat_schedules SET trigger_expr = ?, next_fire = ?, active = 0 "
        "WHERE id = ?",
        (str(int(past)), past, sid),
    )
    open_page(page, site, sid)
    note = page.locator(NOTE)
    expect(note).to_contain_text("This schedule has ended: its one run is done.")
    expect(note.locator(".lv-sched-note-hint")).to_have_count(0)
    sent = Sent(page)
    note.get_by_role("button", name="Edit to run again").click()
    form = dialog(page)
    expect(form.get_by_role("tab", name="Once")).to_have_attribute(
        "aria-selected", "true"
    )
    form.get_by_role("button", name="Save").click()
    preview = form.locator(".lv-sched-preview")
    expect(preview).to_have_text("That moment has passed — pick a later one.")
    expect(preview).to_have_class(re.compile(r"\blv-error\b"))
    no_error_toast(page)
    expect(form.locator("details.lv-sched-advanced")).not_to_have_attribute("open", "")
    assert sent.of("PATCH") == []
    form.get_by_role("button", name="Tomorrow 09:00").click()
    form.get_by_role("button", name="Save").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    expect(note).to_have_count(0)
    [body] = sent.of("PATCH", sid)
    assert body["active"] is True and body["trigger_kind"] == "at"
    assert float(body["trigger_expr"]) > time.time()


def test_an_expired_schedule_needs_a_later_expiry(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add(
        "Task",
        name="Expired",
        expires_at=time.time() - DAY,
        active=False,
        finished_reason="expired",
    )
    open_page(page, site, sid)
    expect(page.locator(NOTE)).to_contain_text("This schedule has ended: expired.")
    sent = Sent(page)
    page.locator(NOTE).get_by_role("button", name="Edit to run again").click()
    form = dialog(page)
    form.get_by_role("button", name="Save").click()
    expect(form.locator(PROBLEM)).to_have_text(
        "The expiry has passed — set a later one or clear it."
    )
    no_error_toast(page)
    expect(form.locator("details.lv-sched-advanced")).to_have_attribute("open", "")
    assert sent.of("PATCH") == []
    form.get_by_label("Expires").fill("")
    form.get_by_role("button", name="Save").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    [body] = sent.of("PATCH", sid)
    assert (body["active"], body["expires_at"]) == (True, None)


# ---- the open chat's schedules button ----------------------------------------------


def test_a_chat_with_one_schedule_links_to_it(
    page: Any, site: Site, sched: Schedules
) -> None:
    ids = site.chats({"title": "Home chat"}, {"title": "Bare chat"})
    sid = sched.add("Task", name="Nightly", session_id=ids["Home chat"])
    load(page, site.url + f"?session={ids['Home chat']}")
    chip = page.locator(CHIP)
    expect(chip).to_have_text("Nightly")
    expect(chip).to_have_attribute("title", "Schedules that run in this chat")
    chat_row(page, "Bare chat").click()
    expect(page.locator("#chat-title")).to_have_text("Bare chat")
    expect(chip).to_be_hidden()
    chat_row(page, "Home chat").click()
    expect(chip).to_have_text("Nightly")
    chip.click()
    expect(page).to_have_url(re.compile(f"view=lovia-schedules/{sid}$"))
    expect(page.locator(f"{HEAD} .lv-sched-title")).to_have_text("Nightly")


def test_a_chat_with_several_schedules_links_to_the_list(
    page: Any, site: Site, sched: Schedules
) -> None:
    ids = site.chats({"title": "Home chat"})
    home = ids["Home chat"]
    sched.add("One", name="One", session_id=home)
    sched.add("Two", name="Two", session_id=home, active=False)  # paused counts
    sched.add(
        "Three",
        name="Three",
        session_id=home,
        active=False,
        finished_reason="expired",
    )  # ended does not
    load(page, site.url + f"?session={home}")
    chip = page.locator(CHIP)
    expect(chip).to_have_text("2 scheduled")
    chip.click()
    expect(page).to_have_url(re.compile("view=lovia-schedules$"))
    expect(row(page, "One")).to_be_visible()


def test_deleting_its_schedule_takes_the_button_away(
    page: Any, site: Site, sched: Schedules
) -> None:
    ids = site.chats({"title": "Home chat"})
    sid = sched.add("Task", name="Nightly", session_id=ids["Home chat"])
    # No lifecycle stream, whose opening refreshes the button too: only the
    # delete may.
    page.route("**/api/events*", lambda route: route.abort())
    load(page, site.url + f"?session={ids['Home chat']}")
    page.locator(CHIP).click()
    page.locator(HEAD).get_by_role("button", name="More actions").click()
    menu_item(page, "Delete").click()
    page.locator("dialog.lv-custom-dialog").get_by_role("button", name="Delete").click()
    expect(page).to_have_url(re.compile("view=lovia-schedules$"))
    assert sched.all() == []
    chat_row(page, "Home chat").click()
    expect(page.locator("#chat-title")).to_have_text("Home chat")
    expect(page.locator(CHIP)).to_be_hidden()
    assert sid


def test_the_list_page_is_reached_from_the_sidebar(
    page: Any, site: Site, sched: Schedules
) -> None:
    sched.add("Task", name="Task")
    load(page, site.url)
    page.locator("#schedules-btn").click()
    expect(page).to_have_url(re.compile(re.escape(VIEW) + "$"))
    expect(page.locator(f"{PAGE} .lv-sched-title").first).to_have_text("Scheduled runs")
    expect(row(page, "Task")).to_be_visible()
