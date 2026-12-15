"""Small things found in the acceptance runs of #638's page moves: Escape in
a Settings form, the focus after a save in Settings → MCP, and what the
composer's model pick says after a burst of picks or a failed one. (The
sidebar's focus ring, also from those runs, is visual: no test here.)

One server for all of them: Settings → MCP's (its servers, its reset after
every test), with a second model and a chat to pick one for. Skipped
without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import json
import subprocess
import urllib.request
from typing import Any, Iterator

import pytest

from . import test_model_picker
from ._harness import AUTH, expect, held, load, server_python
from .test_mcp_pane import (  # noqa: F401  (browser, page: fixtures)
    SERVERS,
    _config_file,
    _server,
    add_server,
    browser,
    button,
    edit,
    editor,
    error_toasts,
    open_mcp,
    page,
    pane,
    pretty,
    row,
    row_button,
    saved,
    settled,
    title,
    toasted,
)

pytestmark = pytest.mark.browser

SETTINGS = "dialog.lv-dialog-xl"
MODEL_ROW = "#settings-pane .lv-model-row"
CHAT = test_model_picker.CHAT  # answered, on the default (Alpha)
BETA = {
    "id": "beta",
    "name": "Beta",
    "model": "beta-1",
    "flavor": "openai",
    "base_url": "http://127.0.0.1:9/v1",
}


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    config = json.loads(_config_file(SERVERS))
    config["models"].append(BETA)
    with _server(tmp_path_factory.mktemp("polish"), json.dumps(config)) as s:
        # Its chats, written beside the running server's own.
        seeding = [server_python(), test_model_picker.__file__, "--seed", str(s.home)]
        subprocess.run(seeding, check=True)
        yield s


@pytest.fixture
def url(site: Any) -> Iterator[str]:
    yield site.url
    # No chat keeps a pick a test made. Not through the page: a route a
    # failed test left held would hold this.
    req = urllib.request.Request(
        f"{site.url}api/sessions/{CHAT}",
        data=json.dumps({"model": None}).encode(),
        method="PATCH",
        headers={"Content-Type": "application/json", **AUTH},
    )
    with urllib.request.urlopen(req, timeout=10):
        pass


def settings_open(page: Any) -> Any:  # noqa: F811  (not the fixture)
    return expect(page.locator(SETTINGS))


# ---- 1. Escape in a Settings form ------------------------------------------------


def test_escape_in_an_mcp_editor_goes_back_then_closes_settings(
    page: Any,  # noqa: F811  (the fixture)
    url: str,
) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "files")
    editor(page).fill(pretty({"mcpServers": {"files": {"command": "typed"}}}))
    page.keyboard.press("Escape")
    # Back on the list, as Back would be: the draft gone, focus on its Edit.
    expect(title(page)).to_have_count(0)
    settings_open(page).to_have_count(1)
    expect(row_button(page, "files", "Edit")).to_be_focused()
    add_server(page)
    page.keyboard.press("Escape")
    expect(title(page)).to_have_count(0)
    expect(button(page, "＋ Add server")).to_be_focused()
    page.keyboard.press("Escape")
    settings_open(page).to_have_count(0)
    assert [s["name"] for s in saved(page, url)] == ["files", "docs", "off"]


def test_escape_in_a_model_form_goes_back_then_closes_settings(
    page: Any,  # noqa: F811  (the fixture)
    url: str,
) -> None:
    load(page, url)
    page.click("#settings-btn")
    page.get_by_role("tab", name="Models").click()
    rows = page.locator(MODEL_ROW)
    expect(rows).to_have_count(2)
    rows.nth(1).locator(".lv-model-row-info").click()
    form_title = pane(page).locator(".lv-cfg-form-head .lv-cfg-pane-title")
    expect(form_title).to_have_text("Edit model")
    pane(page).get_by_label("Display name", exact=True).fill("Typed")
    page.keyboard.press("Escape")
    expect(form_title).to_have_count(0)
    settings_open(page).to_have_count(1)
    expect(rows.nth(1)).to_be_focused()
    # With no field focused (a click on the form's text) it goes back too.
    rows.nth(0).locator(".lv-model-row-info").click()
    pane(page).get_by_label("Display name", exact=True).fill("Typed")
    form_title.click()
    page.keyboard.press("Escape")
    expect(form_title).to_have_count(0)
    settings_open(page).to_have_count(1)
    page.keyboard.press("Escape")
    settings_open(page).to_have_count(0)
    models = page.request.get(f"{url}api/config").json()["models"]
    assert [m["display_name"] for m in models] == ["Alpha", "Beta"]


def test_escape_in_a_dialog_over_settings_closes_only_that_dialog(
    page: Any,  # noqa: F811  (the fixture)
    url: str,
) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "files")
    # A page's own dialog, opened over Settings but earlier in the page.
    page.evaluate(
        """() => {
            const d = document.createElement('dialog');
            d.id = 'own';
            d.innerHTML = '<button>OK</button>';
            document.body.prepend(d);
            d.showModal();
        }"""
    )
    page.keyboard.press("Escape")
    expect(page.locator("#own")).not_to_have_attribute("open", "")
    expect(title(page)).to_have_text("Edit files")  # Settings' form, untouched


# ---- 2. the focus after a save in Settings → MCP ---------------------------------


def test_after_a_save_the_saved_servers_edit_has_the_focus(
    page: Any,  # noqa: F811  (the fixture)
    url: str,
) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "off")
    editor(page).fill(pretty({"mcpServers": {"off": {"command": "nope-again"}}}))
    button(page, "Save").click()
    expect(title(page)).to_have_count(0)
    expect(row_button(page, "off", "Edit")).to_be_focused()
    add_server(page)
    editor(page).fill(pretty({"mcpServers": {"fresh": {"command": "nope-fresh"}}}))
    editor(page).press("Control+Enter")
    expect(row(page, "fresh")).to_have_count(1)
    expect(row_button(page, "fresh", "Edit")).to_be_focused()


# ---- 4, 5. the composer's model pick -----------------------------------------------


def pick(page: Any, name: str) -> None:  # noqa: F811  (not the fixture)
    page.click("#model-chip")
    page.locator(".lv-model-chip-menu .lv-model-chip-item-name", has_text=name).click()


def switched(page: Any) -> list[str]:  # noqa: F811  (not the fixture)
    return page.evaluate(
        "() => window.__toasts.map((t) => t.text).filter((t) => t.startsWith('Switched'))"
    )


def test_picks_made_in_a_row_say_only_the_last(
    page: Any,  # noqa: F811  (the fixture)
    url: str,
) -> None:
    load(page, f"{url}?session={CHAT}")
    chip = page.locator("#model-chip .lv-model-chip-label")
    expect(chip).to_have_text("Alpha")
    done: list[Any] = []
    page.on(
        "requestfinished", lambda r: done.append(r) if r.method == "PATCH" else None
    )
    release = held(page, f"**/api/sessions/{CHAT}")
    with page.expect_request(lambda r: r.method == "PATCH"):
        pick(page, "Beta")
    pick(page, "Alpha")
    pick(page, "Beta")
    expect(chip).to_have_text("Beta")
    release()
    while len(done) < 3:  # each waits for the one before it
        page.wait_for_event("requestfinished")
    toasted(page, "Switched to Beta")  # the last one's: every toast is out
    assert switched(page) == ["Switched to Beta"]
    expect(chip).to_have_text("Beta")


def test_a_pick_that_never_reached_the_server_says_so_in_words(
    page: Any,  # noqa: F811  (the fixture)
    url: str,
) -> None:
    load(page, f"{url}?session={CHAT}")
    chip = page.locator("#model-chip .lv-model-chip-label")
    expect(chip).to_have_text("Alpha")
    refusal: dict[str, Any] = {}  # empty: no answer at all

    def save(route: Any) -> None:
        if route.request.method != "PATCH":
            route.continue_()  # the chat read back after the failure
        elif refusal:
            route.fulfill(**refusal)
        else:
            route.abort()

    page.route(f"**/api/sessions/{CHAT}", save)
    pick(page, "Beta")
    toasted(page, "Couldn’t switch the model. Check your connection.", error=True)
    expect(chip).to_have_text("Alpha")  # back to what is saved
    # The server's own reason, when it gave one, is said as it is.
    refusal.update(status=409, json={"detail": {"code": "busy", "message": "Not now"}})
    pick(page, "Beta")
    toasted(page, "Not now", error=True)
    expect(chip).to_have_text("Alpha")
    assert all("Failed to fetch" not in t for t in error_toasts(page))


def test_a_pick_saved_but_unanswered_is_read_back(
    page: Any,  # noqa: F811  (the fixture)
    url: str,
) -> None:
    load(page, f"{url}?session={CHAT}")
    chip = page.locator("#model-chip .lv-model-chip-label")
    expect(chip).to_have_text("Alpha")
    read_back = {"lost": False}

    def lose_the_answer(route: Any) -> None:
        if route.request.method == "PATCH":
            route.fetch()  # the server saves it...
            route.abort()  # ...and its answer never arrives
        elif read_back["lost"]:
            route.abort()
        else:
            route.continue_()

    page.route(f"**/api/sessions/{CHAT}", lose_the_answer)
    pick(page, "Beta")
    toasted(page, "Switched to Beta")
    expect(chip).to_have_text("Beta")
    assert error_toasts(page) == []
    # Read back, the chat could not be either: what happened is not known.
    read_back["lost"] = True
    pick(page, "Alpha")
    toasted(
        page,
        "Couldn’t tell whether the model switched. Check your connection.",
        error=True,
    )
