"""What the Scheduled runs tests share: a ``lovia web`` on a stub model, a
way to put schedules and their run history in it, and the page's parts.

Schedules are made through ``POST /api/schedules`` (so each is as the server
makes one), then the fields a test sets that the API doesn't (why it ended,
its fire count, when it fires next) are written into the server's database.
Run records are written there too. The scheduler polls once a second; a
seeded schedule's next fire is never due during a test, so it fires only
when the test fires it.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from typing import Any, Callable, Iterator

import pytest

from ._harness import load, new_page
from .test_sidebar import EVENTS_OPEN, Site, serving_site
from .test_sidebar_runs import Model

VIEW = "?view=lovia-schedules"
PAGE = "#view .lv-sched-page"
ROW = f"{PAGE} .lv-sched-row"
DIALOG = "dialog.lv-sched-dialog"
TOAST = ".lv-toast"
DAY = 86400
# A day well ahead of any test's run, at 09:00 local (the browser and the
# server share this machine's zone): what "next" says for it is a date.
FAR = time.mktime((2031, 3, 4, 9, 0, 0, 0, 0, -1))


def exact(text: str) -> re.Pattern[str]:
    return re.compile(f"^{re.escape(text)}$")


class Schedules:
    """The schedules and run records of a site's database."""

    def __init__(self, site: Site) -> None:
        self.site = site
        self.db = str(site.home / "lovia.db")

    def _sql(self, sql: str, args: tuple[Any, ...] = ()) -> None:
        with sqlite3.connect(self.db, timeout=10) as con:
            con.execute(sql, args)

    def clear(self) -> None:
        self._sql("DELETE FROM chat_runs WHERE source LIKE 'schedule:%'")
        self._sql("DELETE FROM chat_schedules")

    def add(self, input: str, **fields: Any) -> str:
        """Create a schedule (every two days unless said), then write the
        fields the API doesn't take; returns its id."""
        spec: dict[str, Any] = {
            "input": input,
            "trigger_kind": "every",
            "trigger_expr": str(2 * DAY),
        }
        db: dict[str, Any] = {}
        for k, v in fields.items():
            if k in (
                "active",
                "next_fire",
                "fire_count",
                "finished_reason",
                "created_at",
            ):
                db[k] = v
            else:
                spec[k] = v
        made = self.site.api("POST", "/api/schedules", spec)
        if db:
            sets = ", ".join(f"{k} = ?" for k in db)
            self._sql(
                f"UPDATE chat_schedules SET {sets} WHERE id = ?",
                (*db.values(), made["id"]),
            )
        return str(made["id"])

    def run(
        self,
        schedule_id: str,
        status: str,
        *,
        started: float,
        took: float | None = None,
        session_id: str | None = None,
        error: str | None = None,
        tokens: int | None = None,
    ) -> None:
        """A run record of ``schedule_id``'s, as its fire left it."""
        usage = json.dumps({"total_tokens": tokens}) if tokens is not None else None
        self._sql(
            "INSERT INTO chat_runs (id, session_id, agent, source, status, error, "
            "started_at, finished_at, usage_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                uuid.uuid4().hex,
                session_id,
                "lovia",
                f"schedule:{schedule_id}",
                status,
                error,
                started,
                None if took is None else started + took,
                usage,
            ),
        )

    def get(self, schedule_id: str) -> Any:
        return self.site.api("GET", f"/api/schedules/{schedule_id}")

    def all(self) -> list[Any]:
        return list(self.site.api("GET", "/api/schedules"))


@pytest.fixture(scope="module")
def model() -> Iterator[Model]:
    """The stub model: a fired run's reply waits for ``model.gate``."""
    m = Model()
    yield m
    m.gate.set()
    m.server.shutdown()


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:
    with serving_site(tmp_path_factory.mktemp("schedules"), model.url) as s:
        yield s


@pytest.fixture
def sched(site: Site, model: Model) -> Iterator[Schedules]:
    """No schedule, no chat, and the model held, at each test's start; no
    run outlives the test."""
    model.gate.clear()
    site.api("DELETE", "/api/sessions")
    s = Schedules(site)
    s.clear()
    yield s
    model.gate.set()
    deadline = time.monotonic() + 15
    while site.api("GET", "/api/runs") and time.monotonic() < deadline:
        time.sleep(0.1)


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        yield fresh


class Sent:
    """The requests the page sent to the schedules API, with their bodies."""

    def __init__(self, page: Any) -> None:
        self.calls: list[tuple[str, str, Any]] = []
        page.on("request", self._note)

    def _note(self, req: Any) -> None:
        if "/api/schedules" not in req.url or "/preview" in req.url:
            return
        if req.method == "GET":
            return
        body = req.post_data
        self.calls.append((req.method, req.url, json.loads(body) if body else None))

    def of(self, method: str, suffix: str = "") -> list[Any]:
        """The bodies of the ``method`` requests whose path ends ``suffix``."""
        return [
            b
            for m, u, b in self.calls
            if m == method and u.split("?")[0].endswith(suffix)
        ]


def held_once(
    page: Any, pattern: str, where: Callable[[Any], bool]
) -> Callable[[], None]:
    """Hold the first request matching ``pattern`` that ``where`` picks, let
    every other through; the returned function lets it go and waits for its
    answer to be in and heard."""
    caught: list[Any] = []

    def handle(route: Any) -> None:
        if not caught and where(route.request):
            caught.append(route)
        else:
            route.continue_()

    page.route(pattern, handle)

    def release() -> None:
        assert caught, f"nothing asked for {pattern}: the test proves nothing"
        route = caught[0]
        url = route.request.url
        with page.expect_response(lambda r: r.url == url) as answer:
            route.continue_()
        answer.value.finished()
        page.unroute(pattern)
        settle(page)

    return release


def events_open(page: Any) -> None:
    """Wait until the page hears the server's lifecycle stream."""
    page.wait_for_function("() => window.__eventsOpen === true")


def open_page(page: Any, site: Site, path: str = "") -> None:
    """The app at the Scheduled runs page (or one schedule's, ``path``)."""
    load(page, site.url + VIEW + (f"/{path}" if path else ""))


def settle(page: Any) -> None:
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => setTimeout(r, 50)))"
    )


def row(page: Any, name: str) -> Any:
    return page.locator(
        ROW, has=page.locator(".lv-sched-row-name", has_text=exact(name))
    )


def dialog(page: Any) -> Any:
    return page.locator(DIALOG)


def menu_item(page: Any, name: str) -> Any:
    return page.locator(".lv-popup-menu").get_by_role("menuitem", name=name)
