"""Answers that arrive late on the Scheduled runs page, in a real browser:
each lands where it belongs, after the user has moved on or acted again.

An answer is made late with ``held()`` (or ``held_once()``, which holds one
request of several), never with a sleep. A page redraws 150 ms after it hears
something, through a fresh list of schedules; a test that needs that redraw
to be over waits for its answer. Skipped without ``playwright``
(``_harness.py`` says what runs where).
"""

from __future__ import annotations

import contextlib
import re
import time
from typing import Any, Iterator
from urllib.parse import urlsplit

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
)
from . import _schedules_site as fx
from ._schedules_site import (
    DIALOG,
    PAGE,
    TOAST,
    Model,
    Schedules,
    Sent,
    Site,
    dialog,
    events_open,
    held_once,
    menu_item,
    open_page,
    row,
    settle,
)

model, site, sched, page = fx.model, fx.site, fx.sched, fx.page  # the fixtures

pytestmark = pytest.mark.browser

HEAD = f"{PAGE} .lv-sched-head"


@contextlib.contextmanager
def a_redraw(page: Any) -> Iterator[None]:
    """Wait, after the block, for the next list of schedules the page asks
    for to be in and drawn (or dropped)."""
    with page.expect_response(
        lambda r: (
            r.request.method == "GET" and urlsplit(r.url).path == "/api/schedules"
        ),
        timeout=5000,
    ):
        yield
    settle(page)


def test_a_switch_answered_after_another_schedule_opened_leaves_it_open(
    page: Any, site: Site, sched: Schedules
) -> None:
    a = sched.add("Alpha task", name="Alpha")
    b = sched.add("Beta task", name="Beta")
    open_page(page, site, a)
    release = held(page, f"**/api/schedules/{a}")
    page.locator(HEAD).get_by_role("switch").click()
    page.locator(".lv-sched-back").click()
    row(page, "Beta").click()
    expect(page.locator(f"{HEAD} .lv-sched-title")).to_have_text("Beta")
    # Gone meanwhile: a redraw of Alpha's page would find it missing and
    # open the list over Beta's page.
    site.api("DELETE", f"/api/schedules/{a}")
    with a_redraw(page):
        release()
    expect(page).to_have_url(re.compile(f"view=lovia-schedules/{b}$"))
    expect(page.locator(f"{HEAD} .lv-sched-title")).to_have_text("Beta")


def test_two_quick_switches_end_where_the_server_does(
    page: Any, site: Site, sched: Schedules
) -> None:
    a = sched.add("Alpha task", name="Alpha")
    open_page(page, site)
    sent = Sent(page)
    release = held(page, f"**/api/schedules/{a}")
    switch = row(page, "Alpha").get_by_role("switch")
    switch.click()
    switch.click()
    with a_redraw(page):
        release()
    # The second click lands while the first is out: one switch, one write.
    assert len(sent.of("PATCH", a)) == 1
    stored = sched.get(a)["active"]
    expect(row(page, "Alpha").get_by_role("switch")).to_have_attribute(
        "aria-checked", "true" if stored else "false"
    )
    expect(row(page, "Alpha").locator(".lv-sched-standing")).to_have_text(
        re.compile("^next ") if stored else "Paused"
    )


def test_a_save_answered_after_the_form_closed_still_shows_on_the_page(
    page: Any, site: Site, sched: Schedules
) -> None:
    a = sched.add("Old words", name="Alpha")
    open_page(page, site, a)
    page.locator(HEAD).get_by_role("button", name="More actions").click()
    menu_item(page, "Edit").click()
    form = dialog(page)
    form.get_by_label("Instruction").fill("New words")
    release = held(page, f"**/api/schedules/{a}")
    form.get_by_role("button", name="Save").click()
    expect(form.get_by_role("button", name="Save")).to_be_disabled()
    page.keyboard.press("Escape")
    expect(page.locator(DIALOG)).to_have_count(0)
    expect(page.locator(f"{PAGE} .lv-sched-prompt")).to_have_text("Old words")
    with a_redraw(page):
        release()
    expect(page.locator(f"{PAGE} .lv-sched-prompt")).to_have_text("New words")
    expect(page.locator(DIALOG)).to_have_count(0)
    assert page.locator(f"{TOAST}.lv-toast-error").count() == 0  # now: toasts leave


