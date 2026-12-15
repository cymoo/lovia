"""Settings → Extensions in a real browser: a running extension whose page
registered a view under its own id gets Open, which leaves Settings for
that view. The list is routed (nothing is installed); the view is one a
script registers, as an extension's page script would.

Skipped without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

from typing import Any, Iterator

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
    writes_to,
)

pytestmark = pytest.mark.browser


def _row(ext: str, status: str = "running", description: str = "") -> dict[str, Any]:
    return {
        "id": ext,
        "version": "0.1.0",
        "description": description,
        "source": "gh",
        "status": status,
        "error": None,
    }


ROWS = [
    _row("notify", description="Push to ntfy, Bark or a webhook"),
    _row("no-page"),
    _row("later", "pending"),
]
FOLDER = "https://github.com/cymoo/lovia-extensions/tree/main/{}"
# GET /api/extensions/official: the catalog as the server fetched it.
CATALOG = [
    {"id": i, "source": FOLDER.format(i), "description": {"en": en, "zh": zh}}
    for i, en, zh in [
        ("todos", "To-dos on one page", "待办，集中在一页"),
        ("notify", "Phone notifications", "手机通知"),
        ("snake", "A game", "小游戏"),
    ]
]


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serve(tmp_path_factory.mktemp("settings-extensions"), config_file()) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        fresh.route("**/api/extensions", lambda r: r.fulfill(json=ROWS))
        fresh.route("**/api/extensions/official", lambda r: r.fulfill(json=CATALOG))
        fresh.route("**/api/extensions/updates", lambda r: r.fulfill(json={}))
        yield fresh


def row(page: Any, ext: str) -> Any:
    return pane(page).locator(f'.lv-ext-row[data-ext="{ext}"]')


def test_open_leaves_settings_for_the_extensions_own_view(
    page: Any, site: Site
) -> None:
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


def test_a_row_with_a_newer_release_says_so_and_updates_from_the_row(
    page: Any, site: Site
) -> None:
    rows = {"now": ROWS}
    page.route("**/api/extensions", lambda r: r.fulfill(json=rows["now"]))
    page.route(
        "**/api/extensions/updates", lambda r: r.fulfill(json={"notify": "0.2.0"})
    )

    def update(route: Any) -> None:
        updated = {**ROWS[0], "version": "0.2.0", "status": "pending"}
        rows["now"] = [updated, *ROWS[1:]]
        route.fulfill(json=updated)

    page.route("**/api/extensions/notify/update", update)
    load(page, site.url)
    open_settings(page, "Extensions")
    notify = row(page, "notify")
    expect(notify.locator(".lv-ext-newer")).to_have_text("→ 0.2.0")
    expect(row(page, "no-page").locator(".lv-ext-newer")).to_have_count(0)
    expect(row(page, "no-page").locator(".lv-ext-update")).to_have_count(0)
    notify.locator(".lv-ext-update").click()
    # Updated: the row holds that version and waits for the restart.
    expect(notify).to_have_attribute("data-status", "pending")
    expect(notify.locator(".lv-ext-newer")).to_have_count(0)
    expect(notify.locator(".lv-ext-update")).to_have_count(0)


def test_a_row_says_what_it_is_and_official_ones_install_from_their_folder(
    page: Any, site: Site
) -> None:
    asked: list[str] = []

    def resolve(route: Any) -> None:
        asked.append(route.request.post_data_json["source"])
        route.fulfill(json={"source": asked[-1]})

    page.route("**/api/extensions/resolve", resolve)
    load(page, site.url)
    open_settings(page, "Extensions")
    meta = row(page, "notify").locator(".lv-model-row-meta")
    # An official one says it as the catalog does, not as its package.
    expect(meta).to_have_text("Phone notifications")
    expect(meta).to_have_attribute("title", "gh")  # where it came from, on hover
    # Without a description, the source as before.
    expect(row(page, "no-page").locator(".lv-model-row-meta")).to_have_text("gh")

    official = pane(page).locator(".lv-ext-official [data-official]")
    # The catalog's, less what is installed (notify), in its order.
    expect(official).to_have_count(2)
    assert official.evaluate_all("rows => rows.map(r => r.dataset.official)") == [
        "todos",
        "snake",
    ]
    todos = official.first
    expect(todos).to_contain_text("To-dos on one page")
    todos.get_by_role("button", name="Install").click()
    # The same confirmation as a typed source, before anything is downloaded.
    expect(page.get_by_text(FOLDER.format("todos"))).to_be_visible()
    assert asked == [FOLDER.format("todos")]


def test_installs_wait_their_turn_and_the_rest_stays_usable(
    page: Any, site: Site
) -> None:
    page.route(
        "**/api/extensions/resolve",
        lambda r: r.fulfill(json={"source": r.request.post_data_json["source"]}),
    )
    held: list[Any] = []  # the installs the server is "running"

    def install(route: Any) -> None:
        if route.request.method != "POST":
            return route.fulfill(json=ROWS)
        held.append(route)

    page.route("**/api/extensions", install)
    load(page, site.url)
    open_settings(page, "Extensions")
    official = pane(page).locator(".lv-ext-official")

    def ask(ext: str) -> None:
        official.locator(f'[data-official="{ext}"]').get_by_role(
            "button", name="Install"
        ).click()
        confirm = page.locator("dialog.lv-custom-dialog .lv-dialog-actions")
        confirm.get_by_role("button", name="Install").click()

    ask("todos")
    ask("snake")  # while todos installs
    todos = official.locator('[data-official="todos"]')
    snake = official.locator('[data-official="snake"]')
    expect(todos.locator(".lv-ext-doing")).to_have_text("Installing…")
    expect(snake.locator(".lv-ext-doing")).to_have_text("Waiting…")
    expect(snake.locator(".lv-ext-waiting")).to_have_count(1)
    # One at a time: snake's request waits for todos' answer.
    page.wait_for_timeout(300)
    assert len(held) == 1
    # Everything else stays usable meanwhile.
    expect(row(page, "no-page").locator(".lv-ext-more")).to_be_enabled()
    expect(pane(page).locator(".lv-ext-add input")).to_be_enabled()
    expect(
        restart_note(page).get_by_role("button")
    ).to_be_disabled()  # not while pip writes

    # Snake's turn: its request goes once todos' answer is in.
    with page.expect_request(
        lambda r: r.method == "POST" and "snake" in r.url + (r.post_data or "")
    ):
        held[0].fulfill(status=201, json=_row("todos", "pending"))
    expect(snake.locator(".lv-ext-doing")).to_have_text("Installing…")
    expect(todos.locator(".lv-ext-doing")).to_have_count(0)
    assert [r.request.post_data_json["source"] for r in held] == [
        FOLDER.format("todos"),
        FOLDER.format("snake"),
    ]
    held[1].fulfill(status=201, json=_row("snake", "pending"))
    expect(snake.locator(".lv-ext-doing")).to_have_count(0)


LOADED = [_row("notify"), _row("no-page"), _row("later")]


def restart_note(page: Any) -> Any:
    return pane(page).locator(".lv-ext-restart")


def restarting(page: Any) -> None:
    expect(restart_note(page).locator("span")).to_have_text("Restarting…")
    expect(restart_note(page).get_by_role("button")).to_be_hidden()


def test_restart_now_waits_for_the_server_then_reopens_the_tab(
    page: Any, site: Site
) -> None:
    rows = {"now": ROWS}
    page.route("**/api/extensions", lambda r: r.fulfill(json=rows["now"]))
    page.route("**/api/extensions/restart", lambda r: r.fulfill(status=202, body=""))
    asked = writes_to(page, "/api/extensions/restart")
    load(page, site.url)
    open_settings(page, "Extensions")
    expect(restart_note(page)).to_contain_text("Restart lovia web to apply")

    restart_note(page).get_by_role("button", name="Restart now").click()
    # Nothing runs: no question. The old process still answers, with what waits.
    restarting(page)
    expect(pane(page).get_by_role("button", name="Add")).to_be_disabled()
    expect(row(page, "notify").get_by_label("More actions")).to_be_disabled()
    assert len(asked) == 1

    rows["now"] = LOADED  # the new one has loaded it
    # The page reloads itself, and comes back to where the click was.
    expect(row(page, "later")).to_have_attribute("data-status", "running")
    wait_ready(page)
    expect(page.get_by_role("tab", name="Extensions", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    expect(restart_note(page)).to_have_count(0)

    load(page, site.url)  # once: a later reload opens nothing
    expect(dialog(page)).to_have_count(0)


def test_a_server_that_cannot_restart_offers_no_restart_now(
    page: Any, site: Site
) -> None:
    # An app that mounts extensions in code (default_app): its owner restarts it.
    def info(route: Any) -> None:
        body = route.fetch().json()
        body["features"]["restart"] = False
        route.fulfill(json=body)

    page.route("**/api/info", info)
    page.route("**/api/extensions", lambda r: r.fulfill(json=ROWS))
    load(page, site.url)
    open_settings(page, "Extensions")
    expect(restart_note(page)).to_have_text("Restart the server to apply")
    expect(restart_note(page).get_by_role("button")).to_have_count(0)


def test_restart_asks_first_while_chats_run(page: Any, site: Site) -> None:
    def run(status: str) -> dict[str, Any]:
        return {"session_id": status, "run_id": status, "status": status}

    asked = writes_to(page, "/api/extensions/restart")
    page.route("**/api/extensions/restart", lambda r: r.fulfill(status=202, body=""))
    load(page, site.url)
    open_settings(page, "Extensions")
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
    assert asked == []

    restart_note(page).get_by_role("button", name="Restart now").click()
    ask.get_by_role("button", name="Restart now").click()
    restarting(page)
    assert len(asked) == 1


def test_a_server_that_never_comes_back_is_said(page: Any, site: Site) -> None:
    page.clock.install()
    load(page, site.url)
    open_settings(page, "Extensions")
    page.route("**/api/extensions/restart", lambda r: r.fulfill(status=202, body=""))
    restart_note(page).get_by_role("button", name="Restart now").click()
    restarting(page)
    page.route("**/api/extensions", lambda r: r.abort())
    page.clock.fast_forward(61_000)
    expect(restart_note(page)).to_contain_text("lovia web didn't come back")
    expect(restart_note(page)).to_contain_text("lovia web --no-extensions")
    expect(restart_note(page).get_by_role("button")).to_have_count(0)


def test_without_the_catalog_there_is_no_official_section(
    page: Any, site: Site
) -> None:
    page.route("**/api/extensions/official", lambda r: r.fulfill(json=[]))
    load(page, site.url)
    open_settings(page, "Extensions")
    expect(row(page, "notify")).to_be_visible()
    expect(pane(page).get_by_text("Official extensions")).to_have_count(0)


def test_a_catalog_that_comes_late_still_shows(page: Any, site: Site) -> None:
    answers = [[], CATALOG]  # the server's first fetch timed out, its next didn't
    page.route(
        "**/api/extensions/official",
        lambda r: r.fulfill(json=answers.pop(0) if answers else CATALOG),
    )
    load(page, site.url)
    open_settings(page, "Extensions")
    expect(row(page, "notify")).to_be_visible()
    expect(pane(page).locator('[data-official="todos"]')).to_be_visible(timeout=8000)


def test_a_server_running_one_from_source_offers_no_management(
    page: Any, site: Site
) -> None:
    # lovia web --dev-extension: its one row, and the catalog never fetched.
    dev = {**_row("notes"), "source": "/src/notes", "from_source": True}
    page.route("**/api/extensions", lambda r: r.fulfill(json=[dev]))
    load(page, site.url)
    open_settings(page, "Extensions")
    expect(row(page, "notes")).to_have_attribute("data-status", "running")
    expect(pane(page).locator(".lv-ext-dev")).to_contain_text("--dev-extension")
    expect(pane(page).get_by_text("From source", exact=True)).to_be_visible()
    for gone in (".lv-ext-add", ".lv-ext-official", ".lv-ext-more", ".lv-ext-restart"):
        expect(pane(page).locator(gone)).to_have_count(0)
