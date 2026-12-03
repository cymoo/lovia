"""Settings → Models: the four bugs of #638 the Preact rewrite fixed — a late
save throwing you out of another form, a list deaf to changes made elsewhere,
a preset the folded Advanced row did not see, and two fields with no name.
The server, the seed and the helpers are ``test_models_pane.py``'s.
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
    CHIP,
    MODELS,
    ROW,
    SLOW,
    UNREACHABLE,
    advanced,
    button,
    error_toasts,
    extras,
    fold_advanced,
    form_title,
    labelled,
    names,
    open_advanced,
    open_form,
    open_models,
    page,  # noqa: F401  (a fixture)
    pane,
    row,
    save,
    saved,
    saved_model,
    toasted,
    url,  # noqa: F401  (a fixture)
)

pytestmark = pytest.mark.browser


def test_a_late_save_leaves_another_models_form_open(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    labelled(page, "Display name").fill("Alpha Late")
    release = held(page, "**/api/config/models/alpha")
    with page.expect_request("**/api/config/models/alpha"):
        button(page, "Save").click()
    button(page, "Back").click()
    open_form(page, 1)
    labelled(page, "Display name").fill("Typed in Beta")
    release()
    toasted(page, "Saved")
    # Alpha's save is done, and Beta's form is still the one on screen.
    expect(form_title(page)).to_have_text("Edit model")
    expect(labelled(page, "Model ID")).to_have_value("beta-1")
    expect(labelled(page, "Display name")).to_have_value("Typed in Beta")
    assert error_toasts(page) == []
    button(page, "Back").click()
    expect(row(page, 0).locator(".lv-model-row-name")).to_have_text(names("Alpha Late"))


def test_the_open_list_follows_changes_made_elsewhere(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    # The change is heard on the event stream: open before the change is made.
    with page.expect_response(lambda r: "/api/events" in r.url):
        load(page, url)
    open_models(page)
    # From another tab: gamma deleted, beta renamed.
    assert page.request.delete(f"{url}api/config/models/gamma").ok
    beta = {k: v for k, v in MODELS[1].items() if k != "id"}
    answer = page.request.put(
        f"{url}api/config/models/beta", data={**beta, "name": "Beta Renamed"}
    )
    assert answer.ok
    expect(pane(page).locator(".lv-model-row-name")).to_have_text(
        names("Alpha", "Beta Renamed"), timeout=SLOW
    )
    vision = pane(page).get_by_role("combobox", name=re.compile("^Vision"))
    expect(vision.locator("option")).to_have_text(["Off", "Alpha", "Beta Renamed"])
    open_form(page, 1)
    expect(labelled(page, "Display name")).to_have_value("Beta Renamed")


def test_a_preset_shows_on_the_folded_advanced_row(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 2)  # gamma: nothing set
    expect(advanced(page)).to_have_text("All defaults")
    open_advanced(page)
    pane(page).locator(".lv-chip", has_text="reasoning_effort").click()
    expect(extras(page)).to_be_focused()
    fold_advanced(page)
    expect(advanced(page)).to_have_text("Extra request fields")


def test_the_api_key_and_the_extra_fields_are_named_by_their_labels(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 1)  # beta: no key, a field to type one
    key = labelled(page, "API Key")
    expect(key).to_have_attribute("type", "password")
    pane(page).locator("label.lv-cfg-label", has_text=re.compile("^API Key$")).click()
    expect(key).to_be_focused()
    open_advanced(page)
    body = labelled(page, "Extra request fields")
    expect(body).to_have_count(1)
    expect(body).to_have_js_property("tagName", "TEXTAREA")
    pane(page).locator(
        "label.lv-cfg-label", has_text=re.compile("^Extra request fields$")
    ).click()
    expect(body).to_be_focused()
    button(page, "Back").click()
    open_form(page, 0)  # alpha: a kept key, no field until Replace
    expect(labelled(page, "API Key")).to_have_count(0)
    button(page, "Replace").click()
    expect(labelled(page, "API Key")).to_be_focused()


def autofill(field: Any, value: str) -> None:
    """Set a field's value as autofill may: no input event, no change event."""
    field.evaluate("(node, value) => { node.value = value; }", value)


def test_save_and_test_send_what_the_fields_show_even_when_autofilled(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    button(page, "Replace").click()
    key = pane(page).locator(".lv-cfg-key input[type=password]")
    autofill(key, "sk-test-auto-4321")
    autofill(labelled(page, "Display name"), "Autofilled")
    page.route("**/api/config/test", lambda route: route.fulfill(json=UNREACHABLE))
    with page.expect_request("**/api/config/test") as asked:
        button(page, "Test connection").click()
    probe = asked.value.post_data_json
    assert probe["api_key"] == "sk-test-auto-4321" and "profile_id" not in probe
    body = save(page, "/api/config/models/alpha").request.post_data_json
    assert body["api_key"] == "sk-test-auto-4321" and body["name"] == "Autofilled"
    expect(page.locator(ROW)).to_have_count(3)
    alpha = saved_model(page, url, "alpha")
    assert alpha["name"] == "Autofilled"
    assert alpha["api_key"] == {"set": True, "hint": "sk-…4321"}


def test_a_role_pick_on_its_way_stays_shown_through_a_config_change(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    # The change is heard on the event stream: open before the change is made.
    with page.expect_response(lambda r: "/api/events" in r.url):
        load(page, url)
    expect(page.locator(CHIP)).to_have_text("Alpha")
    open_models(page)
    aux = pane(page).get_by_role("combobox", name=re.compile("^Aux tasks"))
    release = held(page, "**/api/config/roles")
    with page.expect_request("**/api/config/roles"):
        aux.select_option(label="Beta")
    # Another tab renames the default; the chip shows the page took it in.
    alpha = {k: v for k, v in MODELS[0].items() if k != "id"}
    answer = page.request.put(
        f"{url}api/config/models/alpha", data={**alpha, "name": "Alpha Renamed"}
    )
    assert answer.ok
    expect(page.locator(CHIP)).to_have_text("Alpha Renamed", timeout=SLOW)
    expect(row(page, 0).locator(".lv-model-row-name")).to_have_text(
        names("Alpha Renamed")
    )
    expect(aux).to_have_value("beta")  # still the pick, not the saved "follow"
    release()
    expect(aux).to_have_value("beta")
    assert saved(page, url)["roles"]["aux"] == "beta"
    assert error_toasts(page) == []
