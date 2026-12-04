"""The form that creates or edits a schedule, in a real browser: each kind
of "When" (Once, Daily with its day chips and presets, Interval, Cron), the
"Next:" preview the server computes, what it refuses before sending, where a
schedule runs, its stop condition and limits, and what Create and Save send.

No model is called: nothing here fires. Skipped without ``playwright``
(``_harness.py`` says what runs where).
"""

from __future__ import annotations

import datetime
import re
import time
from typing import Any

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
)
from . import _schedules_site as fx
from ._schedules_site import (
    DAY,
    DIALOG,
    EVENTS_OPEN,
    PAGE,
    TOAST,
    Schedules,
    Sent,
    Site,
    dialog,
    menu_item,
    open_page,
    settle,
)

model, site, sched, page = fx.model, fx.site, fx.sched, fx.page  # the fixtures

pytestmark = pytest.mark.browser

PREVIEW = ".lv-sched-preview"  # within the form
PROBLEM = ".lv-sched-form-foot .lv-sched-form-problem"  # within the form
ERROR_TOAST = f"{TOAST}.lv-toast-error"
NEXT3 = re.compile(r"^Next: [^·]+ · [^·]+ · [^·]+$")
ERROR = re.compile(r"\blv-error\b")


def no_error_toast(page: Any) -> None:
    """What the form refuses it says in the form: never in a toast."""
    settle(page)
    # Counted now: a toast leaves by itself, so waiting for none proves nothing.
    assert page.locator(ERROR_TOAST).count() == 0


def new_form(page: Any, site: Site) -> Any:
    open_page(page, site)
    page.locator(PAGE).get_by_role("button", name="New schedule").click()
    return dialog(page)


def edit_form(page: Any, site: Site, sid: str) -> Any:
    open_page(page, site, sid)
    page.locator(f"{PAGE} .lv-sched-head").get_by_role(
        "button", name="More actions"
    ).click()
    menu_item(page, "Edit").click()
    return dialog(page)


def tab(form: Any, name: str) -> Any:
    return form.get_by_role("tab", name=name, exact=True)


def pressed(form: Any) -> Any:
    return form.locator(".lv-sched-day[aria-pressed=true]")


def tomorrow_at_9() -> datetime.datetime:
    d = datetime.datetime.now() + datetime.timedelta(days=1)
    return d.replace(hour=9, minute=0, second=0, microsecond=0)


def create(form: Any) -> None:
    form.get_by_role("button", name="Create").click()


def open_chip(page: Any, chip: Any) -> Any:
    """Open a chip's menu. A menu closes on any scroll, so the form is
    scrolled to its end (and the scroll heard) before the click."""
    # The preview in first: its text moves what is under it.
    expect(page.locator(f"{DIALOG} .lv-sched-preview-text")).not_to_have_text("")
    chip.evaluate(
        """(b) => new Promise((done) => {
            const body = b.closest('.lv-sched-form-body');
            const top = body.scrollTop;
            body.scrollTop = body.scrollHeight;
            if (body.scrollTop === top) return done();
            body.addEventListener('scroll', () => done(), { once: true });
        })"""
    )
    settle(page)
    chip.click()
    return page.locator(".lv-popup-menu")


# ---- refused before sending ---------------------------------------------------


