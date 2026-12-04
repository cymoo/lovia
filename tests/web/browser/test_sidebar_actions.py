"""A chat's actions in the sidebar, in a real browser: its "⋯" menu (and the
topbar's, for the open chat), pin, rename, archive, delete, branch, export,
and the answers to those that arrive after the user moved on.

Same server and seeding as ``test_sidebar.py``; no model is ever called.
Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)
from .test_sidebar import (
    EVENTS_OPEN,
    LIST,
    TITLE,
    Site,
    active_row,
    chat,
    dialog,
    group,
    item,
    lists_in,
    open_app,
    pick,
    row,
    row_menu,
    serving_site,
    settle,
    titles,
    view_menu,
)

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    # The model is never called: no test here sends a message.
    root = tmp_path_factory.mktemp("sidebar-actions")
    with serving_site(root, "http://127.0.0.1:9/v1") as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        yield fresh


def test_the_row_menu_offers_a_chats_actions(page: Any, site: Site) -> None:
    site.chats(chat("Plain"), chat("Pinned one", pinned=True))
    open_app(page, site)
    menu = row_menu(page, "Plain")
    items = menu.get_by_role("menuitem")
    expect(items).to_have_text(
        [
            "Pin",
            "Rename",
            "Branch",
            "Archive",
            "Export as Markdown",
            "Export as HTML",
            "Export as JSON",
            "Delete",
        ]
    )
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    row_menu(page, "Pinned one")
    expect(item(page, "Unpin")).to_be_visible()


def test_a_right_click_opens_the_same_menu(page: Any, site: Site) -> None:
    site.chats(chat("Clicked"))
    open_app(page, site)
    row(page, "Clicked").click(button="right")
    expect(page.locator(".lv-popup-menu").get_by_role("menuitem")).to_have_count(8)
    expect(item(page, "Rename")).to_be_visible()


def test_pin_moves_a_chat_to_pinned_and_unpin_back(page: Any, site: Site) -> None:
    site.chats(chat("Keep me", where="other"), chat("Other", where="other"))
    open_app(page, site)
    expect(group(page, "Pinned")).to_have_count(0)
    row_menu(page, "Keep me")
    pick(page, "Pin")
    titles(group(page, "Pinned")).to_have_text(["Keep me"])
    titles(group(page, "other")).to_have_text(["Other"])
    row_menu(page, "Keep me")
    pick(page, "Unpin")
    expect(group(page, "Pinned")).to_have_count(0)
    titles(group(page, "other")).to_have_text(["Keep me", "Other"])


def test_rename_changes_the_row_and_the_header(page: Any, site: Site) -> None:
    ids = site.chats(chat("Old name"), chat("Bystander"))
    open_app(page, site, ids["Old name"])
    row_menu(page, "Old name")
    pick(page, "Rename")
    box = dialog(page)
    expect(box).to_contain_text("Rename chat:")
    field = box.get_by_role("textbox")
    expect(field).to_have_value("Old name")
    field.fill("New name")
    box.get_by_role("button", name="Save").click()
    expect(row(page, "New name")).to_be_visible()
    expect(page.locator(TITLE)).to_have_text("New name")
    assert site.api("GET", f"/api/sessions/{ids['Old name']}")["title"] == "New name"


def test_a_cancelled_rename_changes_nothing(page: Any, site: Site) -> None:
    ids = site.chats(chat("Same name"))
    open_app(page, site, ids["Same name"])
    row_menu(page, "Same name")
    pick(page, "Rename")
    dialog(page).get_by_role("textbox").fill("Not this")
    dialog(page).get_by_role("button", name="Cancel").click()
    expect(dialog(page)).to_have_count(0)
    settle(page)
    expect(row(page, "Same name")).to_be_visible()
    expect(page.locator(TITLE)).to_have_text("Same name")


def test_tab_and_shift_tab_go_round_the_rename_dialog(page: Any, site: Site) -> None:
    ids = site.chats(chat("Tabbed"))
    open_app(page, site, ids["Tabbed"])
    row_menu(page, "Tabbed")
    pick(page, "Rename")
    box = dialog(page)
    field = box.get_by_role("textbox")
    save = box.get_by_role("button", name="Save")
    expect(field).to_be_focused()
    # The prompt focuses its field again on a 100 ms timer; one set later
    # fires after it, so no key below races that refocus.
    page.evaluate("new Promise((done) => setTimeout(done, 100))")
    page.keyboard.press("Shift+Tab")  # past the first control: round to the last
    expect(save).to_be_focused()
    page.keyboard.press("Tab")  # past the last: round to the first
    expect(field).to_be_focused()


def test_the_topbar_menu_acts_on_the_open_chat(page: Any, site: Site) -> None:
    ids = site.chats(chat("Open here"), chat("Not this"))
    open_app(page, site, ids["Open here"])
    page.locator("#chat-menu-btn").click()
    pick(page, "Rename")
    dialog(page).get_by_role("textbox").fill("Renamed on top")
    dialog(page).get_by_role("textbox").press("Enter")
    expect(row(page, "Renamed on top")).to_be_visible()
    expect(page.locator(TITLE)).to_have_text("Renamed on top")
    expect(row(page, "Not this")).to_be_visible()


def test_archive_takes_a_chat_out_and_unarchive_brings_it_back(
    page: Any, site: Site
) -> None:
    site.chats(chat("Done with it"), chat("Still busy"))
    open_app(page, site)
    row_menu(page, "Done with it")
    pick(page, "Archive")
    expect(page.locator(".lv-toast")).to_contain_text("Archived “Done with it”")
    expect(row(page, "Done with it")).to_have_count(0)
    view_menu(page, "Archived")
    titles(page.locator(LIST)).to_have_text(["Done with it"])
    row_menu(page, "Done with it")
    pick(page, "Unarchive")
    expect(page.locator(LIST)).to_have_text("No archived chats.")
    view_menu(page, "Current chats")
    titles(group(page, "ws")).to_have_text(["Done with it", "Still busy"])


def test_archiving_a_pinned_chat_unpins_it(page: Any, site: Site) -> None:
    site.chats(chat("Pinned then put away", pinned=True), chat("Stays"))
    open_app(page, site)
    row_menu(page, "Pinned then put away")
    pick(page, "Archive")
    expect(group(page, "Pinned")).to_have_count(0)
    view_menu(page, "Archived")
    row_menu(page, "Pinned then put away")
    expect(item(page, "Pin")).to_be_visible()


def test_delete_asks_by_name_and_cancel_keeps_the_chat(page: Any, site: Site) -> None:
    site.chats(chat("Precious"))
    open_app(page, site)
    deletes: list[str] = []
    page.on("request", lambda r: r.method == "DELETE" and deletes.append(r.url))
    row_menu(page, "Precious")
    pick(page, "Delete")
    expect(dialog(page)).to_contain_text('Delete "Precious"?')
    dialog(page).get_by_role("button", name="Cancel").click()
    expect(dialog(page)).to_have_count(0)
    settle(page)  # a delete would have been asked for by now
    assert deletes == []
    open_app(page, site)  # what the server kept
    expect(row(page, "Precious")).to_be_visible()


def test_deleting_the_open_chat_leaves_a_new_chat(page: Any, site: Site) -> None:
    ids = site.chats(chat("Doomed"), chat("Survivor"))
    open_app(page, site, ids["Doomed"])
    row_menu(page, "Doomed")
    pick(page, "Delete")
    dialog(page).get_by_role("button", name="OK").click()
    expect(row(page, "Doomed")).to_have_count(0)
    expect(page.locator(TITLE)).to_have_text("New chat")
    expect(active_row(page)).to_have_count(0)
    assert "session=" not in page.url
    titles(page.locator(LIST)).to_have_text(["Survivor"])


def test_deleting_another_chat_keeps_the_open_one(page: Any, site: Site) -> None:
    ids = site.chats(chat("Doomed"), chat("Open"))
    open_app(page, site, ids["Open"])
    row_menu(page, "Doomed")
    pick(page, "Delete")
    dialog(page).get_by_role("button", name="OK").click()
    expect(row(page, "Doomed")).to_have_count(0)
    expect(page.locator(TITLE)).to_have_text("Open")
    expect(active_row(page)).to_have_text("Open")


def test_branch_opens_a_copy(page: Any, site: Site) -> None:
    ids = site.chats(chat("Source"))
    open_app(page, site, ids["Source"])
    row_menu(page, "Source")
    pick(page, "Branch")
    expect(row(page, "Source")).to_have_count(2)
    expect(active_row(page)).to_have_text("Source")
    expect(
        page.locator(f"{LIST} .lv-session-item.lv-active .lv-session-branch")
    ).to_be_visible()
    expect(page).not_to_have_url(re.compile(ids["Source"]))
    expect(page.locator("#transcript")).to_contain_text("Question about Source")


def test_export_as_markdown_downloads_the_chat(page: Any, site: Site) -> None:
    site.chats(chat("Notes: week 1"))
    open_app(page, site)
    row_menu(page, "Notes: week 1")
    with page.expect_download() as download:
        pick(page, "Export as Markdown")
    assert download.value.suggested_filename == "Notes week 1.md"
    text = Path(download.value.path()).read_text()
    assert "Question about Notes: week 1" in text
    expect(page.locator(".lv-toast")).to_contain_text("Chat exported")


# ---- answers that arrive after the user moved on -----------------------------


def test_a_late_rename_does_not_retitle_the_chat_opened_since(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Renamed late"), chat("Opened since"))
    open_app(page, site, ids["Renamed late"])
    row_menu(page, "Renamed late")
    pick(page, "Rename")
    release = held(page, f"**/api/sessions/{ids['Renamed late']}")
    dialog(page).get_by_role("textbox").fill("Its new name")
    with page.expect_request(f"**/api/sessions/{ids['Renamed late']}"):
        dialog(page).get_by_role("button", name="Save").click()
    row(page, "Opened since").locator(".lv-session-main").click()
    expect(page.locator(TITLE)).to_have_text("Opened since")
    release()
    expect(row(page, "Its new name")).to_be_visible()
    expect(page.locator(TITLE)).to_have_text("Opened since")
    expect(active_row(page)).to_have_text("Opened since")


def test_a_late_delete_does_not_close_the_chat_opened_since(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Deleted late"), chat("Opened since"))
    open_app(page, site, ids["Deleted late"])
    row_menu(page, "Deleted late")
    pick(page, "Delete")
    release = held(page, f"**/api/sessions/{ids['Deleted late']}")
    with page.expect_request(f"**/api/sessions/{ids['Deleted late']}"):
        dialog(page).get_by_role("button", name="OK").click()
    row(page, "Opened since").locator(".lv-session-main").click()
    expect(page.locator(TITLE)).to_have_text("Opened since")
    release()
    expect(row(page, "Deleted late")).to_have_count(0)
    expect(page.locator(TITLE)).to_have_text("Opened since")
    expect(page.locator("#transcript")).to_contain_text("Question about Opened since")
    expect(active_row(page)).to_have_text("Opened since")
    assert f"session={ids['Opened since']}" in page.url


def test_a_late_branch_waits_in_the_list_when_the_user_moved_on(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Branched late"), chat("Opened since"))
    open_app(page, site, ids["Branched late"])
    row_menu(page, "Branched late")
    release = held(page, "**/api/sessions/*/fork")
    with page.expect_request("**/api/sessions/*/fork"):
        pick(page, "Branch")
    row(page, "Opened since").locator(".lv-session-main").click()
    expect(page.locator(TITLE)).to_have_text("Opened since")
    release()  # the fork's answer is in, and a frame drawn
    # And the list the page fetches to show the copy: only then is "stay
    # where the user went" a decision made, not one still to come.
    lists_in(page)
    expect(row(page, "Branched late")).to_have_count(2)
    expect(page.locator(TITLE)).to_have_text("Opened since")
    expect(active_row(page)).to_have_text("Opened since")
    assert f"session={ids['Opened since']}" in page.url
