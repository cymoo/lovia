"""The composer's attachment tray (``chat/composer/chat-attachments.js``, and the
tray's keeping in ``chat.js``): adding a file, an upload in flight and one
that fails, removing one, what a send carries and how the sent message
shows it, which chat's tray an upload answered late lands in, and a tray
kept across a reload (#697): the new chat's sends under the id its uploads
went to, a swept upload leaves it, a deleted chat's goes.

``lovia web`` on a model stub in this process (``_chat_widgets_site.py``);
its agent has a workspace, so it takes any file. Skipped without
``playwright``.
"""

from __future__ import annotations

import base64
import re
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import (
    Model,
    Site,
    chat,
    config,
    fresh_model,  # noqa: F401  (a fixture)
    idle,
    model,  # noqa: F401  (a fixture)
    open_app,
    send,
    serving_site,
    session_id,
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)

pytestmark = pytest.mark.browser
TRAY = "#attach-tray"
CHIPS = "#attach-tray .lv-attach-chip"
SENT = "#transcript .lv-turn.lv-user .lv-msg-attachments"
NOTES = {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"hello"}
# A 1x1 PNG.
DOT = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
PICTURE = {"name": "dot.png", "mimeType": "image/png", "buffer": DOT}
UPLOADS = "**/api/sessions/*/attachments*"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("attach"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def attach(page: Any, *files: dict) -> None:
    with page.expect_file_chooser() as chooser:
        page.click("#attach")
    chooser.value.set_files(list(files))


def uploads_of(page: Any) -> list:
    """The chat ids the page uploads under, as it asks."""
    seen: list = []
    page.on(
        "request",
        lambda r: (
            seen.append(re.search(r"/api/sessions/([^/]+)/attachments", r.url).group(1))
            if r.method == "POST" and "/attachments" in r.url
            else None
        ),
    )
    return seen


def test_an_added_file_waits_in_the_tray_and_can_be_removed(
    page: Any, site: Site
) -> None:
    open_app(page, site.url)
    expect(page.locator("#attach")).to_be_visible()
    expect(page.locator(TRAY)).to_be_hidden()
    expect(page.locator("#send")).to_be_disabled()
    attach(page, NOTES)
    chip = page.locator(CHIPS)
    expect(chip).to_have_count(1)
    expect(chip).not_to_have_class(re.compile(r"\blv-uploading\b"))
    expect(chip.locator(".lv-attach-name")).to_have_text("notes.txt")
    expect(chip.locator(".lv-attach-meta")).to_have_text("TXT · 5 B")
    expect(chip.locator(".lv-attach-open")).to_be_enabled()
    expect(chip.locator(".lv-attach-open")).to_have_attribute(
        "aria-label", "Open notes.txt"
    )
    expect(chip).to_have_attribute("title", "notes.txt")
    # A file alone is something to send.
    expect(page.locator("#send")).to_be_enabled()
    # It opens in a preview over the chat.
    chip.locator(".lv-attach-open").click()
    preview = page.locator('dialog.lv-file-modal[open][aria-label="notes.txt"]')
    expect(preview).to_contain_text("hello")
    preview.get_by_role("button", name="Close").click()
    expect(preview).to_have_count(0)
    chip.get_by_role("button", name="Remove attachment").click()
    expect(page.locator(CHIPS)).to_have_count(0)
    expect(page.locator(TRAY)).to_be_hidden()
    expect(page.locator("#send")).to_be_disabled()


def test_a_removed_chip_hands_the_focus_on(page: Any, site: Site) -> None:
    open_app(page, site.url)
    attach(page, NOTES, {**NOTES, "name": "more.txt"})
    chips = page.locator(CHIPS)
    expect(chips.locator(".lv-attach-name")).to_have_text(["notes.txt", "more.txt"])
    expect(chips.nth(1)).not_to_have_class(re.compile(r"\blv-uploading\b"))
    remove = chips.get_by_role("button", name="Remove attachment")
    remove.first.focus()
    page.keyboard.press("Enter")
    # To the chip that took its place…
    expect(chips.locator(".lv-attach-name")).to_have_text(["more.txt"])
    expect(remove.first).to_be_focused()
    page.keyboard.press("Enter")
    # …and with none left, to the prompt.
    expect(page.locator(TRAY)).to_be_hidden()
    expect(page.locator("#prompt")).to_be_focused()


def test_an_image_shows_as_a_thumbnail(page: Any, site: Site) -> None:
    open_app(page, site.url)
    attach(page, PICTURE)
    chip = page.locator(CHIPS)
    expect(chip).to_have_class(re.compile(r"\blv-attach-image\b"))
    thumb = chip.locator("img.lv-attach-thumb")
    expect(thumb).to_have_count(1)
    page.wait_for_function(
        "() => document.querySelector('.lv-attach-thumb')?.naturalWidth === 1"
    )
    chip.locator(".lv-attach-open").click()
    expect(page.locator("dialog.lv-lightbox[open] img")).to_be_visible()


def test_an_upload_in_flight_holds_the_send(page: Any, site: Site) -> None:
    open_app(page, site.url)
    release = held(page, UPLOADS)
    attach(page, NOTES)
    chip = page.locator(CHIPS)
    expect(chip).to_have_class(re.compile(r"\blv-uploading\b"))
    expect(chip.locator(".lv-attach-open")).to_be_disabled()
    send_btn = page.locator("#send")
    expect(send_btn).to_be_disabled()
    expect(send_btn).to_have_attribute("title", "Waiting for uploads to finish")
    page.fill("#prompt", "with the file")
    expect(send_btn).to_be_disabled()
    page.keyboard.press("Enter")  # held too
    expect(page.locator("#transcript .lv-turn.lv-user")).to_have_count(0)
    release()
    expect(chip).not_to_have_class(re.compile(r"\blv-uploading\b"))
    expect(send_btn).to_be_enabled()
    expect(send_btn).to_have_attribute("title", "Send (Enter)")


def test_a_failed_upload_leaves_the_tray_and_says_why(page: Any, site: Site) -> None:
    open_app(page, site.url)
    page.route(
        UPLOADS,
        lambda route: route.fulfill(
            status=413,
            content_type="application/json",
            body='{"detail": {"code": "too_large", "message": "file too large"}}',
        ),
    )
    attach(page, NOTES)
    toast = page.locator(".lv-toast.lv-toast-error")
    expect(toast).to_contain_text("Upload failed: notes.txt")
    expect(page.locator(CHIPS)).to_have_count(0)
    expect(page.locator(TRAY)).to_be_hidden()
    expect(page.locator("#send")).to_be_disabled()


def test_a_file_removed_while_uploading_stays_removed(page: Any, site: Site) -> None:
    open_app(page, site.url)
    release = held(page, UPLOADS)
    attach(page, NOTES)
    page.locator(CHIPS).get_by_role("button", name="Remove attachment").click()
    expect(page.locator(TRAY)).to_be_hidden()
    release()
    expect(page.locator(CHIPS)).to_have_count(0)
    expect(page.locator(TRAY)).to_be_hidden()
    expect(page.locator("#send")).to_be_disabled()


def test_a_send_carries_the_files_and_the_message_shows_them(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    owners = uploads_of(page)
    streams: list = []
    page.on(
        "request",
        lambda r: (
            streams.append(r.post_data_json) if "/api/chat/stream" in r.url else None
        ),
    )
    attach(page, NOTES, PICTURE)
    expect(page.locator(CHIPS)).to_have_count(2)
    expect(page.locator(f"{CHIPS}.lv-uploading")).to_have_count(0)
    send(page, "look at these")
    chat_id = wait_for_session(page)
    idle(page)
    # Uploaded under the id the new chat was then made with.
    assert owners == [chat_id, chat_id]
    sent = streams[0]["attachments"]
    assert [(a["name"], a["kind"]) for a in sent] == [
        ("notes.txt", "file"),
        ("dot.png", "image"),
    ]
    expect(page.locator(TRAY)).to_be_hidden()
    block = page.locator(SENT)
    expect(block.locator(".lv-msg-attach-file .lv-attach-name")).to_have_text(
        "notes.txt"
    )
    expect(block.locator(".lv-msg-attach-image img")).to_have_count(1)
    # The model was told of them.
    assert "notes.txt" in str(model.calls[0]["messages"])
    open_app(page, site.url, chat_id)  # read back from the history
    block = page.locator(SENT)
    expect(block.locator(".lv-msg-attach-file .lv-attach-name")).to_have_text(
        "notes.txt"
    )
    expect(block.locator(".lv-msg-attach-image img")).to_have_count(1)
    expect(page.locator(".lv-turn.lv-user .lv-body").first).to_have_text(
        "look at these"
    )


def test_each_chat_keeps_its_own_tray(page: Any, site: Site) -> None:
    ids = site.chats(chat("First"), chat("Second"))
    open_app(page, site.url, ids["First"])
    owners = uploads_of(page)
    attach(page, NOTES)
    expect(page.locator(CHIPS)).to_have_count(1)
    assert owners == [ids["First"]]
    page.evaluate("id => window.lovia.openSession(id)", ids["Second"])
    expect(page.locator("#chat-title")).to_have_text("Second")
    expect(page.locator(TRAY)).to_be_hidden()
    page.evaluate("() => window.lovia.newChat()")
    expect(page.locator(TRAY)).to_be_hidden()
    page.evaluate("id => window.lovia.openSession(id)", ids["First"])
    expect(page.locator(CHIPS).locator(".lv-attach-name")).to_have_text("notes.txt")


def test_an_upload_answered_after_leaving_lands_in_its_own_chats_tray(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Left"), chat("Went to"))
    open_app(page, site.url, ids["Left"])
    owners = uploads_of(page)
    release = held(page, UPLOADS)
    attach(page, NOTES)
    expect(page.locator(f"{CHIPS}.lv-uploading")).to_have_count(1)
    page.evaluate("id => window.lovia.openSession(id)", ids["Went to"])
    expect(page.locator("#chat-title")).to_have_text("Went to")
    expect(page.locator(TRAY)).to_be_hidden()
    release()
    expect(page.locator(TRAY)).to_be_hidden()
    expect(page.locator("#send")).to_be_disabled()
    assert owners == [ids["Left"]]
    page.evaluate("id => window.lovia.openSession(id)", ids["Left"])
    chip = page.locator(CHIPS)
    expect(chip.locator(".lv-attach-name")).to_have_text("notes.txt")
    expect(chip).not_to_have_class(re.compile(r"\blv-uploading\b"))
    expect(page.locator("#send")).to_be_enabled()
    assert session_id(page) == ids["Left"]


def test_a_new_chats_tray_outlives_a_reload_and_its_send_makes_that_chat(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    owners = uploads_of(page)
    attach(page, NOTES)
    expect(page.locator(f"{CHIPS}:not(.lv-uploading)")).to_have_count(1)
    # A slash command clears the text, not the tray: it is kept on its own.
    page.fill("#prompt", "typed, then cleared")
    page.fill("#prompt", "")

    open_app(page, site.url)
    chip = page.locator(CHIPS)
    expect(chip.locator(".lv-attach-name")).to_have_text("notes.txt")
    expect(chip).not_to_have_class(re.compile(r"\blv-uploading\b"))
    expect(page.locator("#send")).to_be_enabled()
    streams: list = []
    page.on(
        "request",
        lambda r: (
            streams.append(r.post_data_json) if "/api/chat/stream" in r.url else None
        ),
    )
    send(page, "after a reload")
    chat_id = wait_for_session(page)
    idle(page)
    # The chat is the one the file went to.
    assert owners == [chat_id]
    assert [a["name"] for a in streams[0]["attachments"]] == ["notes.txt"]
    expect(page.locator(f"{SENT} .lv-attach-name")).to_have_text("notes.txt")
    # Sent: neither the new chat nor this one finds it again.
    open_app(page, site.url)
    expect(page.locator(TRAY)).to_be_hidden()
    open_app(page, site.url, chat_id)
    expect(page.locator(TRAY)).to_be_hidden()


def test_a_chats_tray_outlives_a_reload(page: Any, site: Site) -> None:
    ids = site.chats(chat("Kept"))
    open_app(page, site.url, ids["Kept"])
    attach(page, NOTES)
    expect(page.locator(f"{CHIPS}:not(.lv-uploading)")).to_have_count(1)
    open_app(page, site.url, ids["Kept"])
    expect(page.locator(CHIPS).locator(".lv-attach-name")).to_have_text("notes.txt")
    page.evaluate("() => window.lovia.newChat()")
    expect(page.locator(TRAY)).to_be_hidden()
    page.evaluate("id => window.lovia.openSession(id)", ids["Kept"])
    expect(page.locator(CHIPS).locator(".lv-attach-name")).to_have_text("notes.txt")


def test_a_kept_upload_the_server_no_longer_has_leaves_the_tray(
    page: Any, site: Site
) -> None:
    open_app(page, site.url)
    attach(page, NOTES, {**NOTES, "name": "more.txt"})
    expect(page.locator(f"{CHIPS}:not(.lv-uploading)")).to_have_count(2)
    # Swept: a new chat's uploads go once a day passes unclaimed.
    page.route(
        "**/api/sessions/*/attachments/notes.txt*",
        lambda route: route.fulfill(status=404, body="{}"),
    )
    open_app(page, site.url)
    expect(page.locator(CHIPS).locator(".lv-attach-name")).to_have_text(["more.txt"])
    open_app(page, site.url)
    expect(page.locator(CHIPS).locator(".lv-attach-name")).to_have_text(["more.txt"])


def test_a_deleted_chats_tray_goes_with_it(page: Any, site: Site) -> None:
    ids = site.chats(chat("Doomed"), chat("Other"))
    open_app(page, site.url, ids["Doomed"])
    attach(page, NOTES)
    expect(page.locator(f"{CHIPS}:not(.lv-uploading)")).to_have_count(1)
    row = page.locator("#sessions-list .lv-session-item", has_text="Doomed")
    row.hover()
    row.locator(".lv-session-more").click()
    page.locator(".lv-popup-menu").get_by_role("menuitem", name="Delete").click()
    page.locator("dialog[open]").get_by_role("button", name="OK").click()
    expect(row).to_have_count(0)
    expect(page.locator(TRAY)).to_be_hidden()
    kept = page.evaluate(
        "() => Object.keys(localStorage).filter((k) => k.startsWith('lovia-tray:'))"
    )
    assert kept == []
