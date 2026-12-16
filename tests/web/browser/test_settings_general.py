"""Settings → General in a real browser: this browser's preferences (the
language, what Enter does, desktop notifications, the completion sound),
kept in its storage and shown again on reopening Settings or reloading; and
the server's System proxy and Keep awake, saved as picked.

Keep awake is answered by the page itself (``fake_keep_awake``): whether
the machine can be kept awake depends on the system, and the switch would
really hold it awake. Skipped without ``playwright`` (``_harness.py`` says
what runs where).
"""

from __future__ import annotations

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
    bodies,
    checked,
    config_file,
    go_to,
    hold_first,
    open_settings,
    pane,
    pick,
    refuse,
    reopen,
    saved,
    segment,
    serve,
    settings_page,
    wait_ready,
    writes_to,
)
from .test_models_pane import error_toasts, settled, toasted

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serve(tmp_path_factory.mktemp("settings-general"), config_file()) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        fake_keep_awake(fresh, supported=False)  # a test that wants it says so
        yield fresh


def fake_keep_awake(
    page: Any, *, supported: bool = True, on: bool = False
) -> dict[str, Any]:
    """The server says the machine can (or can't) be kept awake, and a save
    of the switch is answered here: ``state["sent"]`` keeps each body,
    ``state["refuse"]`` set to a message refuses them."""
    state: dict[str, Any] = {"on": on, "sent": [], "refuse": None}

    def config(route: Any) -> None:
        if route.request.method != "GET":
            route.fallback()
            return
        answer = route.fetch()
        doc = answer.json()
        doc["keep_awake"] = {"on": state["on"], "supported": supported}
        route.fulfill(response=answer, json=doc)

    def save(route: Any) -> None:
        body = route.request.post_data_json
        state["sent"].append(body)
        if state["refuse"]:
            error = {"code": "invalid_request", "message": state["refuse"]}
            route.fulfill(status=400, json={"detail": error})
            return
        state["on"] = body["on"]
        route.fulfill(json={"config": {}})

    page.route("**/api/config", config)
    page.route("**/api/config/keep-awake", save)
    return state


def row(page: Any, label: str) -> Any:
    return (
        pane(page)
        .locator(".lv-settings-row")
        .filter(has=page.locator(".lv-settings-label", has_text=label))
    )


def switch(page: Any, label: str) -> Any:
    return row(page, label).get_by_role("switch")


def hint(page: Any, label: str) -> Any:
    return row(page, label).locator(".lv-settings-hint")


def language(page: Any) -> Any:
    return pane(page).locator('[data-part="language"] select')


def stored(page: Any, key: str) -> Any:
    return page.evaluate("(k) => localStorage.getItem(k)", key)


def reload(page: Any) -> None:
    page.reload(wait_until="domcontentloaded")
    wait_ready(page)


# ---- what is drawn ----------------------------------------------------------------


