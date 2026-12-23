"""The "Add a workspace" dialog in a real browser: its folder browser (typing,
clicking, the keyboard, the way up), adding a folder and what goes wrong,
answers that arrive late, and the tabs for a folder on another machine (an
SSH host, a container), whose answers are made up here — no host is ever
reached.

Same server and seeding as ``test_sidebar.py`` (``_workspaces_site.py``);
no model is ever called. Skipped without ``playwright``.
"""

from __future__ import annotations

import contextlib
import json
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, urlsplit

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
)
from ._workspaces_site import (
    chip,
    fresh_page,
    fulfil_json,
    heading,
    no_dialog,
    serving_folders,
    web_error,
)
from .test_models_pane import toasted
from .test_sidebar import LIST, Site, group, open_app, settle

pytestmark = pytest.mark.browser
UNREACHABLE = web_error(
    "workspace_unreachable",
    "ssh: connect to host box port 22: Connection refused",
    "check the host",
)


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_folders(tmp_path_factory.mktemp("ws-add")) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with fresh_page(browser, site) as fresh:
        yield fresh


def opener(page: Any) -> Any:
    """The sidebar's "Add workspace…" button, beside its view menu."""
    return page.locator('[data-part="sessions-label"]').get_by_role(
        "button", name="Add workspace…"
    )