def test_a_preview_answered_late_never_covers_a_newer_one(
    page: Any, site: Site, sched: Schedules
) -> None:
    open_page(page, site)
    page.locator(PAGE).get_by_role("button", name="New schedule").click()
    form = dialog(page)
    preview = form.locator(".lv-sched-preview")
    expect(preview).to_have_text(re.compile("^Next: "))
    form.get_by_role("tab", name="Cron").click()
    expr = form.locator("input.lv-mono")
    release = held_once(
        page,
        "**/api/schedules/preview",
        lambda req: "*/5" in (req.post_data or ""),
    )
    with page.expect_request(lambda r: "*/5" in (r.post_data or "")):
        expr.fill("*/5 * * * *")
    expr.fill("0 12 * * *")
    expect(preview).to_have_text(re.compile(r"^Every day at 12:00 — Next: "))
    release()
    expect(preview).to_have_text(re.compile(r"^Every day at 12:00 — Next: "))


class Stale:
    """The answer to the next GET of ``path``, as the server gave it when
    asked, handed to the page only on ``release()``: an older answer that
    lands after a newer one."""

    def __init__(self, page: Any, path: str) -> None:
        self.page, self.pattern = page, f"**{path}"
        self.caught: list[tuple[Any, Any]] = []
        page.route(self.pattern, self._handle)

    def _handle(self, route: Any) -> None:
        if not self.caught and route.request.method == "GET":
            self.caught.append((route, route.fetch()))
        else:
            route.continue_()

    def answered(self) -> None:
        """Wait until the server has answered the held request."""
        deadline = time.monotonic() + 5
        while not self.caught:
            assert time.monotonic() < deadline, "nothing asked: the test proves nothing"
            self.page.wait_for_timeout(20)

    def release(self) -> None:
        route, answer = self.caught[0]
        route.fulfill(response=answer)
        self.page.unroute(self.pattern)
        settle(self.page)
        settle(self.page)


def test_a_delete_answered_after_another_schedule_opened_leaves_it_open(
    page: Any, site: Site, sched: Schedules
) -> None:
    a = sched.add("Alpha task", name="Alpha")
    b = sched.add("Beta task", name="Beta")
    open_page(page, site)
    release = held(page, f"**/api/schedules/{a}")
    row(page, "Alpha").get_by_role("button", name="More actions").click()
    menu_item(page, "Delete").click()
    page.locator("dialog.lv-custom-dialog").get_by_role("button", name="Delete").click()
    row(page, "Beta").click()
    expect(page.locator(f"{HEAD} .lv-sched-title")).to_have_text("Beta")
    release()
    assert [s["name"] for s in sched.all()] == ["Beta"]
    expect(page).to_have_url(re.compile(f"view=lovia-schedules/{b}$"))
    expect(page.locator(f"{HEAD} .lv-sched-title")).to_have_text("Beta")


def test_a_create_answered_after_another_schedule_opened_leaves_it_open(
    page: Any, site: Site, sched: Schedules
) -> None:
    b = sched.add("Beta task", name="Beta")
    open_page(page, site)
    page.locator(PAGE).get_by_role("button", name="New schedule").click()
    form = dialog(page)
    form.get_by_label("Instruction").fill("Water the plants")
    release = held_once(page, "**/api/schedules", lambda req: req.method == "POST")
    form.get_by_role("button", name="Create").click()
    expect(form.get_by_role("button", name="Create")).to_be_disabled()
    page.keyboard.press("Escape")
    expect(page.locator(DIALOG)).to_have_count(0)
    row(page, "Beta").click()
    expect(page.locator(f"{HEAD} .lv-sched-title")).to_have_text("Beta")
    release()
    assert len(sched.all()) == 2
    expect(page).to_have_url(re.compile(f"view=lovia-schedules/{b}$"))
    expect(page.locator(f"{HEAD} .lv-sched-title")).to_have_text("Beta")