def test_general_shows_this_browsers_rows_then_the_servers_proxy(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page)
    groups = pane(page).locator(".lv-settings-group")
    expect(groups).to_have_count(4)
    expect(groups.nth(0).locator(".lv-settings-label")).to_have_text(
        ["Language", "Enter key"]
    )
    expect(groups.nth(1).locator(".lv-settings-label")).to_have_text(
        ["Desktop notifications", "Sound"]
    )
    expect(groups.nth(2).locator(".lv-settings-label")).to_have_text(["System proxy"])
    # `lovia web` on loopback pairs browsers: this one pairs others.
    expect(groups.nth(3).locator(".lv-settings-label")).to_have_text(
        ["Pair another browser"]
    )
    # Each row says what it is for.
    expect(hint(page, "Language")).to_have_text(
        "Language changes apply after a reload."
    )
    expect(hint(page, "Enter key")).to_have_text("Shift+Enter for a newline")
    expect(hint(page, "Desktop notifications")).to_have_text(
        "While this page is in the background: a run finished, or waits on you"
    )
    expect(hint(page, "Sound")).to_have_text(
        "When a run you aren't watching finishes or waits on you"
    )
    expect(hint(page, "System proxy")).to_have_text(
        "Whether requests, and the assistant's commands, go through this "
        "machine's proxy settings"
    )
    # Nothing picked yet: the defaults.
    expect(language(page)).to_have_value("auto")
    expect(language(page).locator("option").first).to_have_text("Automatic")
    assert "English" in language(page).locator("option").all_text_contents()
    expect(checked(pane(page), "Enter key")).to_have_text("Send")
    expect(segment(pane(page), "Enter key").locator(".lv-seg-btn")).to_have_text(
        ["Send", "Newline"]
    )
    expect(switch(page, "Desktop notifications")).to_have_attribute(
        "aria-checked", "false"
    )
    expect(switch(page, "Sound")).to_have_attribute("aria-checked", "false")
    # Never saved: as lovia was started (it trusts the system proxy).
    expect(segment(pane(page), "System proxy").locator(".lv-seg-btn")).to_have_text(
        ["Use proxy", "Direct"]
    )
    expect(checked(pane(page), "System proxy")).to_have_text("Use proxy")
    expect(segment(pane(page), "System proxy").locator("input:disabled")).to_have_count(
        0
    )


# ---- this browser's preferences -----------------------------------------------


def test_enter_as_newline_is_kept_and_the_composer_follows_it(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page)
    pick(pane(page), "Enter key", "Newline")
    expect(hint(page, "Enter key")).to_have_text("⌘/Ctrl+Enter sends")
    reopen(page)
    expect(checked(pane(page), "Enter key")).to_have_text("Newline")
    expect(hint(page, "Enter key")).to_have_text("⌘/Ctrl+Enter sends")
    page.keyboard.press("Escape")
    # In the composer, Enter now breaks the line instead of sending.
    sends: list[Any] = []
    page.on("request", lambda r: sends.append(r) if "/api/chat" in r.url else None)
    prompt = page.locator("#prompt")
    prompt.click()
    page.keyboard.type("one")
    page.keyboard.press("Enter")
    page.keyboard.type("two")
    expect(prompt).to_have_value("one\ntwo")
    assert sends == []
    # Kept through a reload too, and Send puts it back.
    reload(page)
    open_settings(page)
    expect(checked(pane(page), "Enter key")).to_have_text("Newline")
    pick(pane(page), "Enter key", "Send")
    expect(hint(page, "Enter key")).to_have_text("Shift+Enter for a newline")
    reopen(page)
    expect(checked(pane(page), "Enter key")).to_have_text("Send")


def test_the_sound_is_kept_and_plays_once_as_it_is_switched_on(
    page: Any, site: Site
) -> None:
    # Count the notes played: the chime is two.
    page.add_init_script(
        """(() => {
        window.__notes = 0;
        const make = AudioContext.prototype.createOscillator;
        AudioContext.prototype.createOscillator = function () {
            window.__notes++;
            return make.call(this);
        };
    })()"""
    )
    load(page, site.url)
    open_settings(page)
    switch(page, "Sound").click()
    expect(switch(page, "Sound")).to_have_attribute("aria-checked", "true")
    page.wait_for_function("() => window.__notes === 2")
    reopen(page)
    expect(switch(page, "Sound")).to_have_attribute("aria-checked", "true")
    # Off plays nothing; the row's text toggles it too.
    row(page, "Sound").locator(".lv-settings-label").click()
    expect(switch(page, "Sound")).to_have_attribute("aria-checked", "false")
    settled(page)
    assert page.evaluate("() => window.__notes") == 2  # nothing more played
    reload(page)
    open_settings(page)
    expect(switch(page, "Sound")).to_have_attribute("aria-checked", "false")


