"""A folder group's menu in the sidebar, in a real browser: what it offers
for each kind of folder, renaming, copying the path, showing the folder on
the desktop, removing it from the list, and the errors of each.

Grouping, folding and paging the groups are in ``test_sidebar.py``. Same
server and seeding (``_workspaces_site.py``); no model is ever called.
Skipped without ``playwright``.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator
from urllib.parse import parse_qs, urlsplit

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
)
from ._workspaces_site import (
    chip,
    fresh_page,
    fulfil_json,
    menu,
    menu_entries,
    no_dialog,
    serving_folders,
    web_error,
)
from .test_models_pane import error_toasts, toasted
from .test_sidebar import (
    LIST,
    Site,
    chat,
    dialog,
    group,
    open_app,
    row,
    settle,
    titles,
)

pytestmark = pytest.mark.browser
# Where the desktop shows a folder: the word depends on the system.
REVEAL = re.compile(r"^(Show in Finder|Show in Explorer|Open in file manager)$")


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_folders(tmp_path_factory.mktemp("ws-groups")) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with fresh_page(browser, site) as fresh:
        yield fresh


def head(page: Any, name: str) -> Any:
    """A group's heading (its rows have "⋯" buttons of their own)."""
    return group(page, name).locator(".lv-ws-group-head")


def more(page: Any, name: str) -> Any:
    """A folder group's "⋯" button."""
    return head(page, name).get_by_role("button", name="More actions")


def group_menu(page: Any, name: str) -> Any:
    more(page, name).click()
    return menu(page)


def names(page: Any) -> Any:
    return expect(page.locator(f"{LIST} .lv-ws-group-name"))


# ---- what the menu offers ---------------------------------------------------


def test_an_added_folders_menu_offers_rename_copy_show_and_remove(
    page: Any, site: Site
) -> None:
    site.chats(chat("In other", where="other"))
    open_app(page, site)
    expect(more(page, "other")).to_have_attribute("aria-haspopup", "menu")
    expect(more(page, "other")).to_have_attribute("aria-expanded", "false")
    group_menu(page, "other")
    expect(more(page, "other")).to_have_attribute("aria-expanded", "true")
    entries = menu_entries(page)
    expect(entries).to_have_count(4)
    expect(entries.nth(0)).to_have_text("Rename")
    expect(entries.nth(1)).to_have_text("Copy path")
    expect(entries.nth(2)).to_have_text(REVEAL)
    expect(entries.nth(3)).to_have_text("Remove from list")
    expect(menu(page).get_by_role("separator")).to_have_count(1)
    expect(entries.nth(0)).to_be_focused()
    page.keyboard.press("Escape")
    expect(menu(page)).to_have_count(0)
    expect(more(page, "other")).to_be_focused()
    expect(more(page, "other")).to_have_attribute("aria-expanded", "false")


def test_the_launch_folder_cannot_be_removed_and_chats_cannot_be_renamed(
    page: Any, site: Site
) -> None:
    site.chats()
    open_app(page, site)
    group_menu(page, "ws")
    entries = menu_entries(page)
    expect(entries).to_have_count(3)
    expect(entries.nth(0)).to_have_text("Rename")
    expect(entries.nth(1)).to_have_text("Copy path")
    expect(entries.nth(2)).to_have_text(REVEAL)
    page.keyboard.press("Escape")
    group_menu(page, "Chats")
    expect(entries).to_have_count(2)
    expect(entries.nth(0)).to_have_text("Copy path")
    expect(entries.nth(1)).to_have_text(REVEAL)


def test_pinned_and_not_linked_have_no_folder_menu(page: Any, site: Site) -> None:
    site.chats(chat("Kept", pinned=True), chat("Old", where=None))
    open_app(page, site)
    expect(more(page, "Pinned")).to_have_count(0)
    expect(more(page, "Not linked")).to_have_count(0)
    head(page, "Not linked").click(button="right")
    settle(page)
    expect(menu(page)).to_have_count(0)


def test_a_right_click_on_a_folders_heading_opens_its_menu(
    page: Any, site: Site
) -> None:
    site.chats()
    open_app(page, site)
    head(page, "other").click(button="right")
    expect(menu_entries(page).nth(0)).to_have_text("Rename")
    expect(menu_entries(page).last).to_have_text("Remove from list")