def open_add(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    opener(page).click()
    expect(heading(page)).to_have_text("Add a workspace")
    expect(path_field(page)).to_be_focused()


def box(page: Any) -> Any:
    return page.locator("dialog[open]")


def path_field(page: Any) -> Any:
    return box(page).get_by_role("combobox")


def options(page: Any) -> Any:
    return box(page).get_by_role("listbox").get_by_role("option")


def listbox(page: Any) -> Any:
    return box(page).get_by_role("listbox")


def tab(page: Any, name: str) -> Any:
    return box(page).get_by_role("tablist", name="Where").get_by_role("tab", name=name)


def add_button(page: Any) -> Any:
    return box(page).get_by_role("button", name="Add", exact=True)


def error(page: Any) -> Any:
    return box(page).locator(".lv-ws-dialog-error")


def adds(page: Any) -> list[str]:
    """The paths the page asks to add, as it asks."""
    sent: list[str] = []
    page.on(
        "request",
        lambda r: (
            sent.append(json.loads(r.post_data or "{}").get("path"))
            if r.method == "POST" and urlsplit(r.url).path == "/api/workspaces"
            else None
        ),
    )
    return sent


def lists(text: str) -> Callable[[Any], bool]:
    """Whether a request or response is the listing of ``text``."""

    def match(r: Any) -> bool:
        url = urlsplit(r.url)
        return url.path == "/api/workspaces/dirs" and parse_qs(url.query).get(
            "path"
        ) == [text]

    return match


def type_path(page: Any, text: str) -> None:
    """Type ``text`` in place of what's in the field and wait for its
    listing to be drawn."""
    path_field(page).fill("")
    with page.expect_response(lists(text)):
        path_field(page).press_sequentially(text)
    settle(page)


# ---- the dialog -----------------------------------------------------------------


def test_the_dialog_opens_on_this_computer_with_the_path_focused(
    page: Any, site: Site
) -> None:
    # Nothing typed: the home directory's folders are asked for.
    with page.expect_request("**/api/workspaces/dirs*") as asked:
        open_add(page, site)
    assert parse_qs(urlsplit(asked.value.url).query)["path"] == ["~/"]
    expect(box(page)).to_contain_text(
        "Chats in this folder read its AGENTS.md and the skills in .agents/skills."
    )
    expect(tab(page, "Local")).to_have_attribute("aria-selected", "true")
    expect(tab(page, "SSH")).to_have_attribute("aria-selected", "false")
    expect(tab(page, "Container")).to_have_attribute("aria-selected", "false")
    field = path_field(page)
    expect(field).to_be_focused()
    expect(field).to_have_value("")
    expect(field).to_have_attribute("placeholder", "/path/to/project or ~/project")
    expect(field).to_have_attribute("aria-expanded", "true")
    expect(box(page).get_by_role("button", name="Cancel")).to_be_visible()
    expect(add_button(page)).to_be_enabled()


def test_cancel_and_escape_add_nothing(page: Any, site: Site) -> None:
    sent = adds(page)
    open_add(page, site)
    path_field(page).fill(site.folders["extra"] + "/beta")
    box(page).get_by_role("button", name="Cancel").click()
    no_dialog(page)
    expect(opener(page)).to_be_focused()
    opener(page).click()
    path_field(page).fill(site.folders["extra"] + "/beta")
    page.keyboard.press("Escape")
    no_dialog(page)
    expect(opener(page)).to_be_focused()
    settle(page)
    assert sent == []
    expect(group(page, "beta")).to_have_count(0)


# ---- the folder browser -----------------------------------------------------------


def test_a_typed_folder_lists_its_folders_with_the_way_up_first(
    page: Any, site: Site
) -> None:
    open_add(page, site)
    type_path(page, site.folders["extra"] + "/")
    expect(options(page)).to_have_text(["..", "alpha", "beta", "empty"])
    expect(options(page).nth(1)).to_have_attribute(
        "title", site.folders["extra"] + "/alpha"
    )
    for i in range(4):
        expect(options(page).nth(i)).to_have_attribute("aria-selected", "false")


def test_a_partial_name_narrows_the_list(page: Any, site: Site) -> None:
    open_add(page, site)
    type_path(page, site.folders["extra"] + "/b")
    expect(options(page)).to_have_text(["..", "beta"])


def test_a_click_steps_into_a_folder_and_the_way_up_steps_out(
    page: Any, site: Site
) -> None:
    open_add(page, site)
    extra = site.folders["extra"]
    type_path(page, extra + "/")
    options(page).filter(has_text="alpha").click()
    expect(path_field(page)).to_have_value(extra + "/alpha/")
    expect(path_field(page)).to_be_focused()
    expect(options(page)).to_have_text(["..", "inner"])
    options(page).filter(has_text="..").click()
    expect(path_field(page)).to_have_value(extra + "/")
    expect(options(page)).to_have_text(["..", "alpha", "beta", "empty"])


def test_a_folder_with_no_folders_says_so(page: Any, site: Site) -> None:
    open_add(page, site)
    type_path(page, site.folders["extra"] + "/empty/")
    expect(options(page)).to_have_text([".."])
    expect(listbox(page)).to_contain_text("No folders in here")


def test_arrows_move_the_highlight_and_enter_steps_in(page: Any, site: Site) -> None:
    open_add(page, site)
    extra = site.folders["extra"]
    type_path(page, extra + "/")
    page.keyboard.press("ArrowDown")
    expect(options(page).nth(0)).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    expect(options(page).nth(2)).to_have_attribute("aria-selected", "true")
    expect(options(page).nth(0)).to_have_attribute("aria-selected", "false")
    page.keyboard.press("ArrowUp")
    expect(options(page).nth(1)).to_have_attribute("aria-selected", "true")
    page.keyboard.press("Enter")
    expect(path_field(page)).to_have_value(extra + "/alpha/")
    expect(options(page)).to_have_text(["..", "inner"])
    no_selected = options(page).and_(page.locator("[aria-selected=true]"))
    expect(no_selected).to_have_count(0)


def test_arrows_wrap_around_the_list(page: Any, site: Site) -> None:
    open_add(page, site)
    type_path(page, site.folders["extra"] + "/")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowUp")
    expect(options(page).nth(3)).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowDown")
    expect(options(page).nth(0)).to_have_attribute("aria-selected", "true")


def test_tab_completes_the_first_folder_or_the_highlighted_one(
    page: Any, site: Site
) -> None:
    open_add(page, site)
    extra = site.folders["extra"]
    type_path(page, extra + "/al")
    page.keyboard.press("Tab")
    expect(path_field(page)).to_have_value(extra + "/alpha/")
    expect(path_field(page)).to_be_focused()
    expect(options(page)).to_have_text(["..", "inner"])
    type_path(page, extra + "/")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")  # beta
    page.keyboard.press("Tab")
    expect(path_field(page)).to_have_value(extra + "/beta/")
    expect(path_field(page)).to_be_focused()


def test_a_highlight_is_dropped_once_the_rows_change_under_it(
    page: Any, site: Site
) -> None:
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    open_add(page, site)
    extra = site.folders["extra"]
    type_path(page, extra + "/")
    page.keyboard.press("ArrowUp")
    expect(options(page).nth(3)).to_have_attribute("aria-selected", "true")
    # The next listings never answer: the rows stay the old folders, now
    # without the way up — one row fewer than the highlight counted on.
    page.route("**/api/workspaces/dirs*", lambda route: None)
    path_field(page).press("ControlOrMeta+a")
    path_field(page).press("Backspace")
    expect(path_field(page)).to_have_value("")
    page.keyboard.press("Tab")  # no row highlighted: the first folder
    expect(path_field(page)).to_have_value(extra + "/alpha/")
    expect(path_field(page)).to_be_focused()
    assert errors == []


def test_tab_with_no_folder_to_complete_leaves_the_field(page: Any, site: Site) -> None:
    open_add(page, site)
    extra = site.folders["extra"]
    type_path(page, extra + "/zzz")
    expect(options(page)).to_have_text([".."])
    page.keyboard.press("Tab")
    expect(path_field(page)).not_to_be_focused()
    expect(path_field(page)).to_have_value(extra + "/zzz")


def test_an_older_listing_answered_late_is_not_drawn(page: Any, site: Site) -> None:
    open_add(page, site)
    extra = site.folders["extra"]
    type_path(page, extra + "/")
    # The listing for "alpha/" is held; the one for "beta/" after it isn't.
    first: list[Any] = []

    def hold_first(route: Any) -> None:
        if not first and "alpha" in route.request.url:
            first.append(route)
        else:
            route.continue_()

    page.route("**/api/workspaces/dirs*", hold_first)
    with page.expect_request(lambda r: "alpha" in r.url):
        path_field(page).fill(extra + "/alpha/")
    type_path(page, extra + "/empty/")
    expect(listbox(page)).to_contain_text("No folders in here")
    with contextlib.suppress(Exception):  # dropped by the page: nothing to answer
        first[0].continue_()
    settle(page)
    expect(options(page)).to_have_text([".."])
    expect(listbox(page)).to_contain_text("No folders in here")


# ---- adding -----------------------------------------------------------------------


def test_add_lists_the_folder_and_says_so(page: Any, site: Site) -> None:
    sent = adds(page)
    open_add(page, site)
    path = site.folders["extra"] + "/beta"
    path_field(page).fill(path)
    add_button(page).click()
    toasted(page, "Added “beta”")
    no_dialog(page)
    expect(opener(page)).to_be_focused()
    assert sent == [path]
    expect(group(page, "beta")).to_be_visible()
    expect(group(page, "beta")).to_contain_text("No chats yet")
    # Added from the sidebar: the new chat stays where it was.
    expect(chip(page)).to_have_text("ws")


def test_enter_adds_what_is_typed_when_no_row_is_highlighted(
    page: Any, site: Site
) -> None:
    sent = adds(page)
    open_add(page, site)
    extra = site.folders["extra"]
    type_path(page, extra + "/alpha/")
    page.keyboard.press("Enter")
    toasted(page, "Added “alpha”")
    no_dialog(page)
    assert sent == [extra + "/alpha/"]
    expect(group(page, "alpha")).to_be_visible()


def test_nothing_typed_adds_nothing(page: Any, site: Site) -> None:
    sent = adds(page)
    open_add(page, site)
    add_button(page).click()
    settle(page)
    expect(heading(page)).to_have_text("Add a workspace")
    expect(error(page)).to_be_hidden()
    assert sent == []


def test_a_missing_folder_is_refused_in_the_dialog(page: Any, site: Site) -> None:
    open_add(page, site)
    path = site.folders["extra"] + "/nowhere"
    path_field(page).fill(path)
    add_button(page).click()
    expect(error(page)).to_have_text("No such folder — check the path")
    expect(add_button(page)).to_be_enabled()
    expect(heading(page)).to_have_text("Add a workspace")
    # Typing again clears it.
    path_field(page).fill(path + "2")
    expect(error(page)).to_be_hidden()


def test_a_relative_path_is_refused_with_how_to_write_one(
    page: Any, site: Site
) -> None:
    open_add(page, site)
    path_field(page).fill("projects/app")
    add_button(page).click()
    expect(error(page)).to_have_text(
        "Give the full path, e.g. /home/me/project or ~/project"
    )


def test_a_folder_the_server_refuses_says_why(page: Any, site: Site) -> None:
    open_add(page, site)
    page.route(
        "**/api/workspaces",
        lambda route: (
            fulfil_json(
                route,
                web_error(
                    "workspace_not_allowed",
                    "not allowed",
                    "only under /srv may be opened",
                ),
                403,
            )
            if route.request.method == "POST"
            else route.continue_()
        ),
    )
    path_field(page).fill(site.folders["extra"] + "/beta")
    add_button(page).click()
    expect(error(page)).to_have_text(
        "This server doesn’t allow working in that folder: only under /srv may be opened"
    )


def test_any_other_failure_shows_the_servers_words(page: Any, site: Site) -> None:
    open_add(page, site)
    page.route(
        "**/api/workspaces",
        lambda route: (
            fulfil_json(route, web_error("boom", "the disk is on fire"), 500)
            if route.request.method == "POST"
            else route.continue_()
        ),
    )
    path_field(page).fill(site.folders["extra"] + "/beta")
    add_button(page).click()
    expect(error(page)).to_have_text("the disk is on fire")


def test_a_failed_add_puts_focus_back_in_the_field(page: Any, site: Site) -> None:
    open_add(page, site)
    answers = [
        (web_error("workspace_exists", "already listed"), 409),
        (web_error("boom", "the disk is on fire"), 500),
    ]

    def refuse(body: dict[str, Any], status: int) -> Callable[[Any], None]:
        return lambda route: (
            fulfil_json(route, body, status)
            if route.request.method == "POST"
            else route.continue_()
        )

    for body, status in answers:
        page.unroute("**/api/workspaces")
        page.route("**/api/workspaces", refuse(body, status))
        path_field(page).fill(site.folders["extra"] + "/beta")
        add_button(page).click()  # off while it waits: focus fell from it
        expect(error(page)).to_have_text(body["detail"]["message"])
        expect(path_field(page)).to_be_focused()


def test_tab_and_shift_tab_go_round_the_dialog(page: Any, site: Site) -> None:
    open_add(page, site)
    page.keyboard.press("Shift+Tab")
    expect(tab(page, "Local")).to_be_focused()
    page.keyboard.press("Shift+Tab")  # past the first control: round to the last
    expect(add_button(page)).to_be_focused()
    page.keyboard.press("Tab")  # past the last: round to the first
    expect(tab(page, "Local")).to_be_focused()


def test_add_waits_for_its_answer_with_the_button_off(page: Any, site: Site) -> None:
    open_add(page, site)
    path_field(page).fill(site.folders["extra"] + "/beta")
    waiting: list[Any] = []
    page.route(
        "**/api/workspaces",
        lambda r: waiting.append(r) if r.request.method == "POST" else r.continue_(),
    )
    with page.expect_request(lambda r: r.method == "POST"):
        add_button(page).click()
    expect(add_button(page)).to_be_disabled()
    expect(heading(page)).to_have_text("Add a workspace")
    waiting[0].continue_()
    toasted(page, "Added “beta”")
    no_dialog(page)
    expect(group(page, "beta")).to_be_visible()


# ---- another machine ------------------------------------------------------------


def test_the_ssh_tab_asks_for_a_host_and_a_path_there(page: Any, site: Site) -> None:
    open_add(page, site)
    path_field(page).fill("/somewhere")
    tab(page, "SSH").click()
    expect(tab(page, "SSH")).to_have_attribute("aria-selected", "true")
    expect(tab(page, "Local")).to_have_attribute("aria-selected", "false")
    host = box(page).get_by_role("textbox", name="host alias, or user@host")
    expect(host).to_be_visible()
    expect(host).to_be_focused()
    expect(host).to_have_attribute("placeholder", "host alias, or user@host[:port]")
    expect(path_field(page)).to_have_value("")
    expect(box(page)).not_to_contain_text("Chats in this folder read its AGENTS.md")
    expect(
        box(page).get_by_role(
            "textbox", name="Where Docker runs: empty for this computer, or an SSH host"
        )
    ).to_be_hidden()
    tab(page, "Local").click()
    expect(host).to_be_hidden()
    expect(box(page)).to_contain_text("Chats in this folder read its AGENTS.md")


def test_the_container_tab_asks_for_a_container_and_where_docker_runs(
    page: Any, site: Site
) -> None:
    open_add(page, site)
    tab(page, "Container").click()
    name = box(page).get_by_role("textbox", name="[user@]container")
    expect(name).to_be_focused()
    docker = box(page).get_by_role(
        "textbox", name="Where Docker runs: empty for this computer, or an SSH host"
    )
    expect(docker).to_be_visible()
    expect(docker).to_have_attribute("placeholder", "this computer")
    expect(box(page)).to_contain_text("on")


def test_on_a_phone_the_dialog_and_its_fields_fit_the_screen(
    page: Any, site: Site
) -> None:
    page.set_viewport_size({"width": 375, "height": 740})
    site.chats()
    open_app(page, site)
    chip(page).click()  # the sidebar is folded away: the chip's menu adds too
    page.get_by_role("menu").get_by_role("menuitem", name="Add workspace…").click()
    expect(path_field(page)).to_be_focused()
    tab(page, "Container").click()
    for part in (
        box(page),
        box(page).get_by_role("textbox", name="[user@]container"),
        box(page).get_by_role(
            "textbox", name="Where Docker runs: empty for this computer, or an SSH host"
        ),
        path_field(page),
        add_button(page),
    ):
        expect(part).to_be_in_viewport(ratio=1)


def test_the_where_tabs_move_with_the_arrow_keys(page: Any, site: Site) -> None:
    open_add(page, site)
    expect(tab(page, "Local")).to_have_attribute("tabindex", "0")
    expect(tab(page, "SSH")).to_have_attribute("tabindex", "-1")
    tab(page, "Local").focus()
    page.keyboard.press("ArrowRight")
    expect(tab(page, "SSH")).to_be_focused()
    expect(tab(page, "SSH")).to_have_attribute("aria-selected", "true")
    expect(tab(page, "SSH")).to_have_attribute("tabindex", "0")
    # By key, focus stays on the tabs (a click moves it to the host).
    expect(
        box(page).get_by_role("textbox", name="host alias, or user@host")
    ).to_be_visible()
    page.keyboard.press("ArrowRight")
    expect(tab(page, "Container")).to_be_focused()
    page.keyboard.press("ArrowRight")
    expect(tab(page, "Local")).to_be_focused()
    expect(tab(page, "Local")).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowLeft")
    expect(tab(page, "Container")).to_be_focused()
    expect(tab(page, "Container")).to_have_attribute("aria-selected", "true")


def test_a_remote_add_without_a_host_says_what_is_missing(
    page: Any, site: Site
) -> None:
    sent = adds(page)
    open_add(page, site)
    tab(page, "SSH").click()
    path_field(page).fill("/srv/app")
    add_button(page).click()
    expect(error(page)).to_have_text("Name the host first")
    host = box(page).get_by_role("textbox", name="host alias, or user@host")
    host.fill("my box")
    host.press("Tab")
    path_field(page).fill("/srv/app")
    add_button(page).click()
    expect(error(page)).to_have_text(
        "Host and container names can’t contain spaces or /, or start with -"
    )
    tab(page, "Container").click()
    expect(error(page)).to_be_hidden()
    path_field(page).fill("/srv/app")
    add_button(page).click()
    expect(error(page)).to_have_text("Name the container first")
    settle(page)
    assert sent == []


def test_a_remote_path_must_be_absolute(page: Any, site: Site) -> None:
    sent = adds(page)
    open_add(page, site)
    tab(page, "SSH").click()
    box(page).get_by_role("textbox", name="host alias, or user@host").fill("box")
    path_field(page).fill("srv/app")
    add_button(page).click()
    expect(error(page)).to_have_text(
        "Give the full path, e.g. /home/me/project or ~/project"
    )
    settle(page)
    assert sent == []


def answer_dirs(page: Any, answer: Callable[[Any], None]) -> list[dict[str, Any]]:
    """Answer the listings asked of a host with ``answer``; local ones go
    to the server. Returns their queries, as asked."""
    asked: list[dict[str, Any]] = []

    def route(r: Any) -> None:
        query = parse_qs(urlsplit(r.request.url).query)
        if "host" not in query:
            r.continue_()
            return
        asked.append(query)
        answer(r)

    page.route("**/api/workspaces/dirs*", route)
    return asked


def test_a_hosts_folders_are_listed_from_that_host(page: Any, site: Site) -> None:
    open_add(page, site)
    asked = answer_dirs(page, lambda r: fulfil_json(r, ["/srv/app", "/srv/data"]))
    tab(page, "SSH").click()
    host = box(page).get_by_role("textbox", name="host alias, or user@host")
    host.fill("dev@box")
    host.press("Tab")  # a change: the host is named
    expect(path_field(page)).to_be_focused()
    expect(path_field(page)).to_have_attribute(
        "placeholder", "/path/to/project or ~/project"
    )
    with page.expect_request(lambda r: "host=" in r.url):
        path_field(page).press_sequentially("/srv/")
    expect(options(page)).to_have_text(["..", "app", "data"])
    assert asked[-1]["host"] == ["ssh://dev@box"]
    assert asked[-1]["path"] == ["/srv/"]


def test_a_containers_folders_on_another_hosts_docker(page: Any, site: Site) -> None:
    open_add(page, site)
    asked = answer_dirs(page, lambda r: fulfil_json(r, ["/app"]))
    tab(page, "Container").click()
    box(page).get_by_role("textbox", name="[user@]container").fill("api")
    docker = box(page).get_by_role(
        "textbox", name="Where Docker runs: empty for this computer, or an SSH host"
    )
    docker.fill("box")
    docker.press("Tab")
    with page.expect_request(lambda r: "host=" in r.url):
        path_field(page).press_sequentially("/")
    expect(options(page)).to_have_text(["app"])
    assert asked[-1]["host"] == ["docker+ssh://box/api"]


def test_a_host_is_connecting_then_says_why_it_cant_be_reached(
    page: Any, site: Site
) -> None:
    open_add(page, site)
    waiting: list[Any] = []
    answer_dirs(page, waiting.append)
    tab(page, "SSH").click()
    host = box(page).get_by_role("textbox", name="host alias, or user@host")
    host.fill("box")
    with page.expect_request(lambda r: "host=" in r.url):
        host.press("Tab")
    expect(listbox(page)).to_contain_text("Connecting…")
    for route in waiting:  # the page may have asked again, dropping the first
        with contextlib.suppress(Exception):
            fulfil_json(route, UNREACHABLE, 502)
    expect(listbox(page)).to_contain_text(
        "Can’t connect: ssh: connect to host box port 22: Connection refused"
    )
    expect(listbox(page)).to_contain_text(
        "Check: SSH logs in without a password (a key or ssh-agent), and the host "
        "has python3 3.10+."
    )
    expect(listbox(page)).not_to_contain_text("check the host")
    expect(listbox(page)).not_to_contain_text("No folders in here")


def test_a_remote_add_says_connecting_then_lists_the_folder(
    page: Any, site: Site
) -> None:
    sent = adds(page)
    open_add(page, site)
    answer_dirs(page, lambda r: fulfil_json(r, []))
    tab(page, "SSH").click()
    host = box(page).get_by_role("textbox", name="host alias, or user@host")
    host.fill("box")
    host.press("Tab")
    path_field(page).fill("/srv/app")
    waiting: list[Any] = []
    page.route(
        "**/api/workspaces",
        lambda r: waiting.append(r) if r.request.method == "POST" else r.continue_(),
    )
    with page.expect_request(lambda r: r.method == "POST"):
        add_button(page).click()
    expect(add_button(page)).to_have_count(0)  # it says "Connecting…" now
    connecting = box(page).get_by_role("button", name="Connecting…")
    expect(connecting).to_be_disabled()
    assert sent == ["ssh://box/srv/app"]
    item = {
        "id": "x",
        "root": "ssh://box/srv/app",
        "name": "app",
        "host": "box",
        "kind": "added",
        "last_used_at": 0,
    }
    fulfil_json(waiting[0], item)
    toasted(page, "Added “app”")
    no_dialog(page)


def test_a_remote_add_to_an_unreachable_host_says_so_in_the_list(
    page: Any, site: Site
) -> None:
    open_add(page, site)
    answer_dirs(page, lambda r: fulfil_json(r, []))
    tab(page, "SSH").click()
    host = box(page).get_by_role("textbox", name="host alias, or user@host")
    host.fill("box")
    host.press("Tab")
    path_field(page).fill("/srv/app")
    page.route(
        "**/api/workspaces",
        lambda r: (
            fulfil_json(r, UNREACHABLE, 502)
            if r.request.method == "POST"
            else r.continue_()
        ),
    )
    add_button(page).click()
    expect(listbox(page)).to_contain_text("Can’t connect: ssh: connect to host box")
    expect(error(page)).to_be_hidden()
    expect(add_button(page)).to_be_enabled()
    expect(heading(page)).to_have_text("Add a workspace")
    expect(page.locator(LIST)).not_to_contain_text("app")
