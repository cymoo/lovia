"""Voice input (``chat/voice/voice.js``): the microphone in the composer, a take
recorded and transcribed into the message (tap then ✓, ↑ to send too, or
hold to talk), cancelling and restoring one, a failed transcription and its
retry, what the composer's send does meanwhile, a take answered after its
chat was left, and Settings turning voice off and on.

Chromium's fake microphone (a tone) records; ``lovia web`` sends each take
to the model stub in this process (``_chat_widgets_site.py``), which says
what it heard. Skipped without ``playwright``.
"""

from __future__ import annotations

import os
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
    serving_site,
    settle,
)
from ._harness import authorized, expect, new_page, sync_api
from .test_sidebar import EVENTS_OPEN, events_open

pytestmark = pytest.mark.browser
MIC = ".lv-voice-mic"
LABEL = ".lv-voice-label"
CLOCK = ".lv-voice-clock"
DONE = ".lv-voice-done"
SEND = ".lv-voice-send"
HEARD = "Hello from the microphone"


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    """Chromium with a fake microphone, allowed without asking."""
    with sync_api.sync_playwright() as pw:
        try:
            chromium = pw.chromium.launch(
                args=[
                    "--use-fake-ui-for-media-stream",
                    "--use-fake-device-for-media-stream",
                ]
            )
        except sync_api.Error as exc:
            if os.environ.get("CI"):
                raise
            pytest.skip(f"Chromium is not installed for playwright: {exc}")
        yield authorized(chromium)
        chromium.close()


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("voice"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        yield fresh


def phase(page: Any) -> Any:
    return page.evaluate(
        "() => document.getElementById('composer').dataset.voice ?? null"
    )


def recording(page: Any) -> None:
    """Wait until the take has recorded a second (long enough to keep)."""
    expect(page.locator("#composer")).to_have_attribute("data-voice", "recording")
    expect(page.locator(CLOCK)).to_have_text("0:01", timeout=10000)


def no_take(page: Any) -> None:
    expect(page.locator("#composer")).not_to_have_attribute("data-voice", "working")
    assert phase(page) is None


def test_a_tapped_take_goes_into_the_message(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    mic = page.locator(MIC)
    expect(mic).to_be_visible()
    expect(mic).to_have_attribute(
        "aria-label", "Voice input (Ctrl+M; hold to talk, let go to finish)"
    )
    expect(page.locator(DONE)).to_be_hidden()
    mic.click()
    recording(page)
    expect(page.locator(DONE)).to_be_visible()
    expect(page.locator(DONE)).to_be_focused()
    expect(page.locator(SEND)).to_be_visible()
    expect(
        page.locator(".lv-voice-strip").get_by_role("button", name="Cancel (Esc)")
    ).to_be_visible()
    expect(page.locator(LABEL)).to_be_hidden()
    model.hearing.clear()  # the service takes its time
    page.click(DONE)
    expect(page.locator("#composer")).to_have_attribute("data-voice", "working")
    expect(page.locator(LABEL)).to_have_text("Transcribing…")
    expect(page.locator(CLOCK)).to_be_hidden()
    model.hearing.set()
    expect(page.locator("#prompt")).to_have_value(HEARD)
    no_take(page)
    assert len(model.takes) == 1 and b"RIFF" in model.takes[0]  # a WAV
    expect(page.locator("#transcript .lv-turn.lv-user")).to_have_count(0)


def test_up_arrow_sends_the_take(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    page.click(MIC)
    recording(page)
    page.click(SEND)
    expect(page.locator("#transcript .lv-turn.lv-user .lv-body")).to_have_text(HEARD)
    idle(page)
    expect(page.locator("#prompt")).to_have_value("")


def test_held_down_the_microphone_records_until_let_go(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    page.hover(MIC)
    page.mouse.down()
    recording(page)
    page.mouse.up()
    expect(page.locator("#prompt")).to_have_value(HEARD)
    no_take(page)


def test_ctrl_m_starts_and_ends_a_take(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    # The key works once the microphone is on the page: voice arrives with
    # the config, after the app's start.
    expect(page.locator(MIC)).to_be_visible()
    page.keyboard.press("Control+m")
    recording(page)
    page.keyboard.press("Control+m")
    expect(page.locator("#prompt")).to_have_value(HEARD)


def test_while_recording_the_send_key_means_done(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    page.click(MIC)
    recording(page)
    model.hearing.clear()
    page.focus("#prompt")
    page.keyboard.press("Enter")
    expect(page.locator("#composer")).to_have_attribute("data-voice", "working")
    # While it transcribes, the send key waits.
    page.keyboard.press("Enter")
    settle(page)
    expect(page.locator("#transcript .lv-turn.lv-user")).to_have_count(0)
    model.hearing.set()
    expect(page.locator("#prompt")).to_have_value(HEARD)
    expect(page.locator("#transcript .lv-turn.lv-user")).to_have_count(0)


def test_a_cancelled_take_can_be_restored(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    page.click(MIC)
    recording(page)
    page.keyboard.press("Escape")
    expect(page.locator("#composer")).to_have_attribute("data-voice", "dropped")
    expect(page.locator(LABEL)).to_have_text("Recording discarded")
    expect(
        page.locator(".lv-voice-strip").get_by_role("button", name="Cancel (Esc)")
    ).to_be_hidden()
    assert model.takes == []
    page.get_by_role("button", name="Restore").click()
    expect(page.locator("#prompt")).to_have_value(HEARD)
    no_take(page)
    assert len(model.takes) == 1


def test_a_second_escape_or_a_new_take_lets_a_discarded_one_go(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    page.click(MIC)
    recording(page)
    page.keyboard.press("Escape")
    expect(page.locator("#composer")).to_have_attribute("data-voice", "dropped")
    page.keyboard.press("Escape")
    expect(page.locator(LABEL)).to_be_hidden()
    expect(page.get_by_role("button", name="Restore")).to_be_hidden()
    assert phase(page) is None
    # Ctrl+M from a discarded take starts a new one, at the first press.
    page.keyboard.press("Control+m")
    recording(page)
    page.keyboard.press("Escape")
    expect(page.locator("#composer")).to_have_attribute("data-voice", "dropped")
    page.keyboard.press("Control+m")
    recording(page)
    page.keyboard.press("Control+m")
    expect(page.locator("#prompt")).to_have_value(HEARD)
    no_take(page)
    assert len(model.takes) == 1  # neither discarded take was sent


def test_a_failed_transcription_says_why_and_retries(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    page.route(
        "**/api/transcribe",
        lambda route: route.fulfill(
            status=502,
            content_type="application/json",
            body='{"detail": {"code": "transcription_failed", "message": "upstream down"}}',
        ),
    )
    page.click(MIC)
    recording(page)
    page.click(DONE)
    expect(page.locator("#composer")).to_have_attribute("data-voice", "failed")
    label = page.locator(LABEL)
    expect(label).to_have_text("Transcription failed: upstream down")
    expect(label).to_have_class("lv-voice-label lv-voice-error")
    page.unroute("**/api/transcribe")
    page.get_by_role("button", name="Retry").click()
    expect(page.locator("#prompt")).to_have_value(HEARD)
    no_take(page)


def test_a_proxy_refusing_the_upload_offers_no_retry(page: Any, site: Site) -> None:
    open_app(page, site.url)
    page.route(
        "**/api/transcribe",
        lambda route: route.fulfill(
            status=413, content_type="text/html", body="<h1>413</h1>"
        ),
    )
    page.click(MIC)
    recording(page)
    page.click(DONE)
    expect(page.locator(LABEL)).to_have_text(
        "A proxy refused the upload as too large. Raise client_max_body_size on "
        "the reverse proxy."
    )
    expect(page.get_by_role("button", name="Retry")).to_be_hidden()
    # ✕ drops what failed, as it does a recording.
    page.locator(".lv-voice-strip").get_by_role("button", name="Cancel (Esc)").click()
    expect(page.locator("#composer")).to_have_attribute("data-voice", "dropped")


def test_nothing_heard_is_said_and_leaves_the_message_alone(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    model.heard = "   "
    open_app(page, site.url)
    page.fill("#prompt", "typed")
    page.click(MIC)
    recording(page)
    page.click(DONE)
    expect(page.locator(".lv-toast")).to_contain_text("No speech was recognised")
    no_take(page)
    expect(page.locator("#prompt")).to_have_value("typed")


def test_a_take_answered_after_leaving_goes_to_its_chats_draft(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    ids = site.chats(chat("Spoken in"), chat("Went to"))
    open_app(page, site.url, ids["Spoken in"])
    page.click(MIC)
    recording(page)
    model.hearing.clear()
    page.click(DONE)
    expect(page.locator("#composer")).to_have_attribute("data-voice", "working")
    page.evaluate("id => window.lovia.openChat(id)", ids["Went to"])
    expect(page.locator("#chat-title")).to_have_text("Went to")
    assert phase(page) is None  # the take is its chat's, not on show here
    model.hearing.set()
    expect(page.locator(".lv-toast")).to_contain_text(
        "Added to the draft of “Spoken in”"
    )
    expect(page.locator("#prompt")).to_have_value("")
    page.evaluate("id => window.lovia.openChat(id)", ids["Spoken in"])
    expect(page.locator("#prompt")).to_have_value(HEARD)


def test_leaving_the_chat_mid_take_keeps_what_was_recorded_as_a_draft(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    ids = site.chats(chat("Spoken in"), chat("Went to"))
    open_app(page, site.url, ids["Spoken in"])
    page.click(MIC)
    recording(page)
    page.evaluate("id => window.lovia.openChat(id)", ids["Went to"])
    expect(page.locator(".lv-toast")).to_contain_text(
        "Added to the draft of “Spoken in”"
    )
    expect(page.locator("#prompt")).to_have_value("")
    assert phase(page) is None
    page.evaluate("id => window.lovia.openChat(id)", ids["Spoken in"])
    expect(page.locator("#prompt")).to_have_value(HEARD)
    assert phase(page) is None


def test_a_microphone_the_browser_refuses_is_said(page: Any, site: Site) -> None:
    page.add_init_script(
        """navigator.mediaDevices.getUserMedia = () =>
            Promise.reject(new DOMException('denied', 'NotAllowedError'));"""
    )
    open_app(page, site.url)
    page.click(MIC)
    expect(page.locator(".lv-toast.lv-toast-error")).to_contain_text(
        "The browser has not allowed the microphone."
    )
    assert phase(page) is None
    expect(page.locator(MIC)).to_be_visible()


def test_settings_turn_the_microphone_off_and_on(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    events_open(page)
    expect(page.locator(MIC)).to_be_visible()
    try:
        site.api("PUT", "/api/config/voice", {"base_url": None})
        expect(page.locator(MIC)).to_have_count(0)
        expect(page.locator(DONE)).to_have_count(0)
    finally:
        site.api(
            "PUT", "/api/config/voice", {"base_url": model.url, "model": "whisper-1"}
        )
    expect(page.locator(MIC)).to_be_visible()
    page.click(MIC)
    recording(page)
    page.click(DONE)
    expect(page.locator("#prompt")).to_have_value(HEARD)