def test_notifications_switch_on_when_the_browser_allows_them(
    page: Any, site: Site
) -> None:
    # Headless Chromium reports "denied" even once permission is granted: the
    # browser's answer is played here, as a browser that allows them gives it.
    page.add_init_script(
        """(() => {
        const key = '__notification_permission';
        Object.defineProperty(Notification, 'permission', {
            get: () => sessionStorage.getItem(key) || 'default',
        });
        Notification.requestPermission = async () => {
            sessionStorage.setItem(key, 'granted');
            return 'granted';
        };
    })()"""
    )
    load(page, site.url)
    open_settings(page)
    switch(page, "Desktop notifications").click()
    expect(switch(page, "Desktop notifications")).to_have_attribute(
        "aria-checked", "true"
    )
    page.wait_for_function("() => localStorage.getItem('lovia-notify') === '1'")
    reload(page)
    open_settings(page)
    expect(switch(page, "Desktop notifications")).to_have_attribute(
        "aria-checked", "true"
    )
    switch(page, "Desktop notifications").click()
    expect(switch(page, "Desktop notifications")).to_have_attribute(
        "aria-checked", "false"
    )
    reopen(page)
    expect(switch(page, "Desktop notifications")).to_have_attribute(
        "aria-checked", "false"
    )
    assert error_toasts(page) == []


