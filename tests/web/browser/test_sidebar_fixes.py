"""The session sidebar in a real browser: fixes made after its move to Preact
(#657), each pinned here by a test that fails without it.

1. Deleting, pinning or archiving a chat in another tab reaches an open page
   (deleting every chat too, and a delete made while its stream was down).
2. Clearing a chat's title leaves it untitled, in every open tab.
3. Focus lost to the page after a row's action, or after "Load more", goes
   back to the row (or the one in its place, or a control always there),
   also when another tab deletes the row it is on.

Same server and seeding as ``test_sidebar.py``; no model is ever called.
Skipped without ``playwright``.
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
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
    events_open,
    group,
    item,
    lists_in,
    open_app,
    pick,
    row,
    row_menu,
    serving_site,
    titles,
    view_menu,
)

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    # The model is never called: no test here sends a message.
    root = tmp_path_factory.mktemp("sidebar-fixes")
    with serving_site(root, "http://127.0.0.1:9/v1") as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        yield fresh


def more(page: Any, title: str) -> Any:
    """A row's "⋯" button."""
    return row(page, title).locator(".lv-session-more")


def main(page: Any, title: str) -> Any:
    """A row's own button, the one that opens it."""
    return row(page, title).locator(".lv-session-main")


# ---- 1. what another tab does ------------------------------------------------


def test_a_delete_elsewhere_takes_the_row_out(page: Any, site: Site) -> None:
    ids = site.chats(chat("Doomed"), chat("Stays"))
    open_app(page, site)
    events_open(page)
    # No list can be fetched: only the delete's own event can carry the news.
    page.route("**/api/sessions?*", lambda route: route.abort())
    site.api("DELETE", f"/api/sessions/{ids['Doomed']}")
    expect(row(page, "Doomed")).to_have_count(0)
    titles(page.locator(LIST)).to_have_text(["Stays"])


