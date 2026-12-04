"""Settings → Voice input in a real browser: where a recording goes to become
text — off, a model's connection borrowed, or an endpoint of its own with its
address and key — the transcription model (suggested from the borrowed
connection's list) and the language; the two lists saved as picked, the typed
fields with Save; and what the server says is wrong with a connection.

"Try a sentence" records from a microphone: only its place is checked here,
never a recording. No endpoint is ever asked: a connection's model list is
answered by the test. Skipped without ``playwright`` (``_harness.py`` says
what runs where).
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
    load,
)
from ._settings_site import (
    Site,
    at,
    bodies,
    config_file,
    go_to,
    hold_first,
    open_settings,
    pane,
    refuse,
    reopen,
    saved,
    serve,
    settings_page,
    writes_to,
)
from .test_models_pane import error_toasts, settled, toasted

pytestmark = pytest.mark.browser

PUT = "/api/config/voice"
PROBE = "/api/config/test"
CUSTOM_URL = "https://stt.example.com/v1"
KEY = "sk-voice-9876"  # shown as "sk-…9876"
SENT_TO_ALPHA = "Sent to 127.0.0.1:9 to transcribe (may cost); lovia keeps no recording"
LANGUAGES = [
    "Detect",
    "Chinese",
    "English",
    "Japanese",
    "Korean",
    "German",
    "French",
    "Spanish",
]


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serve(tmp_path_factory.mktemp("settings-voice"), config_file()) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        yield fresh


def connection(page: Any) -> Any:
    return pane(page).get_by_label("Connection", exact=True)


def sent_to(page: Any) -> Any:
    return connection(page).locator("xpath=..").locator(".lv-cfg-hint")


def address(page: Any) -> Any:
    return pane(page).get_by_label("Address", exact=True)


def key_box(page: Any) -> Any:
    return pane(page).locator(".lv-cfg-key")


def key_input(page: Any) -> Any:
    return key_box(page).locator("input")


def model(page: Any) -> Any:
    return pane(page).get_by_label("Transcription model", exact=True)


def language(page: Any) -> Any:
    return pane(page).get_by_label("Language", exact=True)


def save_button(page: Any) -> Any:
    return (
        pane(page)
        .locator(".lv-cfg-form-actions")
        .get_by_role("button", name="Save", exact=True)
    )


def notice(page: Any) -> Any:
    return pane(page).get_by_role("note")


def trial(page: Any) -> Any:
    return pane(page).locator(".lv-cfg-test-row")


def voice(page: Any, site: Site) -> dict[str, Any]:
    return saved(page, site)["voice"]


def saving(page: Any) -> Any:
    return page.expect_response(
        lambda r: r.url.endswith(PUT) and r.request.method == "PUT"
    )


def open_voice(page: Any) -> None:
    open_settings(page, "Voice input")
    expect(connection(page)).to_be_visible()


def borrow_alpha(page: Any) -> None:
    with saving(page):
        connection(page).select_option("alpha")
    expect(model(page)).to_be_visible()


# ---- what is drawn ----------------------------------------------------------------


def test_voice_starts_off_with_nothing_else_to_fill(page: Any, site: Site) -> None:
    load(page, site.url)
    open_voice(page)
    expect(pane(page).locator(".lv-cfg-pane-title")).to_have_text("Voice input")
    expect(notice(page)).to_have_count(0)
    # Only an OpenAI-compatible model's connection can be borrowed.
    expect(connection(page).locator("option")).to_have_text(
        ["Off", "Use Alpha’s connection", "Custom"]
    )
    expect(connection(page)).to_have_value("")
    expect(sent_to(page)).to_have_text(
        "Pick a transcription service, and a microphone in the composer lets you dictate"
    )
    for field in (address(page), model(page), language(page)):
        expect(field).to_be_hidden()
    expect(key_box(page)).to_be_hidden()
    expect(pane(page).locator(".lv-cfg-form-actions")).to_be_hidden()


# ---- a borrowed connection ------------------------------------------------------------


def test_a_borrowed_connection_saves_at_once_and_its_model_with_save(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_voice(page)
    sent = writes_to(page, PUT)
    borrow_alpha(page)
    assert bodies(sent) == [{"connection": "alpha", "base_url": None, "model": None}]
    expect(connection(page)).to_have_value("alpha")
    expect(sent_to(page)).to_have_text(SENT_TO_ALPHA)
    # Saved, and still off until a model is named: the page says so.
    expect(notice(page)).to_have_text(
        "This endpoint needs a transcription model: voice input is off until one is named."
    )
    expect(language(page)).to_be_visible()
    expect(language(page).locator("option")).to_have_text(LANGUAGES)
    expect(language(page)).to_have_value("")
    expect(address(page)).to_be_hidden()
    expect(key_box(page)).to_be_hidden()
    expect(save_button(page)).to_be_disabled()
    expect(trial(page)).to_have_count(0)
    model(page).fill("whisper-1")
    expect(save_button(page)).to_be_enabled()
    model(page).fill("")
    expect(save_button(page)).to_be_disabled()
    model(page).fill(" whisper-1 ")
    with saving(page):
        save_button(page).click()
    assert bodies(sent)[-1] == {"model": "whisper-1"}
    toasted(page, "Saved")
    expect(notice(page)).to_have_count(0)
    expect(model(page)).to_have_value("whisper-1")
    expect(save_button(page)).to_be_disabled()
    # On now: a sentence can be tried, with the saved settings.
    expect(trial(page).get_by_role("button", name="Try a sentence")).to_be_visible()
    expect(trial(page).get_by_role("status")).to_have_text("Uses the saved settings")
    assert voice(page, site)["enabled"] is True
    reopen(page, "Voice input")
    expect(connection(page)).to_have_value("alpha")
    expect(model(page)).to_have_value("whisper-1")


def test_the_model_is_suggested_from_the_borrowed_connections_list(
    page: Any, site: Site
) -> None:
    listed = {
        "outcome": "ok",
        "detail": "ok",
        "context_window": None,
        "window_from_endpoint": False,
        "models": ["gpt-4o", "whisper-1", "gpt-4o-transcribe", "sensevoice-small"],
        "note": None,
    }
    asked: list[Any] = []

    def answer(route: Any) -> None:
        asked.append(route.request.post_data_json)
        route.fulfill(json=listed)

    page.route(at(PROBE), answer)
    load(page, site.url)
    open_voice(page)
    borrow_alpha(page)
    options = pane(page).locator("datalist#voice-models option")
    expect(options).to_have_count(3)
    assert [o.get_attribute("value") for o in options.all()] == [
        "whisper-1",
        "gpt-4o-transcribe",
        "sensevoice-small",
    ]
    expect(model(page)).to_have_attribute("list", "voice-models")
    assert asked[-1] == {"profile_id": "alpha"}


def test_the_language_saves_as_picked(page: Any, site: Site) -> None:
    load(page, site.url)
    open_voice(page)
    borrow_alpha(page)
    sent = writes_to(page, PUT)
    with saving(page):
        language(page).select_option(label="Japanese")
    assert bodies(sent) == [{"language": "ja"}]
    assert voice(page, site)["language"] == "ja"
    reopen(page, "Voice input")
    expect(language(page)).to_have_value("ja")
    with saving(page):
        language(page).select_option(label="Detect")
    assert bodies(sent)[-1] == {"language": None}


def test_language_picks_are_saved_one_at_a_time_in_the_order_made(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_voice(page)
    borrow_alpha(page)
    sent = writes_to(page, PUT)
    release = hold_first(page, PUT)
    language(page).select_option(label="Japanese")
    language(page).select_option(label="English")
    release(2)
    assert bodies(sent) == [{"language": "ja"}, {"language": "en"}]
    assert voice(page, site)["language"] == "en"
    expect(language(page)).to_have_value("en")
    reopen(page, "Voice input")
    expect(language(page)).to_have_value("en")
    assert error_toasts(page) == []


def test_a_refused_language_says_why_and_shows_the_saved_one(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_voice(page)
    borrow_alpha(page)
    refuse(page, PUT, "no such language")
    language(page).select_option(label="German")
    toasted(page, "no such language", error=True)
    expect(language(page)).to_have_value("")


def test_off_keeps_the_model_for_the_next_time(page: Any, site: Site) -> None:
    load(page, site.url)
    open_voice(page)
    borrow_alpha(page)
    model(page).fill("whisper-1")
    with saving(page):
        save_button(page).click()
    sent = writes_to(page, PUT)
    with saving(page):
        connection(page).select_option("")
    assert bodies(sent) == [{"connection": None, "base_url": None, "api_key": ""}]
    expect(model(page)).to_be_hidden()
    expect(pane(page).locator(".lv-cfg-form-actions")).to_be_hidden()
    assert voice(page, site)["model"] == "whisper-1"
    # Back on, with the model typed for it.
    with saving(page):
        connection(page).select_option("alpha")
    assert bodies(sent)[-1] == {
        "connection": "alpha",
        "base_url": None,
        "model": "whisper-1",
    }
    expect(model(page)).to_have_value("whisper-1")


# ---- an endpoint of its own ------------------------------------------------------------


def test_a_custom_endpoint_waits_for_its_save(page: Any, site: Site) -> None:
    load(page, site.url)
    open_voice(page)
    sent = writes_to(page, PUT)
    connection(page).select_option("+custom")
    settled(page)
    assert sent == []
    expect(sent_to(page)).to_have_text(
        "Sent to the chosen service to transcribe (may cost); lovia keeps no recording"
    )
    expect(address(page)).to_be_visible()
    expect(address(page)).to_have_attribute("placeholder", "https://api.openai.com/v1")
    expect(key_input(page)).to_have_attribute("type", "password")
    expect(key_input(page)).to_have_attribute(
        "placeholder", "Not set (fine for keyless gateways)"
    )
    expect(model(page)).to_be_visible()
    expect(save_button(page)).to_be_enabled()  # Custom is not saved yet
    address(page).fill(CUSTOM_URL)
    expect(sent_to(page)).to_have_text(
        "Sent to stt.example.com to transcribe (may cost); lovia keeps no recording"
    )
    key_input(page).fill(KEY)
    model(page).fill("whisper-1")
    with saving(page):
        save_button(page).click()
    assert bodies(sent) == [
        {
            "model": "whisper-1",
            "connection": None,
            "base_url": CUSTOM_URL,
            "api_key": KEY,
        }
    ]
    toasted(page, "Saved")
    expect(connection(page)).to_have_value("+custom")
    expect(address(page)).to_have_value(CUSTOM_URL)
    expect(key_box(page).locator(".lv-cfg-key-mask")).to_have_text("Set · sk-…9876")
    expect(save_button(page)).to_be_disabled()
    expect(trial(page)).to_have_count(1)
    v = voice(page, site)
    assert (v["base_url"], v["model"], v["api_key"]["set"]) == (
        CUSTOM_URL,
        "whisper-1",
        True,
    )
    reopen(page, "Voice input")
    expect(connection(page)).to_have_value("+custom")
    expect(address(page)).to_have_value(CUSTOM_URL)


def test_a_custom_endpoints_key_is_replaced_or_cleared_with_save(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_voice(page)
    connection(page).select_option("+custom")
    address(page).fill(CUSTOM_URL)
    key_input(page).fill(KEY)
    model(page).fill("whisper-1")
    with saving(page):
        save_button(page).click()
    sent = writes_to(page, PUT)
    # Clear waits for Save, and Keep current takes it back.
    key_box(page).get_by_role("button", name="Clear").click()
    expect(key_box(page).locator(".lv-cfg-key-mask")).to_have_text(
        "Not set (fine for keyless gateways)"
    )
    expect(save_button(page)).to_be_enabled()
    key_box(page).get_by_role("button", name="Keep current").click()
    expect(key_box(page).locator(".lv-cfg-key-mask")).to_have_text("Set · sk-…9876")
    expect(save_button(page)).to_be_disabled()
    # Replace: a new key typed is saved; none typed keeps the old one.
    key_box(page).get_by_role("button", name="Replace").click()
    expect(key_input(page)).to_be_focused()
    expect(save_button(page)).to_be_disabled()
    key_input(page).fill("sk-other-5555")
    with saving(page):
        save_button(page).click()
    assert bodies(sent)[-1] == {
        "model": "whisper-1",
        "connection": None,
        "base_url": CUSTOM_URL,
        "api_key": "sk-other-5555",
    }
    expect(key_box(page).locator(".lv-cfg-key-mask")).to_have_text("Set · sk-…5555")
    key_box(page).get_by_role("button", name="Clear").click()
    with saving(page):
        save_button(page).click()
    assert bodies(sent)[-1]["api_key"] == ""
    expect(key_input(page)).to_be_visible()
    assert voice(page, site)["api_key"]["set"] is False


# ---- refusals and late answers ----------------------------------------------------


def test_a_refused_pick_says_why_and_puts_the_saved_one_back(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_voice(page)
    refuse(page, PUT, "voice input is not allowed here")
    connection(page).select_option("alpha")
    toasted(page, "voice input is not allowed here", error=True)
    expect(connection(page)).to_have_value("")
    expect(model(page)).to_be_hidden()
    expect(sent_to(page)).to_contain_text("Pick a transcription service")
    assert voice(page, site)["connection"] is None


def test_a_refused_save_keeps_the_form_as_typed(page: Any, site: Site) -> None:
    load(page, site.url)
    open_voice(page)
    connection(page).select_option("+custom")
    address(page).fill(CUSTOM_URL)
    model(page).fill("whisper-1")
    refuse(page, PUT, "that address is refused")
    save_button(page).click()
    toasted(page, "that address is refused", error=True)
    expect(connection(page)).to_have_value("+custom")
    expect(address(page)).to_have_value(CUSTOM_URL)
    expect(model(page)).to_have_value("whisper-1")
    expect(save_button(page)).to_be_enabled()
    address(page).fill("https://other.example.com/v1")  # still editable
    expect(sent_to(page)).to_contain_text("other.example.com")


def test_while_a_save_is_on_its_way_the_form_holds_still(page: Any, site: Site) -> None:
    load(page, site.url)
    open_voice(page)
    release = held(page, at(PUT))
    connection(page).select_option("alpha")
    expect(pane(page).locator(".lv-cfg-form")).to_have_attribute("inert", "")
    release()
    expect(notice(page)).to_be_visible()  # drawn anew from what was saved
    expect(pane(page).locator(".lv-cfg-form")).not_to_have_attribute("inert", "")
    expect(connection(page)).to_have_value("alpha")


def test_a_pick_answered_after_leaving_the_tab_is_kept(page: Any, site: Site) -> None:
    load(page, site.url)
    open_voice(page)
    release = held(page, at(PUT))
    connection(page).select_option("alpha")
    go_to(page, "About")
    release()
    assert voice(page, site)["connection"] == "alpha"
    go_to(page, "Voice input")
    expect(connection(page)).to_have_value("alpha")
    assert error_toasts(page) == []


# ---- what the server says ----------------------------------------------------------


def test_a_connection_that_no_longer_exists_is_named_and_kept_in_the_list(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    config = config_file(voice={"connection": "gone", "model": "whisper-1"})
    with serve(tmp_path, config) as s, settings_page(browser, s) as page:
        load(page, s.url)
        open_voice(page)
        expect(notice(page)).to_have_text(
            "The connection “gone” no longer exists, so voice input is off. Pick another."
        )
        expect(connection(page).locator("option")).to_have_text(
            ["Off", "gone", "Use Alpha’s connection", "Custom"]
        )
        expect(connection(page)).to_have_value("gone")
        expect(sent_to(page)).to_have_text(re.compile("^Sent to the chosen service"))
        expect(model(page)).to_have_value("whisper-1")
        expect(trial(page)).to_have_count(0)


def test_a_read_only_config_says_so_and_offers_nothing_to_change(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    config = config_file(voice={"connection": "alpha", "model": "whisper-1"})
    with (
        serve(tmp_path, config, read_only=True) as ro,
        settings_page(browser, ro) as page,
    ):
        load(page, ro.url)
        open_voice(page)
        expect(notice(page)).to_contain_text("config.json isn't writable")
        expect(connection(page)).to_have_value("alpha")
        for field in (connection(page), model(page), language(page)):
            expect(field).to_be_disabled()
        expect(save_button(page)).to_be_disabled()
        expect(trial(page)).to_be_visible()  # trying it writes nothing


def test_a_read_only_custom_endpoint_is_shown_not_edited(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    config = config_file(voice={"base_url": CUSTOM_URL, "api_key": KEY})
    with (
        serve(tmp_path, config, read_only=True) as ro,
        settings_page(browser, ro) as page,
    ):
        load(page, ro.url)
        open_voice(page)
        expect(connection(page)).to_have_value("+custom")
        expect(address(page)).to_have_value(CUSTOM_URL)
        expect(address(page)).to_be_disabled()
        expect(key_box(page).locator(".lv-cfg-key-mask")).to_have_text("Set · sk-…9876")
        for name in ("Replace", "Clear"):
            expect(key_box(page).get_by_role("button", name=name)).to_be_disabled()
