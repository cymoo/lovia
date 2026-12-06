"""The composer's workspace chip in a real browser: where a new chat will
work, picking another folder (by mouse and keyboard), what it says in a chat
that already has one, the lock while a draft holds attachments, and the
folder a message is sent with.

Same server and seeding as ``test_sidebar.py`` (``_workspaces_site.py``);
no model is ever called. Skipped without ``playwright``.
"""

from __future__ import annotations

import json
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
)
from ._workspaces_site import (
    chip,
    fresh_page,
    heading,
    menu,
    menu_entries,
    serving_folders,
    stream_bodies,
)
from .test_models_pane import toasted
from .test_sidebar import (
    TITLE,
    Site,
    chat,
    group,
    open_app,
    row,
    settle,
)

pytestmark = pytest.mark.browser
NOTES = {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"hello"}


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_folders(tmp_path_factory.mktemp("ws-chip")) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with fresh_page(browser, site) as fresh:
        yield fresh


def send(page: Any, text: str) -> None:
    page.fill("#prompt", text)
    page.keyboard.press("Enter")


# ---- a new chat ---------------------------------------------------------------


def test_a_new_chat_starts_in_the_launch_folder(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    expect(chip(page)).to_have_text("ws")
    expect(chip(page)).to_have_attribute("title", f"Workspace: {site.folders['ws']}")
    expect(chip(page)).to_have_attribute("aria-haspopup", "menu")
    expect(chip(page)).to_have_attribute("aria-expanded", "false")
    expect(chip(page)).to_have_attribute("aria-disabled", "false")


def test_the_chip_menu_lists_the_folders_in_the_sidebars_order(
    page: Any, site: Site
) -> None:
    site.chats()
    site.api("POST", "/api/workspaces", {"path": site.folders["extra"] + "/beta"})
    open_app(page, site)
    names = page.locator("#sessions-list .lv-ws-group-name")
    expect(names).to_have_text(["ws", "beta", "other", "Chats"])
    chip(page).click()
    expect(chip(page)).to_have_attribute("aria-expanded", "true")
    # The launch folder first, then by latest use; the one in effect checked
    # and focused; adding one last.
    expect(menu_entries(page)).to_have_text(
        ["ws", "beta", "other", "Chats", "Add workspace…"]
    )
    choices = menu(page).get_by_role("menuitemradio")
    expect(choices).to_have_count(4)
    expect(choices.nth(0)).to_have_attribute("aria-checked", "true")
    expect(choices.nth(1)).to_have_attribute("aria-checked", "false")
    expect(choices.nth(0)).to_be_focused()
    expect(menu(page).get_by_role("menuitem", name="Add workspace…")).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu(page)).to_have_count(0)
    expect(chip(page)).to_be_focused()
    expect(chip(page)).to_have_attribute("aria-expanded", "false")


def test_picking_a_folder_moves_the_new_chat_there_and_is_kept_by_the_tab(
    page: Any, site: Site
) -> None:
    site.chats()
    open_app(page, site)
    assert page.evaluate("() => lovia.state.workspaceRoot") == site.folders["ws"]
    page.evaluate(
        "() => { window.roots = []; lovia.on('state', (s) => roots.push(s.workspaceRoot)); }"
    )
    chip(page).click()
    menu(page).get_by_role("menuitemradio", name="other").click()
    expect(menu(page)).to_have_count(0)
    expect(chip(page)).to_have_text("other")
    expect(chip(page)).to_have_attribute("title", f"Workspace: {site.folders['other']}")
    page.wait_for_function("() => roots.length > 0")
    assert page.evaluate("() => roots") == [site.folders["other"]]
    chip(page).click()
    expect(menu(page).get_by_role("menuitemradio", name="other")).to_have_attribute(
        "aria-checked", "true"
    )
    page.keyboard.press("Escape")
    # The tab remembers it; another tab starts where the server launched.
    page.reload(wait_until="domcontentloaded")
    page.evaluate("() => window.lovia.ready")
    expect(chip(page)).to_have_text("other")
    other = page.context.new_page()
    open_app(other, site)
    expect(chip(other)).to_have_text("ws")
    other.close()


