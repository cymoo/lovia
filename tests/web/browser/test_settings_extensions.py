"""Settings → Extensions in a real browser, against a stand-in for
``/api/extensions`` (:class:`Server`: nothing is installed) on a real
``lovia web``. A view is one a script registers, as an extension's page
script would.

Skipped without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

from typing import Any, Iterator
from urllib.parse import urlsplit

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
)
from ._settings_site import (
    Site,
    at,
    config_file,
    dialog,
    open_settings,
    pane,
    serve,
    settings_page,
    wait_ready,
)

pytestmark = pytest.mark.browser


def _row(
    ext: str, status: str = "running", *, enabled: bool = True, **over: Any
) -> dict[str, Any]:
    return {
        "id": ext,
        "version": "0.1.0",
        "description": "",
        "source": "gh",
        "status": status,
        "enabled": enabled,
        "restart": status == "pending",
        "error": None,
        "needs_setup": False,
        "from_source": False,
        **over,
    }


CATALOG = [
    {
        "id": i,
        "source": f"lovia-{i}",
        "name": {"en": name},
        "description": {"en": line},
        "homepage": {"en": f"https://example.com/{i}"},
    }
    for i, name, line in [
        ("todos", "To-dos", "Every chat's, on one page"),
        ("notify", "Notifications", "On your phone"),
        ("snake", "Snake", "A game"),
    ]
]


class Server:
    """``/api/extensions`` as the page sees it: ``rows`` and ``job`` are what
    it holds now, ``asked`` every request that writes, as ``"POST /path"``."""

    def __init__(self, page: Any) -> None:
        self.rows = [
            _row("notify", description="Push to ntfy, Bark or a webhook"),
            _row("no-page"),
        ]
        self.boot = "one"
        self.job: dict[str, Any] | None = None
        self.official: list[Any] = CATALOG
        self.latest: dict[str, str] = {}
        self.asked: list[str] = []
        self.down = False
        page.route(
            lambda url: urlsplit(url).path.startswith("/api/extensions"), self._answer
        )

    def end(self, state: str = "done", code: str | None = None, message: str = ""):
        """The job under way ends."""
        assert self.job is not None
        self.job = {**self.job, "state": state, "code": code, "message": message}

    def _begin(self, action: str, target: str) -> dict[str, Any]:
        self.job = {
            "id": self.job["id"] + 1 if self.job else 1,
            "action": action,
            "target": target,
            "state": "running",
            "code": None,
            "message": "",
        }
        return self.job

    def _answer(self, route: Any) -> None:
        if self.down:
            return route.abort()
        request = route.request
        path = urlsplit(request.url).path.removeprefix("/api/extensions")
        body = request.post_data_json or {}
        if request.method != "GET" and path != "/resolve":
            self.asked.append(f"{request.method} {path}")
        if request.method == "GET":
            listing = {"boot": self.boot, "job": self.job, "extensions": self.rows}
            online = {"/official": self.official, "/updates": self.latest}
            return route.fulfill(json=online.get(path, listing))
        if path == "/resolve":
            return route.fulfill(json={"source": body["source"]})
        if path == "/restart":
            return route.fulfill(status=202, body="")
        if path == "/cancel":
            self.end("cancelled")
            return route.fulfill(status=204, body="")
        if path in ("", "/") or path.endswith("/update"):
            job = (
                self._begin("update", path.split("/")[1])
                if path.endswith("/update")
                else self._begin("install", body["source"])
            )
            return route.fulfill(status=202, json=job)
        # enable, disable, restore, or DELETE: the row as it now is.
        _, ext, *verb = path.split("/")
        change: dict[str, Any] = {
            "enable": {"status": "running", "enabled": True, "restart": False},
            "disable": {"status": "pending", "enabled": False, "restart": True},
            "restore": {"status": "running", "restart": False},
        }.get(verb[0] if verb else "", {"status": "removed", "restart": True})
        self.rows = [{**r, **change} if r["id"] == ext else r for r in self.rows]
        route.fulfill(json=next(r for r in self.rows if r["id"] == ext))


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serve(tmp_path_factory.mktemp("settings-extensions"), config_file()) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        yield fresh


@pytest.fixture
def server(page: Any) -> Server:
    return Server(page)


def opened(page: Any, site: Site) -> None:
    load(page, site.url)
    open_settings(page, "Extensions")


def row(page: Any, ext: str) -> Any:
    return pane(page).locator(f'.lv-ext-row[data-ext="{ext}"]')


def offered(page: Any, ext: str) -> Any:
    return pane(page).locator(f'.lv-ext-official [data-official="{ext}"]')


def install(page: Any, ext: str) -> None:
    offered(page, ext).get_by_role("button", name="Install").click()
    agree(page)


def install_from(page: Any, source: str) -> None:
    pane(page).locator(".lv-ext-add input").fill(source)
    pane(page).locator(".lv-ext-add button").click()
    agree(page)


def agree(page: Any) -> None:
    ask = page.locator("dialog.lv-custom-dialog").filter(has_text="Install extension?")
    ask.get_by_role("button", name="Install").click()


def restart_note(page: Any) -> Any:
    return pane(page).locator(".lv-ext-restart")


def restarting(page: Any) -> None:
    expect(restart_note(page).locator("span")).to_have_text("Restarting…")
    expect(restart_note(page).get_by_role("button")).to_be_hidden()


def tag(page: Any) -> Any:
    return page.locator(".lv-ext-tag")


# ------------------------------------------------------------------ the rows -


def test_open_leaves_settings_for_the_extensions_own_view(
    page: Any, site: Site, server: Server
) -> None:
    server.rows.append(_row("later", "pending"))
    load(page, site.url)
    page.evaluate(
        """() => {
          for (const id of ['notify', 'later']) {
            lovia.registerView(id, {
              title: id,
              render(el) { el.textContent = 'page of ' + id; },
            });
          }
        }"""
    )
    open_settings(page, "Extensions")
    expect(row(page, "notify").get_by_role("button", name="Open")).to_be_visible()
    # No view of its id; not running yet: no Open.
    expect(row(page, "no-page").get_by_role("button", name="Open")).to_have_count(0)
    expect(row(page, "later").get_by_role("button", name="Open")).to_have_count(0)

    row(page, "notify").get_by_role("button", name="Open").click()
    expect(dialog(page)).to_be_hidden()
    expect(page.get_by_text("page of notify")).to_be_visible()
    assert "view=notify" in page.url


def test_one_to_set_up_says_so_until_its_page_has_done_it(
    page: Any, site: Site, server: Server
) -> None:
    server.rows = [
        _row("notify", needs_setup=True),
        _row("no-page", needs_setup=True),
    ]
    load(page, site.url)
    page.evaluate(
        """() => {
          lovia.registerView('notify', {
            title: 'notify',
            render(el) { el.textContent = 'its page'; },
          });
        }"""
    )
    open_settings(page, "Extensions")
    notify = row(page, "notify")
    expect(notify.locator(".lv-badge")).to_have_text("needs setup")
    # Without a page of its own there is nowhere to send the user.
    expect(row(page, "no-page").locator(".lv-badge")).to_have_text("needs setup")
    expect(row(page, "no-page").locator(".lv-ext-open")).to_have_count(0)
    notify.get_by_role("button", name="Set up").click()
    expect(page.get_by_text("its page")).to_be_visible()

    server.rows[0] = _row("notify")  # done there
    open_settings(page, "Extensions")
    expect(notify.get_by_role("button", name="Open")).to_be_visible()
    expect(notify.locator(".lv-badge")).to_have_count(0)


def test_an_official_one_links_to_where_to_read_more(
    page: Any, site: Site, server: Server
) -> None:
    server.official = [*CATALOG[:2], {**CATALOG[2], "homepage": {}}]
    page.context.route("https://example.com/**", lambda r: r.fulfill(body="read me"))
    opened(page, site)
    link = offered(page, "todos").get_by_role("link")
    expect(link).to_have_accessible_name("Learn more about To-dos")
    with page.expect_popup() as popup:
        link.click()
    popup.value.wait_for_url("https://example.com/todos")
    expect(offered(page, "snake").get_by_role("link")).to_have_count(0)

    # Installed, its menu has it; one not in the catalog has no such item.
    row(page, "notify").get_by_label("More actions").click()
    with page.expect_popup() as popup:
        page.get_by_role("menuitem", name="Learn more").click()
    popup.value.wait_for_url("https://example.com/notify")
    row(page, "no-page").get_by_label("More actions").click()
    expect(page.get_by_role("menuitem", name="Remove")).to_be_visible()
    expect(page.get_by_role("menuitem", name="Learn more")).to_have_count(0)


def test_a_row_says_what_it_is_and_what_is_not_installed_is_offered(
    page: Any, site: Site, server: Server
) -> None:
    opened(page, site)
    # An official one in the catalog's words, not its package's.
    name = row(page, "notify").locator(".lv-model-row-name")
    expect(name).to_contain_text("Notifications")
    meta = row(page, "notify").locator(".lv-model-row-meta")
    expect(meta).to_have_text("On your phone")
    expect(meta).to_have_attribute("title", "gh")  # where it came from, on hover
    expect(row(page, "no-page").locator(".lv-model-row-meta")).to_have_text("gh")
    rows = pane(page).locator(".lv-ext-official [data-official]")
    expect(rows).to_have_count(2)
    assert rows.evaluate_all("rows => rows.map(r => r.dataset.official)") == [
        "todos",
        "snake",
    ]


def test_turning_one_off_and_on_again(page: Any, site: Site, server: Server) -> None:
    opened(page, site)
    switch = row(page, "notify").get_by_role("switch")
    expect(switch).to_have_attribute("aria-checked", "true")
    expect(restart_note(page)).to_have_count(0)
    switch.click()
    expect(switch).to_have_attribute("aria-checked", "false")
    expect(row(page, "notify")).to_contain_text("restart to apply")
    expect(restart_note(page)).to_be_visible()
    switch.click()
    expect(switch).to_have_attribute("aria-checked", "true")
    expect(restart_note(page)).to_have_count(0)  # as it was: nothing waits
    assert server.asked == ["POST /notify/disable", "POST /notify/enable"]


def test_a_removal_can_be_undone_until_the_restart(
    page: Any, site: Site, server: Server
) -> None:
    opened(page, site)
    row(page, "notify").get_by_label("More actions").click()
    page.get_by_role("menuitem", name="Remove").click()
    # No question first: the row says what becomes of it, and offers it back.
    expect(row(page, "notify")).to_contain_text("Deleted with its data")
    expect(row(page, "notify").get_by_role("switch")).to_have_count(0)
    expect(restart_note(page)).to_be_visible()
    row(page, "notify").get_by_role("button", name="Undo").click()
    expect(row(page, "notify")).to_have_attribute("data-status", "running")
    expect(restart_note(page)).to_have_count(0)
    assert server.asked == ["DELETE /notify", "POST /notify/restore"]


def test_one_that_failed_to_load_says_why_in_full_and_retries(
    page: Any, site: Site, server: Server
) -> None:
    why = "load: RuntimeError: " + "a long reason that must not be cut " * 5
    server.rows = [_row("broken", "error", error=why.strip())]
    opened(page, site)
    reason = row(page, "broken").locator(".lv-ext-reason")
    expect(reason).to_have_text(why.strip())
    assert reason.evaluate("el => el.scrollWidth <= el.clientWidth")
    # Nothing waits, so only another process is the restarted one.
    expect(restart_note(page)).to_have_count(0)
    row(page, "broken").get_by_role("button", name="Restart to retry").click()
    restarting(page)
    page.wait_for_timeout(1200)  # the old process, still answering
    restarting(page)
    server.rows, server.boot = [_row("broken")], "two"
    expect(row(page, "broken")).to_have_attribute("data-status", "running")


def test_the_controls_fit_a_phone(page: Any, site: Site, server: Server) -> None:
    server.latest = {"notify": "0.2.0"}
    server.rows[0]["needs_setup"] = True
    opened(page, site)
    page.set_viewport_size({"width": 390, "height": 844})
    notify = row(page, "notify")
    expect(notify.locator(".lv-ext-update")).to_be_visible()
    name = notify.locator(".lv-ext-newer").bounding_box()
    update = notify.locator(".lv-ext-update").bounding_box()
    box = notify.bounding_box()
    assert update["y"] >= name["y"] + name["height"], "Update covers the version"
    assert update["x"] >= box["x"]
    assert notify.evaluate("el => el.scrollWidth <= el.clientWidth")


# --------------------------------------------------------- install and update -


def test_a_newer_release_is_updated_to_from_the_row(
    page: Any, site: Site, server: Server
) -> None:
    server.latest = {"notify": "0.2.0"}
    opened(page, site)
    notify = row(page, "notify")
    expect(notify.locator(".lv-ext-newer")).to_have_text("→ 0.2.0")
    expect(row(page, "no-page").locator(".lv-ext-update")).to_have_count(0)
    notify.locator(".lv-ext-update").click()
    expect(notify.locator(".lv-ext-doing")).to_have_text("Updating…")
    server.rows[0] = _row("notify", "pending", version="0.2.0")
    server.end()
    expect(notify).to_have_attribute("data-status", "pending")
    expect(notify.locator(".lv-ext-newer")).to_have_count(0)
    expect(notify.locator(".lv-ext-update")).to_have_count(0)


def test_installs_wait_their_turn_and_any_can_be_cancelled(
    page: Any, site: Site, server: Server
) -> None:
    opened(page, site)
    install(page, "todos")
    install(page, "snake")  # while todos installs
    source = "git+https://git.example.com/team/ext.git"
    install_from(page, source)
    typed = pane(page).locator(f'[data-source="{source}"]')
    expect(offered(page, "todos").locator(".lv-ext-doing")).to_have_text("Installing…")
    for waiting in (offered(page, "snake"), typed):
        expect(waiting.locator(".lv-ext-doing")).to_have_text("Waiting…")
    expect(typed).to_be_in_viewport()
    assert server.asked == ["POST "]  # one at a time
    # Everything else stays usable meanwhile; the restart waits.
    expect(row(page, "no-page").get_by_role("switch")).to_be_enabled()
    row(page, "no-page").get_by_role("switch").click()
    expect(restart_note(page).get_by_role("button")).to_be_disabled()

    # One that waits just goes; the one that runs is stopped, and the next begins.
    offered(page, "snake").get_by_role("button", name="Cancel").click()
    expect(offered(page, "snake").get_by_role("button", name="Install")).to_be_visible()
    assert "POST /cancel" not in server.asked
    offered(page, "todos").get_by_role("button", name="Cancel").click()
    expect(offered(page, "todos").get_by_role("button", name="Install")).to_be_visible()
    expect(typed.locator(".lv-ext-doing")).to_have_text("Installing…")
    assert server.job is not None and server.job["target"] == source
    expect(pane(page).locator(".lv-ext-why")).to_have_count(0)  # no failure


def test_an_install_goes_on_through_a_reload_and_a_closed_settings(
    page: Any, site: Site, server: Server
) -> None:
    opened(page, site)
    install(page, "todos")
    expect(offered(page, "todos").locator(".lv-ext-doing")).to_be_visible()
    opened(page, site)
    expect(offered(page, "todos").locator(".lv-ext-doing")).to_have_text("Installing…")
    page.keyboard.press("Escape")
    expect(dialog(page)).to_have_count(0)
    server.rows.append(_row("todos", "pending"))
    server.end()
    expect(page.locator(".lv-toast")).to_contain_text("Extension installed")
    # What waits is said beside Settings too, and is one click away.
    tag(page).click()
    expect(row(page, "todos")).to_have_attribute("data-status", "pending")


def test_a_failure_stays_on_its_row_until_retried_or_dismissed(
    page: Any, site: Site, server: Server
) -> None:
    opened(page, site)
    install(page, "snake")
    expect(offered(page, "snake").locator(".lv-ext-doing")).to_be_visible()
    server.end("failed", "network", "the install failed:\nfatal: unable to access")
    why = offered(page, "snake").locator(".lv-ext-why")
    expect(why).to_contain_text("Couldn't reach the source")
    expect(why.locator("pre")).to_be_hidden()
    why.get_by_text("Details").click()
    expect(why.locator("pre")).to_contain_text("fatal: unable to access")
    # Agreed to already: Retry asks nothing again.
    offered(page, "snake").get_by_role("button", name="Retry").click()
    expect(offered(page, "snake").locator(".lv-ext-doing")).to_be_visible()
    expect(why).to_have_count(0)

    # With Settings closed it is said, and leads to why.
    page.keyboard.press("Escape")
    server.end("failed", "auth", "the install failed:\n401")
    toast = page.locator(".lv-toast-error")
    expect(toast).to_contain_text("Couldn't install the extension")
    toast.get_by_role("button", name="Details").click()
    expect(why).to_contain_text("asks for a login")
    why.get_by_role("button", name="Dismiss").click()
    expect(why).to_have_count(0)
    expect(offered(page, "snake").get_by_role("button", name="Install")).to_be_visible()
    # The server still lists it as its last job; dismissed, it stays away.
    opened(page, site)
    expect(offered(page, "snake")).to_be_visible()
    expect(why).to_have_count(0)


def test_a_failed_update_is_retried_from_its_row(
    page: Any, site: Site, server: Server
) -> None:
    opened(page, site)
    notify = row(page, "notify")
    notify.get_by_label("More actions").click()
    page.get_by_role("menuitem", name="Update").click()
    expect(notify.locator(".lv-ext-doing")).to_have_text("Updating…")
    server.end("failed", "network", "the install failed:\nfatal: unable to access")
    expect(notify.locator(".lv-ext-why")).to_contain_text("Couldn't reach the source")
    notify.get_by_role("button", name="Retry").click()
    expect(notify.locator(".lv-ext-doing")).to_have_text("Updating…")
    assert server.asked == ["POST /notify/update"] * 2


# ---------------------------------------------------------------- the restart -


def test_restart_now_waits_for_the_server_then_reopens_the_tab(
    page: Any, site: Site, server: Server
) -> None:
    server.rows.append(_row("later", "pending"))
    opened(page, site)
    expect(restart_note(page)).to_contain_text("Restart lovia web to apply")
    expect(tag(page)).to_have_count(1)

    restart_note(page).get_by_role("button", name="Restart now").click()
    # Nothing runs: no question. The old process still answers.
    restarting(page)
    expect(pane(page).locator(".lv-ext-add button")).to_be_disabled()
    expect(row(page, "notify").get_by_label("More actions")).to_be_disabled()
    expect(row(page, "notify").get_by_role("switch")).to_be_disabled()
    assert server.asked == ["POST /restart"]

    server.rows[-1], server.boot = _row("later"), "two"
    # The page reloads itself, and comes back to where the click was.
    expect(row(page, "later")).to_have_attribute("data-status", "running")
    wait_ready(page)
    expect(page.get_by_role("tab", name="Extensions", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    expect(restart_note(page)).to_have_count(0)
    expect(tag(page)).to_have_count(0)

    load(page, site.url)  # once: a later reload opens nothing
    expect(dialog(page)).to_have_count(0)


def test_a_server_that_cannot_restart_offers_no_restart_now(
    page: Any, site: Site, server: Server
) -> None:
    # An app that mounts extensions in code (default_app): its owner restarts it.
    def info(route: Any) -> None:
        body = route.fetch().json()
        body["features"]["restart"] = False
        route.fulfill(json=body)

    page.route("**/api/info", info)
    server.rows = [_row("later", "pending"), _row("broken", "error", error="boom")]
    opened(page, site)
    expect(restart_note(page)).to_have_text("Restart the server to apply")
    expect(restart_note(page).get_by_role("button")).to_have_count(0)
    expect(row(page, "broken").locator(".lv-ext-retry")).to_have_count(0)


def test_restart_asks_first_while_chats_run(
    page: Any, site: Site, server: Server
) -> None:
    def run(status: str) -> dict[str, Any]:
        return {"session_id": status, "run_id": status, "status": status}

    server.rows.append(_row("later", "pending"))
    opened(page, site)
    # One suspended on a card is not cut short: it is not counted.
    page.route(
        at("/api/runs"), lambda r: r.fulfill(json=[run("running"), run("waiting")])
    )
    restart_note(page).get_by_role("button", name="Restart now").click()
    ask = page.locator("dialog[open]").filter(
        has_text="Restart now? Running chats will"
    )
    ask.get_by_role("button", name="Cancel").click()
    expect(restart_note(page).get_by_role("button", name="Restart now")).to_be_enabled()
    assert server.asked == []

    restart_note(page).get_by_role("button", name="Restart now").click()
    ask.get_by_role("button", name="Restart now").click()
    restarting(page)
    assert server.asked == ["POST /restart"]


def test_a_server_that_never_comes_back_is_said(
    page: Any, site: Site, server: Server
) -> None:
    server.rows.append(_row("later", "pending"))
    page.clock.install()
    opened(page, site)
    restart_note(page).get_by_role("button", name="Restart now").click()
    restarting(page)
    server.down = True
    page.clock.fast_forward(61_000)
    expect(restart_note(page)).to_contain_text("lovia web didn't come back")
    expect(restart_note(page)).to_contain_text("lovia web --no-extensions")
    expect(restart_note(page).get_by_role("button")).to_have_count(0)


# ------------------------------------------------- the catalog, and no manager -


def test_without_the_catalog_there_is_no_official_section(
    page: Any, site: Site, server: Server
) -> None:
    server.official = []
    opened(page, site)
    expect(row(page, "notify")).to_be_visible()
    expect(pane(page).get_by_text("Official extensions")).to_have_count(0)


def test_a_catalog_that_comes_late_still_shows(
    page: Any, site: Site, server: Server
) -> None:
    server.official = []  # the server's first fetch timed out, its next didn't
    opened(page, site)
    expect(row(page, "notify")).to_be_visible()
    server.official = CATALOG
    expect(offered(page, "todos")).to_be_visible(timeout=8000)


def test_a_server_running_one_from_source_offers_no_management(
    page: Any, site: Site, server: Server
) -> None:
    # lovia web --dev-extension: its one row, and the catalog never fetched.
    server.rows = [_row("notes", source="/src/notes", from_source=True)]
    opened(page, site)
    expect(row(page, "notes")).to_have_attribute("data-status", "running")
    expect(pane(page).locator(".lv-ext-dev")).to_contain_text("--dev-extension")
    expect(pane(page).get_by_text("From source", exact=True)).to_be_visible()
    for gone in (".lv-ext-add", ".lv-ext-official", ".lv-ext-ctl button"):
        expect(pane(page).locator(gone)).to_have_count(0)