def test_a_delete_elsewhere_of_the_open_chat_leaves_a_new_chat(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Open and doomed"), chat("Other"))
    open_app(page, site, ids["Open and doomed"])
    events_open(page)
    expect(page.locator(TITLE)).to_have_text("Open and doomed")
    site.api("DELETE", f"/api/sessions/{ids['Open and doomed']}")
    # As a delete from this tab leaves it: a new chat, nothing marked.
    expect(page.locator(TITLE)).to_have_text("New chat")
    expect(row(page, "Open and doomed")).to_have_count(0)
    expect(active_row(page)).to_have_count(0)
    expect(page.locator("#chat-menu-btn")).to_be_hidden()
    expect(page.locator("#transcript")).not_to_contain_text("Open and doomed")
    assert "session=" not in page.url


def test_a_pin_and_unpin_elsewhere_move_the_row(page: Any, site: Site) -> None:
    ids = site.chats(chat("Pin me"), chat("Bystander"))
    open_app(page, site, ids["Pin me"])
    events_open(page)
    expect(group(page, "Pinned")).to_have_count(0)
    site.api("PATCH", f"/api/sessions/{ids['Pin me']}", {"pinned": True})
    titles(group(page, "Pinned")).to_have_text(["Pin me"])
    titles(group(page, "ws")).to_have_text(["Bystander"])
    # The open chat's own menu reads the change too.
    page.locator("#chat-menu-btn").click()
    expect(item(page, "Unpin")).to_be_visible()
    page.keyboard.press("Escape")
    site.api("PATCH", f"/api/sessions/{ids['Pin me']}", {"pinned": False})
    expect(group(page, "Pinned")).to_have_count(0)
    titles(group(page, "ws")).to_have_text(["Pin me", "Bystander"])


def test_an_archive_elsewhere_takes_the_row_out_and_back(page: Any, site: Site) -> None:
    ids = site.chats(chat("Put away"), chat("Bystander"))
    open_app(page, site)
    events_open(page)
    site.api("PATCH", f"/api/sessions/{ids['Put away']}", {"archived": True})
    expect(row(page, "Put away")).to_have_count(0)
    titles(group(page, "ws")).to_have_text(["Bystander"])
    site.api("PATCH", f"/api/sessions/{ids['Put away']}", {"archived": False})
    titles(group(page, "ws")).to_have_text(["Put away", "Bystander"])


def test_deleting_every_chat_elsewhere_empties_the_list_and_the_open_chat(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Open one"), chat("Another"))
    open_app(page, site, ids["Open one"])
    events_open(page)
    site.api("DELETE", "/api/sessions")
    expect(page.locator(TITLE)).to_have_text("New chat")
    expect(page.locator(f"{LIST} .lv-session-item")).to_have_count(0)
    assert "session=" not in page.url


# Keeps the page's EventSources, so a test can drop and reopen the stream.
SOURCES = """(() => {
  window.__sources = [];
  const Base = window.EventSource;
  if (!Base) return;
  window.EventSource = class extends Base {
    constructor(...args) {
      super(...args);
      window.__sources.push(this);
    }
  };
})();"""


def stream_down(page: Any) -> None:
    """The lifecycle stream drops: what changes now reaches the page by no
    event (needs ``SOURCES``)."""
    page.evaluate("() => window.__sources.forEach((s) => s.close())")


def stream_back(page: Any) -> None:
    """It comes back: the page refetches what it may have missed."""
    page.evaluate(
        """() => window.__sources
            .filter((s) => s.url.includes('/api/events'))
            .forEach((s) => s.dispatchEvent(new Event('open')))"""
    )


def test_a_delete_while_the_stream_was_down_shows_once_it_is_back(
    page: Any, site: Site
) -> None:
    page.add_init_script(SOURCES)
    ids = site.chats(chat("Open and doomed"), chat("Other"))
    open_app(page, site, ids["Open and doomed"])
    events_open(page)
    stream_down(page)
    site.api("DELETE", f"/api/sessions/{ids['Open and doomed']}")
    stream_back(page)
    expect(row(page, "Open and doomed")).to_have_count(0)
    expect(page.locator(TITLE)).to_have_text("New chat")
    assert "session=" not in page.url


def test_a_title_cleared_while_the_stream_was_down_shows_in_the_header(
    page: Any, site: Site
) -> None:
    page.add_init_script(SOURCES)
    ids = site.chats(chat("Named"), chat("Other"))
    open_app(page, site, ids["Named"])
    events_open(page)
    expect(page.locator(TITLE)).to_have_text("Named")
    stream_down(page)
    site.api("PATCH", f"/api/sessions/{ids['Named']}", {"title": ""})
    stream_back(page)
    expect(row(page, "New chat")).to_be_visible()
    expect(page.locator(TITLE)).to_have_text("New chat")


def test_an_archive_while_the_stream_was_down_reaches_the_header_menu(
    page: Any, site: Site
) -> None:
    page.add_init_script(SOURCES)
    ids = site.chats(chat("Put away"), chat("Other"))
    open_app(page, site, ids["Put away"])
    events_open(page)
    stream_down(page)
    site.api("PATCH", f"/api/sessions/{ids['Put away']}", {"archived": True})
    stream_back(page)
    expect(row(page, "Put away")).to_have_count(0)
    page.locator("#chat-menu-btn").click()
    expect(item(page, "Unarchive")).to_be_visible()


def test_deleting_every_chat_elsewhere_clears_every_draft(
    page: Any, site: Site
) -> None:
    site.chats(chat("Listed"))
    open_app(page, site)
    events_open(page)
    # A draft of a chat this page doesn't list, and a new chat's.
    page.evaluate(
        """() => {
            const draft = JSON.stringify({ text: 'kept?', ts: Date.now() });
            localStorage.setItem('lovia-draft:' + 'e'.repeat(32), draft);
            localStorage.setItem('lovia-draft:new', draft);
        }"""
    )
    site.api("DELETE", "/api/sessions")
    expect(page.locator(f"{LIST} .lv-session-item")).to_have_count(0)
    drafts = page.evaluate(
        """() => Object.keys(localStorage)
            .filter((k) => k.startsWith('lovia-draft:')).sort()"""
    )
    assert drafts == ["lovia-draft:new"]


def test_the_header_menu_of_an_unlisted_chat_deleted_elsewhere_hands_focus_on(
    page: Any, site: Site
) -> None:
    # Archived: open, but not in the list of chats in use.
    ids = site.chats(chat("Put away", archived=True), chat("Listed"))
    open_app(page, site, ids["Put away"])
    events_open(page)
    expect(page.locator(TITLE)).to_have_text("Put away")
    page.locator("#chat-menu-btn").click()
    menu = page.locator(".lv-popup-menu")
    expect(item(page, "Pin")).to_be_focused()
    site.api("DELETE", f"/api/sessions/{ids['Put away']}")
    expect(menu).to_have_count(0)
    expect(page.locator(TITLE)).to_have_text("New chat")
    expect(page.locator("#prompt")).to_be_focused()


def test_a_delete_elsewhere_while_typing_leaves_no_draft_behind(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Typed in"), chat("Other"))
    sid = ids["Typed in"]
    open_app(page, site, sid)
    events_open(page)
    # Deleted within the draft's save delay (a quarter second).
    page.locator("#prompt").fill("half a thought")
    site.api("DELETE", f"/api/sessions/{sid}")
    expect(page.locator(TITLE)).to_have_text("New chat")
    draft = page.evaluate("(sid) => localStorage.getItem('lovia-draft:' + sid)", sid)
    assert draft is None


# ---- 2. clearing a title ---------------------------------------------------------


def test_clearing_a_title_leaves_the_chat_untitled_in_every_tab(
    browser: Any,  # noqa: F811  (the fixture)
    page: Any,
    site: Site,
) -> None:
    ids = site.chats(chat("Named"), chat("Bystander"))
    with new_page(browser) as other:
        other.add_init_script(EVENTS_OPEN)
        open_app(other, site)
        events_open(other)
        open_app(page, site, ids["Named"])
        row_menu(page, "Named")
        pick(page, "Rename")
        dialog(page).get_by_role("textbox").fill("")
        dialog(page).get_by_role("button", name="Save").click()
        expect(page.locator(".lv-toast")).to_have_count(0)  # no "Couldn't rename"
        expect(row(page, "New chat")).to_be_visible()
        expect(row(page, "Named")).to_have_count(0)
        expect(page.locator(TITLE)).to_have_text("New chat")
        assert site.api("GET", f"/api/sessions/{ids['Named']}")["title"] is None
        # The other tab follows.
        expect(row(other, "New chat")).to_be_visible()
        expect(row(other, "Named")).to_have_count(0)
        # And it stays so after a reload.
        open_app(page, site, ids["Named"])
        titles(group(page, "ws")).to_have_text(["New chat", "Bystander"])


# ---- 3. focus after a row's action -----------------------------------------------


def test_pin_and_unpin_from_the_row_menu_keep_focus_on_its_button(
    page: Any, site: Site
) -> None:
    site.chats(chat("Pin me"), chat("Bystander"))
    open_app(page, site)
    row_menu(page, "Pin me")
    pick(page, "Pin")
    titles(group(page, "Pinned")).to_have_text(["Pin me"])
    expect(more(page, "Pin me")).to_be_focused()
    row_menu(page, "Pin me")
    pick(page, "Unpin")
    expect(group(page, "Pinned")).to_have_count(0)
    expect(more(page, "Pin me")).to_be_focused()


def test_focus_does_not_wait_for_a_list_that_will_never_be_drawn(
    page: Any, site: Site
) -> None:
    site.chats(chat("Pin me"), chat("Bystander"))
    open_app(page, site)
    events_open(page)
    # One list request stalls; the newer ones the pin asks for pass it.
    stalled: list[Any] = []

    def hold_first(route: Any) -> None:
        if stalled:
            route.continue_()
        else:
            stalled.append(route)

    page.route("**/api/sessions?*", hold_first)
    with page.expect_request("**/api/sessions?*"):
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
    row_menu(page, "Pin me")
    pick(page, "Pin")
    titles(group(page, "Pinned")).to_have_text(["Pin me"])
    expect(more(page, "Pin me")).to_be_focused()
    stalled[0].continue_()


# Counts the page's `session_updated` events as they arrive.
UPDATED = """(() => {
  window.__updated = 0;
  const Base = window.EventSource;
  if (!Base) return;
  window.EventSource = class extends Base {
    constructor(...args) {
      super(...args);
      this.addEventListener('session_updated', () => { window.__updated += 1; });
    }
  };
})();"""


def test_focus_follows_a_list_drawn_while_the_actions_own_list_stalls(
    page: Any, site: Site
) -> None:
    page.add_init_script(UPDATED)
    ids = site.chats(chat("Pin me"), chat("Bystander"))
    open_app(page, site)
    events_open(page)
    patches: list[Any] = []
    page.route(
        f"**/api/sessions/{ids['Pin me']}",
        lambda r: patches.append(r) if r.request.method == "PATCH" else r.continue_(),
    )
    row_menu(page, "Pin me")
    with page.expect_request(lambda r: r.method == "PATCH"):
        pick(page, "Pin")
    # The pin lands; its event's refresh draws it before the answer comes.
    answer = patches[0].fetch()
    page.wait_for_function("() => window.__updated >= 1")
    lists_in(page)
    titles(group(page, "Pinned")).to_have_text(["Pin me"])
    # The pin's own list then stalls.
    stalled: list[Any] = []
    page.route("**/api/sessions?*", lambda r: stalled.append(r))
    with page.expect_request("**/api/sessions?*"):
        patches[0].fulfill(response=answer)
    expect(more(page, "Pin me")).to_be_focused()
    for r in stalled:
        r.continue_()


def test_rename_save_and_cancel_keep_focus_on_the_rows_button(
    page: Any, site: Site
) -> None:
    site.chats(chat("Old name"), chat("Bystander"))
    open_app(page, site)
    row_menu(page, "Old name")
    pick(page, "Rename")
    dialog(page).get_by_role("textbox").fill("New name")
    dialog(page).get_by_role("button", name="Save").click()
    expect(row(page, "New name")).to_be_visible()
    expect(more(page, "New name")).to_be_focused()
    row_menu(page, "New name")
    pick(page, "Rename")
    dialog(page).get_by_role("button", name="Cancel").click()
    expect(dialog(page)).to_have_count(0)
    expect(more(page, "New name")).to_be_focused()


def test_a_cancelled_delete_keeps_focus_on_the_rows_button(
    page: Any, site: Site
) -> None:
    site.chats(chat("Precious"), chat("Bystander"))
    open_app(page, site)
    row_menu(page, "Precious")
    pick(page, "Delete")
    dialog(page).get_by_role("button", name="Cancel").click()
    expect(dialog(page)).to_have_count(0)
    expect(more(page, "Precious")).to_be_focused()


def test_a_delete_moves_focus_to_the_row_in_its_place_or_the_list(
    page: Any, site: Site
) -> None:
    site.chats(chat("First"), chat("Middle"), chat("Last"))
    open_app(page, site)
    row_menu(page, "Middle")
    pick(page, "Delete")
    dialog(page).get_by_role("button", name="OK").click()
    expect(row(page, "Middle")).to_have_count(0)
    expect(main(page, "Last")).to_be_focused()
    # The last row gone: the one now last.
    row_menu(page, "Last")
    pick(page, "Delete")
    dialog(page).get_by_role("button", name="OK").click()
    expect(row(page, "Last")).to_have_count(0)
    expect(main(page, "First")).to_be_focused()
    # No row left: the first group's toggle (the list itself would draw its
    # focus ring as two lines across the sidebar).
    row_menu(page, "First")
    pick(page, "Delete")
    dialog(page).get_by_role("button", name="OK").click()
    expect(page.locator(f"{LIST} .lv-session-item")).to_have_count(0)
    expect(group(page, "ws").locator(".lv-ws-group-toggle")).to_be_focused()


def test_a_row_deleted_elsewhere_hands_its_focus_to_the_one_in_its_place(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("First"), chat("Doomed"), chat("Last"))
    open_app(page, site)
    events_open(page)
    main(page, "Doomed").focus()
    site.api("DELETE", f"/api/sessions/{ids['Doomed']}")
    expect(row(page, "Doomed")).to_have_count(0)
    expect(main(page, "Last")).to_be_focused()


def test_a_menu_of_a_chat_deleted_elsewhere_closes(page: Any, site: Site) -> None:
    ids = site.chats(chat("First"), chat("Doomed"), chat("Last"))
    open_app(page, site)
    events_open(page)
    menu = row_menu(page, "Doomed")
    expect(item(page, "Pin")).to_be_focused()
    site.api("DELETE", f"/api/sessions/{ids['Doomed']}")
    expect(menu).to_have_count(0)
    expect(main(page, "Last")).to_be_focused()
    # Another chat's menu stays open through a delete it doesn't act on.
    menu = row_menu(page, "First")
    site.api("DELETE", f"/api/sessions/{ids['Last']}")
    expect(row(page, "Last")).to_have_count(0)
    expect(menu).to_have_count(1)


def test_load_more_moves_focus_to_the_first_row_it_brought(
    page: Any, site: Site
) -> None:
    site.chats(*(chat(f"Chat {n:02d}", age=n) for n in range(55)))
    open_app(page, site)
    view_menu(page, "One list")
    rows = page.locator(f"{LIST} .lv-session-item")
    expect(rows).to_have_count(50)
    page.locator(LIST).get_by_role("button", name="Load more").click()
    expect(rows).to_have_count(55)
    expect(main(page, "Chat 50")).to_be_focused()