def test_a_create_answered_where_it_was_asked_opens_the_new_schedule(
    page: Any, site: Site, sched: Schedules
) -> None:
    open_page(page, site)
    page.locator(PAGE).get_by_role("button", name="New schedule").click()
    form = dialog(page)
    form.get_by_label("Instruction").fill("Water the plants")
    release = held_once(page, "**/api/schedules", lambda req: req.method == "POST")
    form.get_by_role("button", name="Create").click()
    page.keyboard.press("Escape")
    expect(page.locator(DIALOG)).to_have_count(0)
    release()
    [made] = sched.all()
    expect(page).to_have_url(re.compile(f"view=lovia-schedules/{made['id']}$"))


def test_a_switch_answered_after_going_back_shows_on_the_list(
    page: Any, site: Site, sched: Schedules
) -> None:
    a = sched.add("Alpha task", name="Alpha")
    open_page(page, site, a)
    release = held(page, f"**/api/schedules/{a}")
    page.locator(HEAD).get_by_role("switch").click()
    page.locator(".lv-sched-back").click()
    switch = row(page, "Alpha").get_by_role("switch")
    expect(switch).to_have_attribute("aria-checked", "true")  # not answered yet
    release()
    assert sched.get(a)["active"] is False
    expect(switch).to_have_attribute("aria-checked", "false")
    expect(row(page, "Alpha").locator(".lv-sched-standing")).to_have_text("Paused")


def test_an_older_list_answered_last_never_covers_a_newer_one(
    page: Any, site: Site, sched: Schedules, model: Model
) -> None:
    a = sched.add("Alpha task", name="Alpha")
    b = sched.add("Beta task", name="Beta")
    open_page(page, site)
    events_open(page)
    old = Stale(page, "/api/schedules")
    # A fire redraws the list: that list is held, as the server had it.
    site.api("POST", f"/api/schedules/{a}/run")
    old.answered()
    site.api("PATCH", f"/api/schedules/{b}", {"active": False})
    # The run's end redraws the list again, from the server as it is now.
    model.gate.set()
    beta = row(page, "Beta").get_by_role("switch")
    expect(beta).to_have_attribute("aria-checked", "false")
    expect(row(page, "Alpha").locator(".lv-sched-standing")).not_to_have_text(
        "running now"
    )
    old.release()
    expect(beta).to_have_attribute("aria-checked", "false")
    expect(row(page, "Beta").locator(".lv-sched-standing")).to_have_text("Paused")


def test_run_now_answered_after_its_page_opened_shows_the_run_there(
    page: Any, site: Site, sched: Schedules, model: Model
) -> None:
    a = sched.add("Check the weather", name="Weather")
    open_page(page, site)
    events_open(page)
    release = held(page, f"**/api/schedules/{a}/run")
    row(page, "Weather").get_by_role("button", name="More actions").click()
    menu_item(page, "Run now").click()
    row(page, "Weather").click()
    expect(page.locator(f"{HEAD} .lv-sched-title")).to_have_text("Weather")
    expect(page.locator(f"{PAGE} .lv-sched-note")).to_have_count(0)
    release()
    expect(page.locator(TOAST)).to_contain_text("Started — running in the background")
    expect(page.locator(f"{PAGE} .lv-sched-note")).to_contain_text(
        "A run is in progress."
    )
    model.gate.set()
    expect(page.locator(f"{PAGE} .lv-sched-note")).to_have_count(0)