def test_the_menu_works_from_the_keyboard(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    more(page, "other").focus()
    page.keyboard.press("Enter")
    entries = menu_entries(page)
    expect(entries.nth(0)).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(entries.nth(1)).to_be_focused()
    page.keyboard.press("End")
    expect(entries.nth(3)).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(entries.nth(0)).to_be_focused()
    page.keyboard.press("Enter")
    expect(dialog(page)).to_contain_text("Display name")


def test_a_groups_new_chat_leaves_the_typing_to_the_composer(
    page: Any, site: Site
) -> None:
    site.chats(chat("Here", where="ws"))
    open_app(page, site)
    new_chat = head(page, "other").get_by_role("button", name="New chat in “other”")
    expect(new_chat).to_have_attribute("title", "New chat in “other”")
    new_chat.click()
    expect(chip(page)).to_have_text("other")
    expect(page.locator("#prompt")).to_be_focused()


# ---- rename ---------------------------------------------------------------------


def test_rename_gives_a_folder_a_display_name_everywhere(page: Any, site: Site) -> None:
    ids = site.chats(chat("In other", where="other"))
    open_app(page, site, ids["In other"])
    expect(chip(page)).to_have_text("other")
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Rename").click()
    box = dialog(page)
    expect(box).to_contain_text(
        "Display name (the sidebar’s name for it — the folder isn’t touched; "
        "empty restores the folder’s own):"
    )
    field = box.get_by_role("textbox")
    expect(field).to_have_value("other")
    expect(field).to_be_focused()
    field.fill("Client work")
    with page.expect_request(
        lambda r: r.method == "PATCH" and r.url.endswith("/api/workspaces")
    ) as req:
        field.press("Enter")
    assert json.loads(req.value.post_data or "{}") == {
        "root": site.folders["other"],
        "name": "Client work",
    }
    no_dialog(page)
    titles(group(page, "Client work")).to_have_text(["In other"])
    expect(group(page, "other")).to_have_count(0)
    expect(chip(page)).to_have_text("Client work")
    expect(row(page, "In other")).to_be_visible()


def test_an_empty_name_brings_back_the_folders_own(page: Any, site: Site) -> None:
    site.api(
        "PATCH", "/api/workspaces", {"root": site.folders["other"], "name": "Alias"}
    )
    site.chats()
    open_app(page, site)
    group_menu(page, "Alias")
    menu(page).get_by_role("menuitem", name="Rename").click()
    field = dialog(page).get_by_role("textbox")
    expect(field).to_have_value("Alias")
    field.fill("")
    dialog(page).get_by_role("button", name="Save").click()
    expect(group(page, "other")).to_be_visible()
    expect(group(page, "Alias")).to_have_count(0)


def test_the_launch_folder_can_be_renamed(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    group_menu(page, "ws")
    menu(page).get_by_role("menuitem", name="Rename").click()
    dialog(page).get_by_role("textbox").fill("Home base")
    dialog(page).get_by_role("button", name="Save").click()
    names(page).to_have_text(["Home base", "other", "Chats"])
    expect(chip(page)).to_have_text("Home base")


def test_a_cancelled_or_unchanged_rename_sends_nothing(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    patches: list[str] = []
    page.on("request", lambda r: patches.append(r.url) if r.method == "PATCH" else None)
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Rename").click()
    dialog(page).get_by_role("textbox").fill("Never saved")
    dialog(page).get_by_role("button", name="Cancel").click()
    no_dialog(page)
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Rename").click()
    dialog(page).get_by_role("textbox").press("Escape")
    no_dialog(page)
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Rename").click()
    dialog(page).get_by_role("button", name="Save").click()  # the same name
    no_dialog(page)
    settle(page)
    assert patches == []
    names(page).to_have_text(["ws", "other", "Chats"])


def test_a_failed_rename_says_why_and_keeps_the_name(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    page.route(
        "**/api/workspaces",
        lambda route: (
            fulfil_json(route, web_error("workspace_not_found", "no such entry"), 404)
            if route.request.method == "PATCH"
            else route.continue_()
        ),
    )
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Rename").click()
    dialog(page).get_by_role("textbox").fill("Nope")
    dialog(page).get_by_role("button", name="Save").click()
    toasted(page, "no such entry", error=True)
    names(page).to_have_text(["ws", "other", "Chats"])


def test_a_rename_answered_late_shows_once_it_lands(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Rename").click()
    dialog(page).get_by_role("textbox").fill("Later name")
    release = held(page, "**/api/workspaces")
    with page.expect_request(lambda r: r.method == "PATCH"):
        dialog(page).get_by_role("button", name="Save").click()
    no_dialog(page)
    names(page).to_have_text(["ws", "other", "Chats"])
    release()
    names(page).to_have_text(["ws", "Later name", "Chats"])


# ---- copy path, show on the desktop -------------------------------------------


def test_copy_path_puts_the_folders_path_on_the_clipboard(
    page: Any, site: Site
) -> None:
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    site.chats()
    open_app(page, site)
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Copy path").click()
    toasted(page, "Path copied")
    assert (
        page.evaluate("() => navigator.clipboard.readText()") == site.folders["other"]
    )
    group_menu(page, "Chats")
    menu(page).get_by_role("menuitem", name="Copy path").click()
    page.wait_for_function(
        "(path) => navigator.clipboard.readText().then((t) => t === path)",
        arg=site.folders["general"],
    )


def test_show_on_the_desktop_asks_for_the_folder(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    # Answered here: nothing opens on the machine running the tests.
    page.route("**/api/workspace/reveal*", lambda route: fulfil_json(route, {}))
    group_menu(page, "other")
    with page.expect_request("**/api/workspace/reveal*") as asked:
        menu_entries(page).filter(has_text=REVEAL).click()
    expect(menu(page)).to_have_count(0)
    req = asked.value
    assert req.method == "POST"
    assert json.loads(req.post_data or "{}") == {"path": "."}
    assert parse_qs(urlsplit(req.url).query)["root"] == [site.folders["other"]]
    settle(page)
    assert error_toasts(page) == []


def test_a_failed_show_on_the_desktop_says_why(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    page.route(
        "**/api/workspace/reveal*",
        lambda route: fulfil_json(
            route, web_error("desktop_failed", "no file manager"), 500
        ),
    )
    group_menu(page, "other")
    menu_entries(page).filter(has_text=REVEAL).click()
    toasted(page, "no file manager", error=True)


# ---- remove -------------------------------------------------------------------


def test_remove_asks_first_and_cancel_keeps_the_folder(page: Any, site: Site) -> None:
    site.chats(chat("In other", where="other"))
    open_app(page, site)
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Remove from list").click()
    expect(dialog(page)).to_contain_text(
        "Remove “other” from the list? Its files and chats are kept — the chats "
        "just leave the sidebar until you add the folder again."
    )
    dialog(page).get_by_role("button", name="Cancel").click()
    no_dialog(page)
    names(page).to_have_text(["ws", "other", "Chats"])
    titles(group(page, "other")).to_have_text(["In other"])


def test_remove_takes_the_folder_and_its_chats_out_of_the_sidebar(
    page: Any, site: Site
) -> None:
    site.chats(chat("In other", where="other"), chat("Here", where="ws"))
    open_app(page, site)
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Remove from list").click()
    with page.expect_request(
        lambda r: r.method == "DELETE" and "/api/workspaces/" in r.url
    ):
        dialog(page).get_by_role("button", name="OK").click()
    names(page).to_have_text(["ws", "Chats"])
    expect(row(page, "In other")).to_have_count(0)
    # Gone from the chip's choices too.
    chip(page).click()
    expect(menu(page).get_by_role("menuitemradio")).to_have_text(["ws", "Chats"])
    page.keyboard.press("Escape")
    # The chat is still there: the filter finds it.
    search = page.get_by_role("searchbox", name="Filter chats")
    search.fill("In other")
    search.press("Enter")
    titles(page.locator(LIST)).to_have_text(["In other"])


# ---- where focus goes after an action -------------------------------------------


def test_focus_comes_back_to_the_folders_menu_button_after_rename(
    page: Any, site: Site
) -> None:
    site.chats()
    open_app(page, site)

    def rename(name: str, how: str) -> None:
        group_menu(page, name)
        menu(page).get_by_role("menuitem", name="Rename").click()
        field = dialog(page).get_by_role("textbox")
        expect(field).to_be_focused()
        if how == "cancel":
            dialog(page).get_by_role("button", name="Cancel").click()
        else:
            field.fill(how)
            field.press("Enter")
        no_dialog(page)

    rename("other", "cancel")
    expect(more(page, "other")).to_be_focused()
    rename("other", "Client work")
    names(page).to_have_text(["ws", "Client work", "Chats"])
    expect(more(page, "Client work")).to_be_focused()
    page.route(
        "**/api/workspaces",
        lambda route: (
            fulfil_json(route, web_error("workspace_not_found", "no such entry"), 404)
            if route.request.method == "PATCH"
            else route.continue_()
        ),
    )
    rename("Client work", "Nope")
    toasted(page, "no such entry", error=True)
    expect(more(page, "Client work")).to_be_focused()


def test_focus_comes_back_to_the_folders_menu_button_after_copy_path(
    page: Any, site: Site
) -> None:
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    site.chats()
    open_app(page, site)
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Copy path").click()
    toasted(page, "Path copied")
    expect(more(page, "other")).to_be_focused()


def test_after_remove_focus_goes_to_the_folder_in_its_place(
    page: Any, site: Site
) -> None:
    site.chats()
    open_app(page, site)
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Remove from list").click()
    dialog(page).get_by_role("button", name="Cancel").click()
    no_dialog(page)
    expect(more(page, "other")).to_be_focused()
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Remove from list").click()
    dialog(page).get_by_role("button", name="OK").click()
    names(page).to_have_text(["ws", "Chats"])
    expect(head(page, "Chats").locator(".lv-ws-group-toggle")).to_be_focused()


def test_a_failed_remove_says_why_and_keeps_the_folder(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    page.route(
        "**/api/workspaces/*",
        lambda route: (
            fulfil_json(route, web_error("workspace_not_found", "no such entry"), 404)
            if route.request.method == "DELETE"
            else route.continue_()
        ),
    )
    group_menu(page, "other")
    menu(page).get_by_role("menuitem", name="Remove from list").click()
    dialog(page).get_by_role("button", name="OK").click()
    toasted(page, "no such entry", error=True)
    names(page).to_have_text(["ws", "other", "Chats"])