def test_a_folder_is_picked_with_the_keyboard(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    chip(page).focus()
    page.keyboard.press("Enter")
    expect(menu(page).get_by_role("menuitemradio", name="ws")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(menu(page).get_by_role("menuitemradio", name="other")).to_be_focused()
    page.keyboard.press("Enter")
    expect(menu(page)).to_have_count(0)
    expect(chip(page)).to_have_text("other")


def test_a_message_from_a_new_chat_names_the_folder_picked(
    page: Any, site: Site
) -> None:
    site.chats()
    open_app(page, site)
    stream_bodies(page)
    chip(page).click()
    menu(page).get_by_role("menuitemradio", name="other").click()
    with page.expect_request("**/api/chat/stream") as req:
        send(page, "Hello there")
    body = json.loads(req.value.post_data or "{}")
    assert body["workspace_root"] == site.folders["other"]
    assert body["message"] == "Hello there"


def test_the_files_panel_of_a_new_chat_shows_the_folder_picked(
    page: Any, site: Site
) -> None:
    site.chats()
    open_app(page, site)
    page.click("#files-btn")
    page.click("#files-tab-browse")
    files = page.locator("#files-list .lv-file-row")
    expect(files.filter(has_text="notes.md")).to_have_count(1)
    chip(page).click()
    menu(page).get_by_role("menuitemradio", name="other").click()
    expect(files.filter(has_text="plan.md")).to_have_count(1)
    expect(files.filter(has_text="notes.md")).to_have_count(0)


def test_the_chip_does_nothing_while_a_new_chats_first_message_is_out(
    page: Any, site: Site
) -> None:
    site.chats()
    open_app(page, site)
    held(page, "**/api/chat/stream")  # never answered: the chat is not made
    with page.expect_request("**/api/chat/stream"):
        send(page, "Hello there")
    chip(page).click()
    settle(page)
    expect(menu(page)).to_have_count(0)
    expect(chip(page)).to_have_text("ws")


def test_add_workspace_from_the_chip_picks_the_folder_added(
    page: Any, site: Site
) -> None:
    site.chats()
    open_app(page, site)
    chip(page).click()
    menu(page).get_by_role("menuitem", name="Add workspace…").click()
    expect(heading(page)).to_have_text("Add a workspace")
    path = page.get_by_role("combobox")
    path.fill(site.folders["extra"] + "/beta")
    page.get_by_role("button", name="Add", exact=True).click()
    toasted(page, "Added “beta”")
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(chip(page)).to_have_text("beta")
    expect(group(page, "beta")).to_be_visible()


def test_a_cancelled_add_from_the_chip_keeps_the_pick(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    chip(page).click()
    menu(page).get_by_role("menuitem", name="Add workspace…").click()
    expect(heading(page)).to_have_text("Add a workspace")
    page.get_by_role("button", name="Cancel").click()
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(chip(page)).to_have_text("ws")


def test_focus_comes_back_to_the_chip_after_its_menu(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    chip(page).click()
    menu(page).get_by_role("menuitemradio", name="other").click()
    expect(chip(page)).to_have_text("other")
    expect(chip(page)).to_be_focused()
    # The add it opened, left with Esc.
    chip(page).click()
    menu(page).get_by_role("menuitem", name="Add workspace…").click()
    expect(heading(page)).to_have_text("Add a workspace")
    page.keyboard.press("Escape")
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(chip(page)).to_be_focused()


# ---- a chat that has a folder -------------------------------------------------


def test_an_open_chat_shows_its_folder_and_offers_a_new_chat_there(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Over there", where="other"))
    open_app(page, site, ids["Over there"])
    expect(chip(page)).to_have_text("other")
    expect(chip(page)).to_have_attribute(
        "title",
        f"Workspace: {site.folders['other']}\n"
        "A chat keeps its folder — start a new chat to work elsewhere.",
    )
    chip(page).click()
    expect(menu_entries(page)).to_have_text(["New chat"])
    expect(menu(page).get_by_role("menuitem", name="New chat")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(TITLE)).to_have_text("New chat")
    assert "session=" not in page.url
    expect(chip(page)).to_have_text("other")
    expect(page.locator("#prompt")).to_be_focused()


def test_opening_a_chat_makes_its_folder_the_next_new_chats(
    page: Any, site: Site
) -> None:
    site.chats(chat("Over there", where="other"), chat("Here", where="ws"))
    open_app(page, site)
    expect(chip(page)).to_have_text("ws")
    row(page, "Over there").click()
    expect(page.locator(TITLE)).to_have_text("Over there")
    expect(chip(page)).to_have_text("other")
    page.get_by_role("button", name="New chat", exact=True).first.click()
    expect(page.locator(TITLE)).to_have_text("New chat")
    expect(chip(page)).to_have_text("other")


def test_a_chat_whose_folder_left_the_list_still_names_it(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Lost folder", where="gone"))
    open_app(page, site, ids["Lost folder"])
    expect(page.locator(TITLE)).to_have_text("Lost folder")
    expect(chip(page)).to_have_text("gone")
    chip(page).click()
    expect(menu_entries(page)).to_have_text(["New chat"])
    page.keyboard.press("Escape")
    expect(chip(page)).to_be_focused()
    # A folder no longer offered is not where the next new chat starts.
    page.get_by_role("button", name="New chat", exact=True).first.click()
    expect(page.locator(TITLE)).to_have_text("New chat")
    expect(chip(page)).to_have_text("ws")


# ---- the lock while the draft holds files -------------------------------------


LOCKED = "The draft has attachments — remove them to change the folder"


def attach_from_files(page: Any, path: str) -> None:
    """Attach a file of the draft's folder from the Files panel."""
    page.click("#files-btn")
    page.click("#files-tab-browse")
    page.locator(f'#files-list .lv-file-row[data-path="{path}"]').click(button="right")
    menu(page).get_by_role("menuitem", name="Attach to chat").click()
    expect(page.locator("#attach-tray")).to_contain_text(path)


def test_a_draft_holding_a_folders_file_keeps_that_folder(
    page: Any, site: Site
) -> None:
    site.chats()
    open_app(page, site)
    attach_from_files(page, "notes.md")
    expect(chip(page)).to_have_attribute("aria-disabled", "true")
    expect(chip(page)).to_have_attribute("title", LOCKED)
    chip(page).click(force=True)  # playwright won't click aria-disabled unforced
    toasted(page, LOCKED)
    expect(menu(page)).to_have_count(0)
    expect(chip(page)).to_have_text("ws")
    page.locator("#attach-tray").get_by_role("button", name="Remove attachment").click()
    expect(chip(page)).to_have_attribute("aria-disabled", "false")
    expect(chip(page)).to_have_attribute("title", f"Workspace: {site.folders['ws']}")
    chip(page).click()
    expect(menu(page).get_by_role("menuitemradio")).to_have_count(3)


def test_an_uploaded_file_does_not_lock_the_folder(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    with page.expect_file_chooser() as chooser:
        page.click("#attach")
    chooser.value.set_files([NOTES])
    expect(page.locator("#attach-tray .lv-attach-chip")).to_have_count(1)
    expect(chip(page)).to_have_attribute("aria-disabled", "false")
    chip(page).click()
    menu(page).get_by_role("menuitemradio", name="other").click()
    expect(chip(page)).to_have_text("other")
    expect(page.locator("#attach-tray .lv-attach-chip")).to_have_count(1)