def test_create_without_an_instruction_says_so(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    sent = Sent(page)
    form.get_by_label("Name").fill("Nameless")
    form.get_by_label("Instruction").fill("   ")
    create(form)
    expect(form.locator(PROBLEM)).to_have_text("Write an instruction first")
    expect(form.get_by_label("Instruction")).to_be_focused()
    expect(form).to_be_visible()
    no_error_toast(page)
    assert sent.of("POST") == []


def test_a_problem_shows_beside_the_buttons_until_fixed_or_left(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    create(form)
    problem = form.locator(PROBLEM)
    expect(problem).to_have_text("Write an instruction first")
    expect(problem).to_have_attribute("role", "alert")
    # In the footer, clear of its buttons.
    box = problem.bounding_box()
    for name in ("Cancel", "Create"):
        button = form.locator(".lv-sched-form-foot").get_by_role("button", name=name)
        b = button.bounding_box()
        assert box["x"] + box["width"] <= b["x"] or b["x"] + b["width"] <= box["x"]
    no_error_toast(page)
    form.get_by_label("Instruction").fill("W")
    expect(problem).to_have_count(0)  # fixed: gone
    form.get_by_label("Instruction").fill("")
    create(form)
    expect(problem).to_have_text("Write an instruction first")
    page.keyboard.press("Escape")
    expect(page.locator(DIALOG)).to_have_count(0)
    page.locator(PAGE).get_by_role("button", name="New schedule").click()
    expect(dialog(page).locator(PROBLEM)).to_have_count(0)  # left: gone
    no_error_toast(page)


def test_cancel_the_cross_and_escape_send_nothing(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    sent = Sent(page)
    form.get_by_label("Instruction").fill("Something")
    form.get_by_role("button", name="Cancel", exact=True).last.click()
    expect(page.locator(DIALOG)).to_have_count(0)
    page.locator(PAGE).get_by_role("button", name="New schedule").click()
    form.get_by_label("Instruction").fill("Something")
    form.locator(".lv-sched-form-head").get_by_role("button", name="Cancel").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    page.locator(PAGE).get_by_role("button", name="New schedule").click()
    expect(form.get_by_label("Instruction")).to_have_value("")  # a fresh form
    form.get_by_label("Instruction").fill("Something")
    page.keyboard.press("Escape")
    expect(page.locator(DIALOG)).to_have_count(0)
    assert sent.of("POST") == [] and sched.all() == []


# ---- Daily ------------------------------------------------------------------------


def test_daily_is_the_default_every_day_at_nine(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    expect(form.get_by_role("tablist", name="When").get_by_role("tab")).to_have_text(
        ["Once", "Daily", "Interval", "Cron"]
    )
    expect(tab(form, "Daily")).to_have_attribute("aria-selected", "true")
    expect(form.locator(".lv-sched-day")).to_have_text(
        ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
    )
    expect(pressed(form)).to_have_count(7)
    expect(form.locator("input[type=time]")).to_have_value("09:00")
    expect(form.locator(PREVIEW)).to_have_text(NEXT3)
    expect(form.locator(".lv-sched-preview-text")).to_contain_text("09:00")
    # Only the Daily panel shows.
    expect(form.locator("input[type=datetime-local]").first).to_be_hidden()
    expect(form.locator("input.lv-mono")).to_be_hidden()


def test_daily_days_and_presets_make_the_cron_sent(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    sent = Sent(page)
    form.get_by_role("button", name="Weekdays").click()
    expect(pressed(form)).to_have_text(["Mo", "Tu", "We", "Th", "Fr"])
    form.get_by_role("button", name="Weekends").click()
    expect(pressed(form)).to_have_text(["Sa", "Su"])
    form.get_by_role("button", name="Sat").click()
    form.get_by_role("button", name="Sun").click()
    expect(pressed(form)).to_have_count(0)
    preview = form.locator(PREVIEW)
    expect(preview).to_have_text("Pick at least one day")
    expect(preview).to_have_class(re.compile(r"\blv-muted\b"))
    form.get_by_label("Instruction").fill("Water the plants")
    create(form)
    expect(preview).to_have_text("Pick at least one day")
    expect(preview).to_have_class(ERROR)
    no_error_toast(page)
    assert sent.of("POST") == []
    form.get_by_role("button", name="Every day").click()
    expect(pressed(form)).to_have_count(7)
    form.get_by_role("button", name="Mon").click()
    form.get_by_role("button", name="Wed").click()
    expect(pressed(form)).to_have_text(["Tu", "Th", "Fr", "Sa", "Su"])
    form.locator("input[type=time]").fill("08:30")
    expect(preview).to_have_text(NEXT3)
    expect(preview).not_to_have_class(re.compile(r"\blv-muted\b"))
    expect(form.locator(".lv-sched-preview-text")).to_contain_text("08:30")
    create(form)
    expect(page.locator(DIALOG)).to_have_count(0)
    [body] = sent.of("POST", "/api/schedules")
    assert (body["trigger_kind"], body["trigger_expr"]) == ("cron", "30 8 * * 0,2,4-6")
    assert body["input"] == "Water the plants"
    assert "name" not in body  # empty: the server names it by the instruction
    [made] = sched.all()
    expect(page).to_have_url(re.compile(f"view=lovia-schedules/{made['id']}$"))
    expect(page.locator(f"{PAGE} .lv-sched-title")).to_have_text("Water the plants")


# ---- Once ---------------------------------------------------------------------------


def test_once_needs_a_time_and_warns_of_a_past_one(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    sent = Sent(page)
    tab(form, "Once").click()
    expect(tab(form, "Once")).to_have_attribute("aria-selected", "true")
    expect(tab(form, "Daily")).to_have_attribute("aria-selected", "false")
    when = form.locator("input[type=datetime-local]").first
    expect(when).to_be_visible()
    expect(when).to_have_value("")
    preview = form.locator(PREVIEW)
    expect(preview).to_have_text("Pick a date and time")
    expect(preview).to_have_class(re.compile(r"\blv-muted\b"))
    form.get_by_label("Instruction").fill("Remind me")
    create(form)
    expect(preview).to_have_text("Pick a date and time")
    expect(preview).to_have_class(ERROR)
    no_error_toast(page)
    assert sent.of("POST") == []
    when.fill("2020-01-02T03:04")
    expect(preview).to_have_text("That moment has passed — pick a later one.")
    expect(preview).to_have_class(re.compile(r"\blv-error\b"))
    # Nor is a moment passed sent: the preview said so already.
    create(form)
    expect(preview).to_have_text("That moment has passed — pick a later one.")
    expect(form).to_be_visible()
    no_error_toast(page)
    assert sent.of("POST") == []
    when.fill("2031-03-04T09:00")
    expect(preview).to_have_text("Next: 2031-03-04 09:00")
    expect(preview).not_to_have_class(re.compile(r"\blv-error\b"))


def test_once_quick_picks_fill_the_time_sent(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    sent = Sent(page)
    tab(form, "Once").click()
    when = form.locator("input[type=datetime-local]").first
    form.get_by_role("button", name="In an hour").click()
    soon = datetime.datetime.now() + datetime.timedelta(hours=1)
    expect(when).to_have_value(
        re.compile("^" + soon.strftime("%Y-%m-%dT%H:") + r"\d\d$")
    )
    form.get_by_role("button", name="Tomorrow 09:00").click()
    at = tomorrow_at_9()
    expect(when).to_have_value(at.strftime("%Y-%m-%dT%H:%M"))
    expect(form.locator(PREVIEW)).to_have_text("Next: tomorrow 09:00")
    form.get_by_label("Instruction").fill("Remind me")
    create(form)
    expect(page.locator(DIALOG)).to_have_count(0)
    [body] = sent.of("POST", "/api/schedules")
    assert body["trigger_kind"] == "at"
    assert body["trigger_expr"] == str(int(at.timestamp()))


# ---- Interval ----------------------------------------------------------------------


def test_interval_counts_in_the_unit_picked(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    sent = Sent(page)
    tab(form, "Interval").click()
    every = form.locator("input[type=number]").first
    expect(every).to_have_value("30")
    units = form.get_by_role("tablist", name="Unit").get_by_role("tab")
    expect(units).to_have_text(["minutes", "hours", "days"])
    expect(tab(form, "minutes")).to_have_attribute("aria-selected", "true")
    expect(form.get_by_text("Counted from when you save.")).to_be_visible()
    preview = form.locator(PREVIEW)
    expect(preview).to_have_text(NEXT3)
    for bad in ("0", "1.5", ""):
        every.fill(bad)
        expect(preview).to_have_text("Enter a whole number")
    form.get_by_label("Instruction").fill("Poll it")
    create(form)
    expect(preview).to_have_text("Enter a whole number")
    expect(preview).to_have_class(ERROR)
    no_error_toast(page)
    assert sent.of("POST") == []
    every.fill("2")
    tab(form, "hours").click()
    expect(tab(form, "hours")).to_have_attribute("aria-selected", "true")
    expect(tab(form, "minutes")).to_have_attribute("aria-selected", "false")
    expect(preview).to_have_text(NEXT3)
    create(form)
    expect(page.locator(DIALOG)).to_have_count(0)
    [body] = sent.of("POST", "/api/schedules")
    assert (body["trigger_kind"], body["trigger_expr"]) == ("every", "7200")


def test_editing_an_interval_shows_its_unit(
    page: Any, site: Site, sched: Schedules
) -> None:
    secs = sched.add("Fast", name="Fast", trigger_expr="45")
    days = sched.add("Slow", name="Slow", trigger_expr=str(3 * DAY))
    form = edit_form(page, site, secs)
    expect(tab(form, "Interval")).to_have_attribute("aria-selected", "true")
    expect(form.locator("input[type=number]").first).to_have_value("45")
    expect(form.get_by_role("tablist", name="Unit").get_by_role("tab")).to_have_text(
        ["seconds", "minutes", "hours", "days"]
    )
    expect(tab(form, "seconds")).to_have_attribute("aria-selected", "true")
    page.keyboard.press("Escape")
    form = edit_form(page, site, days)
    expect(form.locator("input[type=number]").first).to_have_value("3")
    expect(tab(form, "days")).to_have_attribute("aria-selected", "true")
    expect(tab(form, "seconds")).to_have_count(0)


# ---- Cron -----------------------------------------------------------------------------


def test_cron_starts_from_the_daily_pick_and_says_it_in_words(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    form.get_by_role("button", name="Weekdays").click()
    form.locator("input[type=time]").fill("08:30")
    tab(form, "Cron").click()
    expr = form.locator("input.lv-mono")
    expect(expr).to_be_visible()
    expect(expr).to_have_value("30 8 * * 1-5")
    expect(form.get_by_text("“0 9 * * 1-5” is weekdays at 09:00")).to_be_visible()
    preview = form.locator(PREVIEW)
    expect(preview).to_have_text(
        re.compile(r"^Weekdays at 08:30 — Next: .+ · .+ · .+$")
    )
    expr.fill("*/15 * * * *")
    expect(preview).to_have_text(re.compile(r"^Every 15 min — Next: "))
    expr.fill("0 0 1 1 *")  # no words for it: the fires alone
    expect(preview).to_have_text(re.compile(r"^Next: \S"))
    expr.fill("")
    expect(preview).to_have_text("Enter a cron expression")
    # Back on Daily the pick is as it was; a typed expression stays too.
    expr.fill("5 4 * * *")
    tab(form, "Daily").click()
    expect(pressed(form)).to_have_text(["Mo", "Tu", "We", "Th", "Fr"])
    tab(form, "Cron").click()
    expect(expr).to_have_value("5 4 * * *")


def test_a_cron_the_server_refuses_is_said_and_not_saved(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    sent = Sent(page)
    tab(form, "Cron").click()
    expr = form.locator("input.lv-mono")
    expect(expr).to_have_value("0 9 * * *")  # the Daily default, carried over
    expr.fill("every morning")
    preview = form.locator(PREVIEW)
    expect(preview).to_contain_text("invalid cron expression 'every morning'")
    expect(preview).to_have_class(re.compile(r"\blv-error\b"))
    form.get_by_label("Instruction").fill("Do it")
    create(form)
    expect(form.locator(PROBLEM)).to_contain_text(
        "invalid cron expression 'every morning'"
    )
    no_error_toast(page)
    expect(form).to_be_visible()
    expect(form.get_by_role("button", name="Create")).to_be_enabled()
    assert len(sent.of("POST", "/api/schedules")) == 1
    assert sched.all() == []
    expr.fill("0 12 * * *")
    create(form)
    expect(page.locator(DIALOG)).to_have_count(0)
    [made] = sched.all()
    assert (made["trigger_kind"], made["trigger_expr"]) == ("cron", "0 12 * * *")


def test_editing_a_cron_opens_the_tab_that_can_show_it(
    page: Any, site: Site, sched: Schedules
) -> None:
    daily = sched.add(
        "A", name="Daily one", trigger_kind="cron", trigger_expr="0 7 * * *"
    )
    raw = sched.add(
        "B", name="Raw one", trigger_kind="cron", trigger_expr="0 */2 * * *"
    )
    form = edit_form(page, site, daily)
    expect(tab(form, "Daily")).to_have_attribute("aria-selected", "true")
    expect(pressed(form)).to_have_count(7)
    expect(form.locator("input[type=time]")).to_have_value("07:00")
    page.keyboard.press("Escape")
    form = edit_form(page, site, raw)
    expect(tab(form, "Cron")).to_have_attribute("aria-selected", "true")
    expect(form.locator("input.lv-mono")).to_have_value("0 */2 * * *")
    expect(form.locator(PREVIEW)).to_have_text(
        re.compile(r"^Every 2 h at :00 — Next: ")
    )


def _js_offset(seconds: int) -> str:
    h = seconds / 3600
    text = str(int(h)) if h == int(h) else str(h)
    return f"UTC{'+' if h >= 0 else ''}{text}"


def test_a_page_in_another_zone_is_told_the_server_time(
    browser: Any,  # noqa: F811  (the fixture)
    site: Site,
    sched: Schedules,
) -> None:
    here = time.localtime().tm_gmtoff
    zone = "Pacific/Kiritimati" if here != 14 * 3600 else "UTC"  # a zone not ours
    context = browser.new_context(
        viewport={"width": 1500, "height": 900}, locale="en-US", timezone_id=zone
    )
    context.set_default_timeout(5000)
    try:
        page = context.new_page()
        page.add_init_script(EVENTS_OPEN)
        form = new_form(page, site)
        preview = form.locator(PREVIEW)
        note = f"(server time, {_js_offset(here)})"
        expect(preview).to_have_text(re.compile(re.escape(note) + "$"))
        tab(form, "Interval").click()
        expect(preview).to_have_text(NEXT3)
        tab(form, "Cron").click()
        expect(preview).to_have_text(re.compile(re.escape(note) + "$"))
    finally:
        context.close()


@pytest.mark.parametrize("width", [1500, 420])
@pytest.mark.parametrize(
    ("locale", "label"), [("en-US", "Expression"), ("zh-CN", "表达式")]
)
def test_the_cron_label_shows_whole_beside_its_input(
    browser: Any,  # noqa: F811  (the fixture)
    site: Site,
    sched: Schedules,
    width: int,
    locale: str,
    label: str,
) -> None:
    context = browser.new_context(
        viewport={"width": width, "height": 900}, locale=locale
    )
    context.set_default_timeout(5000)
    try:
        page = context.new_page()
        open_page(page, site)
        page.locator(f"{PAGE} .lv-sched-head .lv-btn-primary").click()
        form = dialog(page)
        form.get_by_role("tablist").first.get_by_role("tab").nth(3).click()
        name = form.locator(".lv-sched-card-label", has_text=label)
        expect(name).to_be_visible()
        assert name.evaluate("(el) => el.scrollWidth <= el.clientWidth"), "clipped"
        a, b = name.bounding_box(), form.locator("input.lv-mono").bounding_box()
        apart = (
            a["x"] + a["width"] <= b["x"]
            or b["x"] + b["width"] <= a["x"]
            or a["y"] + a["height"] <= b["y"]
            or b["y"] + b["height"] <= a["y"]
        )
        assert apart, f"the label {a} is under its input {b}"
    finally:
        context.close()


# ---- the tabs by key -------------------------------------------------------------------


def test_the_when_tabs_move_by_arrows_home_and_end(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    tabs = form.get_by_role("tablist", name="When").get_by_role("tab")
    # One stop for the strip: the tab picked.
    assert tabs.evaluate_all("(els) => els.map((el) => el.tabIndex)") == [-1, 0, -1, -1]
    form.get_by_label("Instruction").focus()
    page.keyboard.press("Tab")
    expect(tab(form, "Daily")).to_be_focused()
    for key, name in (
        ("ArrowRight", "Interval"),
        ("End", "Cron"),
        ("ArrowRight", "Once"),  # round from the last
        ("ArrowLeft", "Cron"),  # and from the first
        ("Home", "Once"),
        ("ArrowLeft", "Cron"),
        ("ArrowLeft", "Interval"),
    ):
        page.keyboard.press(key)
        expect(tab(form, name)).to_be_focused()
        expect(tab(form, name)).to_have_attribute("aria-selected", "true")
    expect(form.locator("input[type=number]").first).to_be_visible()  # its panel
    assert tabs.evaluate_all("(els) => els.map((el) => el.tabIndex)") == [-1, -1, 0, -1]
    # The unit strip too.
    tab(form, "minutes").focus()
    page.keyboard.press("ArrowRight")
    expect(tab(form, "hours")).to_be_focused()
    expect(tab(form, "hours")).to_have_attribute("aria-selected", "true")


# ---- where it runs -------------------------------------------------------------------


def test_a_new_schedule_runs_where_picked(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    sent = Sent(page)
    folder = form.get_by_role("button", name="Folder")
    mode = form.get_by_role("button", name="Permission mode")
    expect(folder).to_have_text("ws")
    expect(folder).to_have_attribute("title", site.folders["ws"])
    expect(mode).to_have_text("Edit in workspace")
    caution = form.locator(".lv-sched-caution")
    expect(caution).to_contain_text("Runs unattended")
    menu = open_chip(page, folder)
    expect(menu.get_by_role("menuitemradio", name="ws")).to_have_attribute(
        "aria-checked", "true"
    )
    expect(menu.get_by_role("menuitem", name="Add workspace…")).to_be_visible()
    menu.get_by_role("menuitemradio", name="other").click()
    expect(folder).to_have_text("other")
    open_chip(page, mode)
    expect(menu.get_by_role("menuitemradio")).to_have_text(
        ["View only", "Edit in workspace", "Full access"]
    )
    menu.get_by_role("menuitemradio", name="Full access").click()
    expect(mode).to_have_text("Full access")
    expect(caution).to_be_hidden()  # nothing waits on an approval
    form.get_by_label("Instruction").fill("Clean up")
    create(form)
    expect(page.locator(DIALOG)).to_have_count(0)
    [body] = sent.of("POST", "/api/schedules")
    assert (body["workspace_root"], body["workspace_mode"]) == (
        site.folders["other"],
        "trusted",
    )
    [made] = sched.all()
    assert (made["workspace_root"], made["workspace_mode"]) == (
        site.folders["other"],
        "trusted",
    )


def test_an_edit_sends_where_only_once_changed(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add(
        "Task",
        name="Task",
        workspace_root=site.folders["other"],
        workspace_mode="readonly",
    )
    form = edit_form(page, site, sid)
    sent = Sent(page)
    expect(form.get_by_role("button", name="Folder")).to_have_text("other")
    expect(form.get_by_role("button", name="Permission mode")).to_have_text("View only")
    form.get_by_role("button", name="Save").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    [first] = sent.of("PATCH", sid)
    assert "workspace_root" not in first and "workspace_mode" not in first
    form = edit_form(page, site, sid)
    menu = open_chip(page, form.get_by_role("button", name="Folder"))
    menu.get_by_role("menuitemradio", name="ws").click()
    form.get_by_role("button", name="Save").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    second = sent.of("PATCH", sid)[1]
    assert (second["workspace_root"], second["workspace_mode"]) == (
        site.folders["ws"],
        "readonly",
    )
    expect(page.locator(f"{PAGE} .lv-sched-facts")).to_contain_text("ws · View only")


def test_a_schedule_tied_to_a_chat_can_be_cut_loose(
    page: Any, site: Site, sched: Schedules
) -> None:
    ids = site.chats({"title": "Home chat"})
    sid = sched.add("Task", name="Task", session_id=ids["Home chat"])
    form = edit_form(page, site, sid)
    sent = Sent(page)
    results = form.get_by_role("tablist", name="Results").get_by_role("tab")
    expect(results).to_have_text(["A new chat each run", "Continues “Home chat”"])
    expect(tab(form, "Continues “Home chat”")).to_have_attribute(
        "aria-selected", "true"
    )
    # A continued chat works where it always has: no folder to pick.
    expect(form.get_by_role("button", name="Folder")).to_be_hidden()
    tab(form, "A new chat each run").click()
    expect(form.get_by_role("button", name="Folder")).to_be_visible()
    tab(form, "Continues “Home chat”").click()
    expect(form.get_by_role("button", name="Folder")).to_be_hidden()
    form.get_by_role("button", name="Save").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    form = edit_form(page, site, sid)
    tab(form, "A new chat each run").click()
    form.get_by_role("button", name="Save").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    first, second = sent.of("PATCH", sid)
    assert first["session_id"] == ids["Home chat"]
    assert second["session_id"] is None
    assert "workspace_root" not in second
    expect(page.locator(f"{PAGE} .lv-sched-facts")).to_contain_text(
        "A new chat each run"
    )
    assert sched.get(sid)["session_id"] is None


# ---- stop condition and limits -----------------------------------------------------


def test_the_limits_fold_says_what_is_set_and_is_sent(
    page: Any, site: Site, sched: Schedules
) -> None:
    form = new_form(page, site)
    sent = Sent(page)
    advanced = form.locator("details.lv-sched-advanced")
    summary = advanced.locator(".lv-sched-advanced-set")
    expect(advanced).not_to_have_attribute("open", "")
    expect(advanced.locator(".lv-sched-advanced-title")).to_have_text(
        "Stop condition and limits"
    )
    expect(summary).to_have_text("none set")
    advanced.locator("summary").click()
    form.get_by_label("Stops when").fill("the build is green")
    expect(summary).to_have_text("until the build is green")
    form.get_by_label("Max fires").fill("3")
    expect(summary).to_have_text("until the build is green · at most 3")
    form.get_by_label("Expires").fill("2031-03-04T09:00")
    expect(summary).to_have_text(
        "until the build is green · at most 3 · expires 2031-03-04 09:00"
    )
    form.get_by_label("Instruction").fill("Check the build")
    form.get_by_label("Max fires").fill("0")
    advanced.locator("summary").click()  # folded: a bad cap opens it again
    expect(advanced).not_to_have_attribute("open", "")
    create(form)
    expect(advanced).to_have_attribute("open", "")
    assert sent.of("POST") == []
    form.get_by_label("Max fires").fill("3")
    create(form)
    expect(page.locator(DIALOG)).to_have_count(0)
    [body] = sent.of("POST", "/api/schedules")
    expires = datetime.datetime(2031, 3, 4, 9, 0).timestamp()
    assert (body["until"], body["max_fires"], body["expires_at"]) == (
        "the build is green",
        3,
        int(expires),
    )


def test_an_edit_shows_the_limits_set_open(
    page: Any, site: Site, sched: Schedules
) -> None:
    sid = sched.add("Task", name="Task", until="done", max_fires=4)
    plain = sched.add("Plain", name="Plain")
    form = edit_form(page, site, sid)
    advanced = form.locator("details.lv-sched-advanced")
    expect(advanced).to_have_attribute("open", "")
    expect(form.get_by_label("Stops when")).to_have_value("done")
    expect(form.get_by_label("Max fires")).to_have_value("4")
    expect(advanced.locator(".lv-sched-advanced-set")).to_have_text(
        "until done · at most 4"
    )
    sent = Sent(page)
    form.get_by_label("Stops when").fill("")
    form.get_by_label("Max fires").fill("")
    form.get_by_role("button", name="Save").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    [body] = sent.of("PATCH", sid)
    assert (body["until"], body["max_fires"], body["expires_at"]) == (None, None, None)
    got = sched.get(sid)
    assert (got["until"], got["max_fires"]) == (None, None)
    form = edit_form(page, site, plain)
    expect(form.locator("details.lv-sched-advanced")).not_to_have_attribute("open", "")
