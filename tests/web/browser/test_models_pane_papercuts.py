"""Settings → Models: small things found while converting the pane — a key
on a row's button, a late Duplicate, one connection test at a time and its
leftovers, and a save that fails out of sight. The server, the seed and the
helpers are ``test_models_pane.py``'s.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
)
from .test_models_pane import (
    ROW,
    UNREACHABLE,
    button,
    error_toasts,
    form_title,
    labelled,
    names,
    open_form,
    open_models,
    page,  # noqa: F401  (a fixture)
    pane,
    probes,
    row,
    saved,
    settled,
    toasted,
    url,  # noqa: F401  (a fixture)
)

pytestmark = pytest.mark.browser


def test_a_key_on_a_rows_button_presses_that_button(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    # Enter on Duplicate duplicates (and opens the copy), not Beta's form.
    row(page, 1).get_by_role("button", name="Duplicate").focus()
    with page.expect_response("**/api/config/models/beta/duplicate"):
        page.keyboard.press("Enter")
    expect(labelled(page, "Display name")).to_have_value("Beta copy")
    button(page, "Back").click()
    expect(page.locator(ROW)).to_have_count(4)
    # Space on Make default makes it the default, and opens nothing.
    row(page, 1).get_by_role("button", name="Make default").focus()
    with page.expect_response("**/api/config/roles"):
        page.keyboard.press(" ")
    toasted(page, "The default model is now Beta")
    expect(row(page, 1).locator(".lv-badge")).to_have_text(["Default", "No images"])
    expect(form_title(page)).to_have_count(0)
    assert saved(page, url)["roles"]["chat"] == "beta"


def test_a_late_duplicate_leaves_a_form_opened_meanwhile(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    release = held(page, "**/api/config/models/alpha/duplicate")
    with page.expect_request("**/api/config/models/alpha/duplicate"):
        row(page, 0).get_by_role("button", name="Duplicate").click()
    open_form(page, 1)
    labelled(page, "Display name").fill("Typed in Beta")
    release()
    expect(labelled(page, "Model ID")).to_have_value("beta-1")
    expect(labelled(page, "Display name")).to_have_value("Typed in Beta")
    button(page, "Back").click()
    expect(pane(page).locator(".lv-model-row-name")).to_have_text(
        names("Alpha", "Beta", "gamma-1", "Alpha copy")
    )


def test_one_connection_test_at_a_time(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    test = button(page, "Test connection")
    waiting = probes(page)
    with page.expect_request("**/api/config/test"):
        test.click()
    expect(test).to_be_disabled()
    # Typing a model ID while it runs does not start a second one.
    labelled(page, "Model ID").fill("alpha-2")
    settled(page)
    assert test.is_disabled()
    assert len(waiting) == 1
    waiting.pop().fulfill(json=UNREACHABLE)
    expect(test).to_be_enabled()


def test_a_new_connection_test_drops_the_last_ones_tooltip(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    test = button(page, "Test connection")
    result = pane(page).locator(".lv-cfg-test-result")
    waiting = probes(page)
    with page.expect_request("**/api/config/test"):
        test.click()
    waiting.pop().fulfill(json={**UNREACHABLE, "note": "first note"})
    expect(result).to_have_attribute("title", "first note")
    # The next test starts clean: no tooltip from the last one.
    with page.expect_request("**/api/config/test"):
        test.click()
    expect(result).to_have_text("Testing…")
    expect(result).not_to_have_attribute("title", re.compile(".+"))
    waiting.pop().fulfill(json=UNREACHABLE)
    expect(result).to_have_text("✗ Cannot reach the endpoint (connection refused)")
    expect(result).not_to_have_attribute("title", re.compile(".+"))


BROKEN = {"detail": {"code": "broken", "message": "disk is full"}}


def test_a_save_that_fails_out_of_sight_says_so(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    labelled(page, "Display name").fill("Alpha Lost")
    waiting: list[Any] = []
    page.route("**/api/config/models/alpha", lambda route: waiting.append(route))
    with page.expect_request("**/api/config/models/alpha"):
        button(page, "Save").click()
    button(page, "Back").click()
    open_form(page, 1)
    labelled(page, "Display name").fill("Typed in Beta")
    waiting.pop().fulfill(status=500, json=BROKEN)
    toasted(page, "Could not save Alpha Lost: disk is full", error=True)
    expect(labelled(page, "Display name")).to_have_value("Typed in Beta")
    expect(pane(page).locator(".lv-cfg-error")).to_be_hidden()
    # Failing on its own form, it says so there, and only there.
    button(page, "Back").click()
    open_form(page, 0)
    with page.expect_request("**/api/config/models/alpha"):
        button(page, "Save").click()
    waiting.pop().fulfill(status=500, json=BROKEN)
    expect(pane(page).locator(".lv-cfg-error")).to_have_text("disk is full")
    settled(page)
    assert error_toasts(page) == ["Could not save Alpha Lost: disk is full"]
