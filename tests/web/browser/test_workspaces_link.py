"""Linking chats from before chats had a folder, in a real browser: the
"Choose a folder" dialog from the Not linked group's "Link…", from the
composer's chip and before a message goes to such a chat; the folders where
the chat's approvals were given, suggested first; another folder typed in;
the errors; and a link made in another tab.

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
    fulfil_json,
    heading,
    no_dialog,
    serving_folders,
    stream_bodies,
    web_error,
)
from .test_models_pane import toasted
from .test_sidebar import (
    TITLE,
    Site,
    chat,
    events_open,
    group,
    open_app,
    settle,
    titles,
)

pytestmark = pytest.mark.browser
ONE = (
    "This chat predates workspaces. Pick the folder it works in — it can’t be "
    "changed later."
)


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_folders(tmp_path_factory.mktemp("ws-link")) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with fresh_page(browser, site) as fresh:
        yield fresh


def box(page: Any) -> Any:
    return page.locator("dialog[open]")


def radios(page: Any) -> Any:
    return box(page).get_by_role("radiogroup").get_by_role("radio")


def choice(page: Any, name: str) -> Any:
    """A folder to pick, by its name (the label also carries its path)."""
    named = page.get_by_text(name, exact=True)
    return box(page).locator("label").filter(has=named).get_by_role("radio")


def link_button(page: Any) -> Any:
    return box(page).get_by_role("button", name="Link", exact=True)


def error(page: Any) -> Any:
    return box(page).locator(".lv-ws-dialog-error")


def open_link(page: Any) -> None:
    group(page, "Not linked").get_by_role("button", name="Link…").click()
    expect(heading(page)).to_have_text("Choose a folder")


def associations(page: Any) -> list[dict[str, Any]]:
    """What the page asks to link, as it asks."""
    sent: list[dict[str, Any]] = []
    page.on(
        "request",
        lambda r: (
            sent.append(json.loads(r.post_data or "{}"))
            if r.url.endswith("/api/sessions/associate")
            else None
        ),
    )
    return sent


def grants(*roots: str) -> list[dict[str, Any]]:
    """Approvals as the server lists them: each under a folder."""
    return [
        {"scope": "shell", "context": json.dumps(["shell", root]), "created_at": 0}
        for root in roots
    ]


# ---- from the Not linked group -------------------------------------------------


def test_link_offers_every_listed_folder_and_another(page: Any, site: Site) -> None:
    site.chats(chat("Old chat", where=None))
    open_app(page, site)
    open_link(page)
    expect(box(page)).to_contain_text(ONE)
    expect(box(page).locator("label")).to_have_count(4)
    labels = box(page).locator("label")
    expect(labels.nth(0)).to_contain_text("ws")
    expect(labels.nth(0)).to_contain_text(site.folders["ws"])
    expect(labels.nth(1)).to_contain_text("Chats")
    expect(labels.nth(1)).to_contain_text(site.folders["general"])
    expect(labels.nth(2)).to_contain_text("other")
    expect(labels.nth(3)).to_have_text("Another folder…")
    # The first choice has focus; none is picked for the user.
    expect(radios(page).nth(0)).to_be_focused()
    for i in range(4):
        expect(radios(page).nth(i)).not_to_be_checked()
    expect(box(page).get_by_role("combobox")).to_be_hidden()


def test_link_moves_the_chat_into_the_folders_group(page: Any, site: Site) -> None:
    ids = site.chats(chat("Old chat", where=None), chat("Here", where="ws"))
    open_app(page, site)
    sent = associations(page)
    open_link(page)
    choice(page, "other").check()
    link_button(page).click()
    toasted(page, "Linked to “other”")
    no_dialog(page)
    assert sent == [{"session_ids": [ids["Old chat"]], "root": site.folders["other"]}]
    titles(group(page, "other")).to_have_text(["Old chat"])
    expect(group(page, "Not linked")).to_have_count(0)


def test_many_chats_are_linked_at_once(page: Any, site: Site) -> None:
    ids = site.chats(chat("Old one", where=None), chat("Old two", where=None))
    open_app(page, site)
    sent = associations(page)
    open_link(page)
    expect(box(page)).to_contain_text(
        "These 2 chats predate workspaces. Pick the folder they work in — it "
        "can’t be changed later."
    )
    choice(page, "ws").check()
    link_button(page).click()
    toasted(page, "Linked to “ws”")
    assert sorted(sent[0]["session_ids"]) == sorted(ids.values())
    titles(group(page, "ws")).to_have_text(["Old one", "Old two"])


def test_link_with_nothing_picked_asks_for_a_pick(page: Any, site: Site) -> None:
    site.chats(chat("Old chat", where=None))
    open_app(page, site)
    sent = associations(page)
    open_link(page)
    link_button(page).click()
    expect(error(page)).to_have_text("Pick a folder")
    # Picking one clears it.
    choice(page, "ws").check()
    expect(error(page)).to_be_hidden()
    settle(page)
    assert sent == []


def test_a_choice_is_picked_with_the_arrow_keys(page: Any, site: Site) -> None:
    site.chats(chat("Old chat", where=None))
    open_app(page, site)
    open_link(page)
    page.keyboard.press("ArrowDown")
    expect(radios(page).nth(1)).to_be_checked()
    expect(radios(page).nth(1)).to_be_focused()
    link_button(page).click()
    toasted(page, "Linked to “Chats”")
    titles(group(page, "Chats")).to_have_text(["Old chat"])


def test_cancel_and_escape_link_nothing(page: Any, site: Site) -> None:
    site.chats(chat("Old chat", where=None))
    open_app(page, site)
    sent = associations(page)
    open_link(page)
    choice(page, "other").check()
    box(page).get_by_role("button", name="Cancel").click()
    no_dialog(page)
    open_link(page)
    page.keyboard.press("Escape")
    no_dialog(page)
    expect(
        group(page, "Not linked").get_by_role("button", name="Link…")
    ).to_be_focused()
    settle(page)
    assert sent == []
    titles(group(page, "Not linked")).to_have_text(["Old chat"])


# ---- another folder ---------------------------------------------------------------


def test_another_folder_is_typed_in_with_the_folder_browser(
    page: Any, site: Site
) -> None:
    site.chats(chat("Old chat", where=None))
    open_app(page, site)
    sent = associations(page)
    open_link(page)
    choice(page, "Another folder…").check()
    field = box(page).get_by_role("combobox")
    expect(field).to_be_visible()
    expect(field).to_be_focused()
    extra = site.folders["extra"]
    with page.expect_response(
        lambda r: "/api/workspaces/dirs" in r.url and "extra" in r.url
    ):
        field.press_sequentially(extra + "/")
    options = box(page).get_by_role("option")
    expect(options).to_have_text(["..", "alpha", "beta", "empty"])
    options.filter(has_text="beta").click()
    expect(field).to_have_value(extra + "/beta/")
    page.keyboard.press("Enter")  # no row highlighted: links
    toasted(page, "Linked to “beta”")
    no_dialog(page)
    assert sent[0]["root"] == extra + "/beta/"
    # The folder linked to joins the list.
    titles(group(page, "beta")).to_have_text(["Old chat"])


def test_picking_a_listed_folder_again_hides_the_typed_one(
    page: Any, site: Site
) -> None:
    site.chats(chat("Old chat", where=None))
    open_app(page, site)
    open_link(page)
    choice(page, "Another folder…").check()
    expect(box(page).get_by_role("combobox")).to_be_visible()
    choice(page, "ws").check()
    expect(box(page).get_by_role("combobox")).to_be_hidden()


def test_another_folder_left_empty_asks_for_a_pick(page: Any, site: Site) -> None:
    site.chats(chat("Old chat", where=None))
    open_app(page, site)
    sent = associations(page)
    open_link(page)
    choice(page, "Another folder…").check()
    link_button(page).click()
    expect(error(page)).to_have_text("Pick a folder")
    settle(page)
    assert sent == []


def test_a_missing_folder_is_refused_in_the_dialog(page: Any, site: Site) -> None:
    site.chats(chat("Old chat", where=None))
    open_app(page, site)
    open_link(page)
    choice(page, "Another folder…").check()
    box(page).get_by_role("combobox").fill(site.folders["extra"] + "/nowhere")
    link_button(page).click()
    expect(error(page)).to_have_text("No such folder — check the path")
    expect(link_button(page)).to_be_enabled()
    expect(heading(page)).to_have_text("Choose a folder")
    titles(group(page, "Not linked")).to_have_text(["Old chat"])


def test_a_refused_link_shows_the_servers_words(page: Any, site: Site) -> None:
    site.chats(chat("Old chat", where=None))
    open_app(page, site)
    page.route(
        "**/api/sessions/associate",
        lambda r: fulfil_json(
            r,
            web_error(
                "run_active",
                "a run is active in this chat, in another directory",
                "stop it (or let it finish), then link the chat",
            ),
            409,
        ),
    )
    open_link(page)
    choice(page, "other").check()
    link_button(page).click()
    expect(error(page)).to_have_text(
        "a run is active in this chat, in another directory — stop it (or let it "
        "finish), then link the chat"
    )
    expect(link_button(page)).to_be_enabled()


def test_a_failed_link_puts_focus_back_on_what_was_picked(
    page: Any, site: Site
) -> None:
    site.chats(chat("Old chat", where=None))
    open_app(page, site)
    page.route(
        "**/api/sessions/associate",
        lambda r: fulfil_json(r, web_error("boom", "the disk is on fire"), 500),
    )
    open_link(page)
    choice(page, "other").check()
    link_button(page).click()  # off while it waits: focus fell from it
    expect(error(page)).to_have_text("the disk is on fire")
    expect(choice(page, "other")).to_be_focused()
    # Another folder: its field, where the path is fixed.
    choice(page, "Another folder…").check()
    field = box(page).get_by_role("combobox")
    field.fill(site.folders["extra"] + "/beta")
    link_button(page).click()
    expect(error(page)).to_have_text("the disk is on fire")
    expect(field).to_be_focused()


def test_link_waits_for_its_answer_with_the_button_off(page: Any, site: Site) -> None:
    site.chats(chat("Old chat", where=None))
    open_app(page, site)
    open_link(page)
    choice(page, "other").check()
    release = held(page, "**/api/sessions/associate")
    with page.expect_request("**/api/sessions/associate"):
        link_button(page).click()
    expect(link_button(page)).to_be_disabled()
    release()
    toasted(page, "Linked to “other”")
    no_dialog(page)
    titles(group(page, "other")).to_have_text(["Old chat"])


# ---- folders suggested by the chat's approvals ------------------------------------


def test_folders_with_approvals_come_first_marked(page: Any, site: Site) -> None:
    ids = site.chats(chat("Old chat", where=None))
    open_app(page, site)
    page.route(
        f"**/api/sessions/{ids['Old chat']}/grants",
        lambda r: fulfil_json(
            r,
            grants(
                site.folders["other"], site.folders["general"], site.folders["other"]
            ),
        ),
    )
    open_link(page)
    labels = box(page).locator("label")
    # Most approvals first; the rest as listed; none picked for the user.
    expect(labels.nth(0)).to_contain_text(
        f"other{site.folders['other']} · approvals were given here"
    )
    expect(labels.nth(1)).to_contain_text(
        f"Chats{site.folders['general']} · approvals were given here"
    )
    expect(labels.nth(2)).to_contain_text(f"ws{site.folders['ws']}")
    expect(labels.nth(2)).not_to_contain_text("approvals were given here")
    expect(labels.nth(3)).to_have_text("Another folder…")
    for i in range(4):
        expect(radios(page).nth(i)).not_to_be_checked()


def test_approvals_answered_after_a_pick_do_not_reorder(page: Any, site: Site) -> None:
    ids = site.chats(chat("Old chat", where=None))
    open_app(page, site)
    waiting: list[Any] = []
    page.route(f"**/api/sessions/{ids['Old chat']}/grants", lambda r: waiting.append(r))
    with page.expect_request(f"**/api/sessions/{ids['Old chat']}/grants"):
        open_link(page)
    choice(page, "ws").check()
    fulfil_json(waiting[0], grants(site.folders["other"]))
    settle(page)
    labels = box(page).locator("label")
    expect(labels.nth(0)).to_contain_text("ws")
    expect(choice(page, "ws")).to_be_checked()
    expect(box(page)).not_to_contain_text("approvals were given here")


def test_many_chats_are_not_suggested_folders(page: Any, site: Site) -> None:
    site.chats(chat("Old one", where=None), chat("Old two", where=None))
    open_app(page, site)
    asked: list[str] = []
    page.on("request", lambda r: asked.append(r.url) if "/grants" in r.url else None)
    open_link(page)
    settle(page)
    assert asked == []


# ---- a not-linked chat that is open -------------------------------------------------


def test_the_chip_of_a_not_linked_chat_offers_to_link_it(page: Any, site: Site) -> None:
    ids = site.chats(chat("Old chat", where=None))
    open_app(page, site, ids["Old chat"])
    expect(page.locator(TITLE)).to_have_text("Old chat")
    expect(chip(page)).to_have_text("Not linked")
    expect(chip(page)).to_have_attribute(
        "title", "This chat has no folder yet — click to pick one"
    )
    chip(page).click()
    expect(heading(page)).to_have_text("Choose a folder")
    expect(box(page)).to_contain_text(ONE)
    choice(page, "other").check()
    link_button(page).click()
    toasted(page, "Linked to “other”")
    expect(chip(page)).to_have_text("other")
    expect(chip(page)).to_have_attribute(
        "title",
        f"Workspace: {site.folders['other']}\n"
        "A chat keeps its folder — start a new chat to work elsewhere.",
    )
    titles(group(page, "other")).to_have_text(["Old chat"])


def test_a_message_to_a_not_linked_chat_asks_for_a_folder_first(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Old chat", where=None))
    open_app(page, site, ids["Old chat"])
    sent = stream_bodies(page)
    page.fill("#prompt", "Carry on")
    page.keyboard.press("Enter")
    expect(heading(page)).to_have_text("Choose a folder")
    # Backed out: nothing is sent.
    box(page).get_by_role("button", name="Cancel").click()
    no_dialog(page)
    settle(page)
    assert sent == []
    page.fill("#prompt", "Carry on")
    page.keyboard.press("Enter")
    choice(page, "other").check()
    with page.expect_request("**/api/chat/stream") as req:
        link_button(page).click()
    body = json.loads(req.value.post_data or "{}")
    assert body["session_id"] == ids["Old chat"]
    assert body["message"] == "Carry on"
    expect(chip(page)).to_have_text("other")


def test_a_link_made_in_another_tab_reaches_the_open_chat(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Old chat", where=None))
    open_app(page, site, ids["Old chat"])
    events_open(page)
    expect(chip(page)).to_have_text("Not linked")
    site.api(
        "POST",
        "/api/sessions/associate",
        {"session_ids": [ids["Old chat"]], "root": site.folders["other"]},
    )
    expect(chip(page)).to_have_text("other")
    # No dialog now before a message.
    stream_bodies(page)
    with page.expect_request("**/api/chat/stream") as req:
        page.fill("#prompt", "Carry on")
        page.keyboard.press("Enter")
    no_dialog(page)
    assert json.loads(req.value.post_data or "{}")["session_id"] == ids["Old chat"]