def test_notifications_the_browser_refuses_switch_back_off_and_say_so(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    # Switched on once, in a browser that no longer allows them: off.
    page.evaluate("() => localStorage.setItem('lovia-notify', '1')")
    open_settings(page)
    expect(switch(page, "Desktop notifications")).to_have_attribute(
        "aria-checked", "false"
    )
    switch(page, "Desktop notifications").click()
    toasted(
        page,
        "The browser has blocked notifications — enable them in browser settings",
        error=True,
    )
    expect(switch(page, "Desktop notifications")).to_have_attribute(
        "aria-checked", "false"
    )


def test_a_language_picked_reloads_the_page_in_it(page: Any, site: Site) -> None:
    load(page, site.url)
    open_settings(page)
    options = language(page).locator("option")
    expect(options.filter(has_text="中文")).to_have_count(1)
    with page.expect_navigation(wait_until="domcontentloaded"):
        language(page).select_option(label="中文")
    wait_ready(page)
    expect(page.locator("#settings-btn")).to_have_attribute("title", "设置")
    open_settings(page)
    expect(page.get_by_role("tab", name="通用")).to_have_attribute(
        "aria-selected", "true"
    )
    expect(language(page)).to_have_value("zh")
    # Back to following the browser: English again.
    with page.expect_navigation(wait_until="domcontentloaded"):
        language(page).select_option("auto")
    wait_ready(page)
    expect(page.locator("#settings-btn")).to_have_attribute("title", "Settings")


# ---- the server's proxy -----------------------------------------------------------


def test_a_proxy_pick_is_saved_and_shown_on_reopening(page: Any, site: Site) -> None:
    load(page, site.url)
    open_settings(page)
    sent = writes_to(page, "/api/config/proxy")
    with page.expect_response("**/api/config/proxy"):
        pick(pane(page), "System proxy", "Direct")
    assert bodies(sent) == [{"trust_env": False}]
    assert saved(page, site)["proxy"]["trust_env"] is False
    reopen(page)
    expect(checked(pane(page), "System proxy")).to_have_text("Direct")
    with page.expect_response("**/api/config/proxy"):
        pick(pane(page), "System proxy", "Use proxy")
    assert bodies(sent) == [{"trust_env": False}, {"trust_env": True}]
    assert saved(page, site)["proxy"]["trust_env"] is True
    reload(page)
    open_settings(page)
    expect(checked(pane(page), "System proxy")).to_have_text("Use proxy")
    assert error_toasts(page) == []


def test_a_refused_proxy_pick_says_why_and_shows_the_saved_one(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page)
    refuse(page, "/api/config/proxy", "the proxy is not yours to change")
    pick(pane(page), "System proxy", "Direct")
    toasted(page, "the proxy is not yours to change", error=True)
    expect(checked(pane(page), "System proxy")).to_have_text("Use proxy")
    assert saved(page, site)["proxy"]["trust_env"] is None


def test_a_proxy_save_answered_after_leaving_general_is_kept(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page)
    release = held(page, "**/api/config/proxy")
    pick(pane(page), "System proxy", "Direct")
    go_to(page, "Appearance")
    release()
    assert saved(page, site)["proxy"]["trust_env"] is False
    go_to(page, "General")
    expect(checked(pane(page), "System proxy")).to_have_text("Direct")
    assert error_toasts(page) == []


def test_the_proxy_radios_carry_their_values(page: Any, site: Site) -> None:
    load(page, site.url)
    open_settings(page)
    radios = segment(pane(page), "System proxy").locator("input")
    expect(radios.nth(0)).to_have_attribute("value", "on")
    expect(radios.nth(1)).to_have_attribute("value", "off")


def test_proxy_picks_are_saved_one_at_a_time_in_the_order_made(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page)
    sent = writes_to(page, "/api/config/proxy")
    release = hold_first(page, "/api/config/proxy")
    pick(pane(page), "System proxy", "Direct")
    pick(pane(page), "System proxy", "Use proxy")
    release(2)
    assert bodies(sent) == [{"trust_env": False}, {"trust_env": True}]
    assert saved(page, site)["proxy"]["trust_env"] is True
    expect(checked(pane(page), "System proxy")).to_have_text("Use proxy")
    reopen(page)
    expect(checked(pane(page), "System proxy")).to_have_text("Use proxy")
    assert error_toasts(page) == []


def test_the_proxy_row_waits_for_the_config_to_arrive(page: Any, site: Site) -> None:
    release = held(page, "**/api/config")
    load(page, site.url)
    open_settings(page)
    expect(row(page, "Sound")).to_be_visible()
    expect(row(page, "System proxy")).to_have_count(0)
    release()
    expect(checked(pane(page), "System proxy")).to_have_text("Use proxy")


# ---- Keep awake --------------------------------------------------------------------


def test_keep_awake_comes_first_where_supported_and_saves_as_switched(
    page: Any, site: Site
) -> None:
    state = fake_keep_awake(page)
    load(page, site.url)
    open_settings(page)
    server = pane(page).locator(".lv-settings-group").nth(2)
    expect(server.locator(".lv-settings-label")).to_have_text(
        ["Keep awake while working", "System proxy"]
    )
    expect(switch(page, "Keep awake")).to_have_attribute("aria-checked", "false")
    with page.expect_response("**/api/config/keep-awake"):
        switch(page, "Keep awake").click()
    assert state["sent"] == [{"on": True}]
    expect(switch(page, "Keep awake")).to_have_attribute("aria-checked", "true")
    reopen(page)
    expect(switch(page, "Keep awake")).to_have_attribute("aria-checked", "true")
    with page.expect_response("**/api/config/keep-awake"):
        switch(page, "Keep awake").click()
    assert state["sent"] == [{"on": True}, {"on": False}]
    expect(switch(page, "Keep awake")).to_have_attribute("aria-checked", "false")


def test_keep_awake_refused_says_why_and_switches_back(page: Any, site: Site) -> None:
    state = fake_keep_awake(page)
    state["refuse"] = "could not keep it awake"
    load(page, site.url)
    open_settings(page)
    switch(page, "Keep awake").click()
    toasted(page, "could not keep it awake", error=True)
    expect(switch(page, "Keep awake")).to_have_attribute("aria-checked", "false")


# ---- a read-only config -----------------------------------------------------------


def test_a_read_only_config_greys_out_the_servers_rows_only(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    with (
        serve(tmp_path, config_file(), read_only=True) as ro,
        settings_page(browser, ro) as page,
    ):
        fake_keep_awake(page)
        load(page, ro.url)
        open_settings(page)
        radios = segment(pane(page), "System proxy").locator("input")
        expect(radios).to_have_count(2)
        for i in range(2):
            expect(radios.nth(i)).to_be_disabled()
        expect(switch(page, "Keep awake")).to_be_disabled()
        # This browser's own rows still change.
        expect(switch(page, "Sound")).to_be_enabled()
        expect(
            segment(pane(page), "Enter key").locator("input:disabled")
        ).to_have_count(0)
        expect(language(page)).to_be_enabled()
