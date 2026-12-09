"""The app's modal dialogs, as a user meets them: a press on the backdrop
answers "no", a press that only ends there does not, the name typed in a
prompt is sent trimmed, and the keyboard shortcuts help opens on "?", lists
its keys, and replaces itself rather than piling up.

What other files already pin is not repeated here: Tab and Shift+Tab going
round (``test_sidebar_actions.py``), Esc and Cancel on a prompt or a confirm
(``test_workspaces_groups.py``, ``test_models_pane.py``), a confirm over
Settings closing alone (``test_mcp_pane.py``, ``test_settings_memory.py``),
an empty rename (``test_sidebar_fixes.py``), the danger confirm
(``test_schedules_list.py``) and the grants dialog
(``test_approvals_card.py``).

The sidebar's server and seeding (``test_sidebar.py``); no model is ever
called. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)
from .test_sidebar import (
    EVENTS_OPEN,
    TITLE,
    Site,
    chat,
    dialog,
    open_app,
    pick,
    row,
    row_menu,
    serving_site,
    settle,
)

pytestmark = pytest.mark.browser
DIALOG = "dialog.lv-custom-dialog"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(
        tmp_path_factory.mktemp("ui-dialogs"), "http://127.0.0.1:9/v1"
    ) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        yield fresh


def writes(page: Any) -> list[tuple[str, Any]]:
    """Every PATCH and DELETE the page sends, with its body, as it sends it."""
    sent: list[tuple[str, Any]] = []

    def note(req: Any) -> None:
        if req.method in ("PATCH", "DELETE"):
            sent.append((req.method, req.post_data_json if req.post_data else None))

    page.on("request", note)
    return sent


def backdrop(page: Any) -> None:
    """A click on the backdrop: the top-left corner, far from any dialog box."""
    page.mouse.click(5, 5)


def test_a_click_on_the_backdrop_answers_no(page: Any, site: Site) -> None:
    ids = site.chats(chat("Kept as is"))
    open_app(page, site, ids["Kept as is"])
    sent = writes(page)
    # A prompt: as Cancel, nothing renamed.
    row_menu(page, "Kept as is")
    pick(page, "Rename")
    dialog(page).get_by_role("textbox").fill("Not this")
    backdrop(page)
    expect(page.locator(DIALOG)).to_have_count(0)  # closed, and gone from the page
    # A confirm: Cancel and OK (no "danger" look for a plain one); the
    # backdrop answers no, so nothing is deleted.
    row_menu(page, "Kept as is")
    pick(page, "Delete")
    buttons = dialog(page).get_by_role("button")
    expect(buttons).to_have_text(["Cancel", "OK"])
    expect(buttons.nth(1)).to_have_class(re.compile(r"\blv-btn-primary\b"))
    expect(buttons.nth(1)).not_to_have_class(re.compile(r"\blv-btn-danger\b"))
    backdrop(page)
    expect(page.locator(DIALOG)).to_have_count(0)
    settle(page)  # a rename or a delete would have been sent by now
    assert sent == []
    expect(row(page, "Kept as is")).to_be_visible()
    expect(page.locator(TITLE)).to_have_text("Kept as is")


def test_a_press_begun_in_the_field_and_let_go_on_the_backdrop_keeps_it_open(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Selecting"))
    open_app(page, site, ids["Selecting"])
    row_menu(page, "Selecting")
    pick(page, "Rename")
    field = dialog(page).get_by_role("textbox")
    expect(field).to_be_focused()
    box = field.bounding_box()
    # A text selection dragged out of the field, past the dialog's edge.
    page.mouse.move(box["x"] + box["width"] - 4, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(5, 5, steps=4)
    page.mouse.up()
    settle(page)
    expect(dialog(page)).to_be_visible()
    expect(field).to_have_value("Selecting")
    # The same point, pressed and let go there, is the backdrop: it closes.
    backdrop(page)
    expect(page.locator(DIALOG)).to_have_count(0)


def test_a_rename_sends_the_name_trimmed(page: Any, site: Site) -> None:
    ids = site.chats(chat("Before"))
    open_app(page, site, ids["Before"])
    sent = writes(page)
    row_menu(page, "Before")
    pick(page, "Rename")
    field = dialog(page).get_by_role("textbox")
    field.fill("   After   ")
    with page.expect_request(lambda r: r.method == "PATCH"):
        field.press("Enter")
    expect(page.locator(DIALOG)).to_have_count(0)
    assert sent == [("PATCH", {"title": "After"})]
    expect(page.locator(TITLE)).to_have_text("After")


def test_question_mark_opens_the_keyboard_shortcuts(page: Any, site: Site) -> None:
    site.chats()
    open_app(page, site)
    page.locator("#prompt").press("?")  # typing: a question mark, no help
    expect(page.locator("#prompt")).to_have_value("?")
    settle(page)
    expect(page.locator(DIALOG)).to_have_count(0)
    page.locator("#prompt").fill("")
    page.locator("#prompt").blur()
    page.keyboard.press("?")
    help = dialog(page)
    expect(help.get_by_role("heading")).to_have_text("Keyboard shortcuts")
    expect(help.locator("dt kbd")).to_have_text(
        [
            "Enter",
            re.compile(r"^(⌥|Alt) \+ Enter$"),
            "Shift + Enter",
            re.compile(r"^(⌘|Ctrl) \+ K$"),
            re.compile(r"^(⌘|Ctrl) \+ Shift \+ O$"),
            re.compile(r"^(⌘|Ctrl) \+ B$"),
            re.compile(r"^(⌘|Ctrl) \+ P$"),
            "Esc",
            "?",
        ]
    )
    expect(help.locator("dd")).to_have_text(
        [
            "Send message (steers a running chat)",
            "Send when the run is done",
            "New line",
            "Search chats",
            "New chat",
            "Collapse / show the sidebar",
            "Go to file",
            "Close panels and dialogs",
            "This help",
        ]
    )
    close = help.get_by_role("button", name="Close")
    expect(close).to_be_focused()
    # Asked again while open, it replaces itself: one dialog, not two.
    page.keyboard.press("?")
    expect(page.locator(DIALOG)).to_have_count(1)
    expect(dialog(page)).to_have_count(1)
    dialog(page).get_by_role("button", name="Close").click()
    expect(page.locator(DIALOG)).to_have_count(0)
    page.keyboard.press("?")
    expect(dialog(page).get_by_role("heading")).to_have_text("Keyboard shortcuts")
    page.keyboard.press("Escape")
    expect(page.locator(DIALOG)).to_have_count(0)
