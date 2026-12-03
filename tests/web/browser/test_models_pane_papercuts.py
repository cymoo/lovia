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
    PANE,
    ROW,
    UNREACHABLE,
    add_model,
    button,
    error_toasts,
    form_title,
    labelled,
    names,
    open_advanced,
    open_form,
    open_models,
    page,  # noqa: F401  (a fixture)
    pane,
    probes,
    row,
    save,
    saved,
    sent,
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


def in_view(tab: Any, selector: str) -> bool:
    """Whether the element is wholly in sight: inside the pane's visible box
    and above the form's sticky Test / Save bar."""
    return tab.evaluate(
        """(selector) => {
            const box = document.querySelector('#settings-pane').getBoundingClientRect();
            const bar = document.querySelector('#settings-pane .lv-cfg-form-actions')
                .getBoundingClientRect();
            const el = document.querySelector(selector).getBoundingClientRect();
            return el.top >= box.top - 1 && el.bottom <= bar.top + 1;
        }""",
        selector,
    )


SHORT = (600, 760)  # window heights at which the pane is shorter than the form


@pytest.mark.parametrize("height", SHORT)
def test_a_save_error_is_brought_into_view(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
    height: int,
) -> None:
    page.set_viewport_size({"width": 1500, "height": height})
    load(page, url)
    open_models(page)
    open_form(page, 1)
    labelled(page, "Base URL").focus()  # at the top of the form
    assert not in_view(page, f"{PANE} .lv-cfg-error")
    page.route(
        "**/api/config/models/beta",
        lambda route: route.fulfill(status=500, json=BROKEN),
    )
    button(page, "Save").click()
    expect(pane(page).locator(".lv-cfg-error")).to_have_text("disk is full")
    settled(page)
    assert in_view(page, f"{PANE} .lv-cfg-error")


@pytest.mark.parametrize(
    ("height", "scrolled", "advanced_open"),
    [
        *[(h, at, False) for h in (600, 630, 660, 760) for at in ("top", "bottom")],
        (600, "bottom", True),  # the form at its longest; the bottom box far below
    ],
)
def test_a_blank_model_id_is_refused_here_by_name(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
    height: int,
    scrolled: str,
    advanced_open: bool,
) -> None:
    page.set_viewport_size({"width": 1500, "height": height})
    load(page, url)
    open_models(page)
    add_model(page)
    labelled(page, "Display name").fill("Nameless")
    model = labelled(page, "Model ID")
    model.fill("  ")
    if advanced_open:
        open_advanced(page)
    page.evaluate(
        "(top) => { const p = document.querySelector('#settings-pane');"
        " p.scrollTop = top ? 0 : p.scrollHeight; }",
        scrolled == "top",
    )
    posts = sent(page, "POST")
    button(page, "Save").click()
    # Said under the field, which describes it and has the focus; both in sight.
    expect(model).to_be_focused()
    expect(model).to_have_attribute("aria-invalid", "true")
    said_id = model.get_attribute("aria-describedby")
    said = page.locator(f"#{said_id}")
    expect(said).to_be_visible()
    expect(said).to_have_text("Model ID is required")
    expect(pane(page).locator(".lv-cfg-error")).to_be_hidden()
    settled(page)
    assert in_view(page, f"#{model.get_attribute('id')}")
    assert in_view(page, f"#{said_id}")
    assert posts == []
    # Typing in the field takes the message away.
    page.keyboard.type("m")
    expect(said).to_have_count(0)
    expect(model).not_to_have_attribute("aria-describedby", re.compile(".*"))
    expect(model).not_to_have_attribute("aria-invalid", re.compile(".*"))


def test_tab_through_the_form_keeps_each_control_above_the_bar(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    page.set_viewport_size({"width": 1500, "height": 600})
    load(page, url)
    open_models(page)
    add_model(page)
    pane(page).locator(".lv-cfg-back").focus()  # the top of the form
    seen = []
    for _ in range(40):
        page.keyboard.press("Tab")
        state = page.evaluate(
            """() => {
                const pane = document.querySelector('#settings-pane');
                const box = pane.getBoundingClientRect();
                const bar = pane.querySelector('.lv-cfg-form-actions');
                const el = document.activeElement;
                if (!pane.contains(el) || bar.contains(el)) return null;
                const r = el.getBoundingClientRect();
                const name = el.id || el.className || el.tagName;
                const top = bar.getBoundingClientRect().top;
                return { name, ok: r.top >= box.top - 1 && r.bottom <= top + 1 };
            }"""
        )
        if state is None:
            break  # on to the bar's own buttons: the form is done
        seen.append(state)
    assert len(seen) >= 6, seen  # format, URL, key, model ID, name, note, Advanced
    assert all(s["ok"] for s in seen), [s for s in seen if not s["ok"]]


def test_a_disabled_test_button_looks_disabled(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    add_model(page)
    test = button(page, "Test connection")
    expect(test).to_be_disabled()
    expect(test).to_have_attribute("title", "Enter a model ID first")
    style = test.evaluate(
        "(b) => { const s = getComputedStyle(b); return [s.opacity, s.cursor]; }"
    )
    assert float(style[0]) < 1 and style[1] != "pointer", style


def test_focus_goes_somewhere_obvious_after_each_action(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    # A form opens on its first field; Back lands on the model's row.
    open_form(page, 1)
    expect(labelled(page, "Base URL")).to_be_focused()
    button(page, "Back").click()
    expect(row(page, 1)).to_be_focused()
    # Add opens on its first field; Cancel from it lands on "Add model".
    add_model(page)
    expect(labelled(page, "Base URL")).to_be_focused()
    button(page, "Cancel").click()
    add = pane(page).get_by_role("button", name=re.compile(r"\bAdd model$"))
    expect(add).to_be_focused()
    # A save lands on the saved model's row.
    open_form(page, 2)
    save(page, "/api/config/models/gamma")
    expect(row(page, 2)).to_be_focused()
    # Keep current lands on Replace; Clear on what undoes it.
    open_form(page, 0)
    button(page, "Replace").click()
    button(page, "Keep current").click()
    expect(button(page, "Replace")).to_be_focused()
    button(page, "Clear").click()
    expect(button(page, "Keep current")).to_be_focused()
    button(page, "Back").click()
    expect(row(page, 0)).to_be_focused()
    # A confirmed Delete lands on the row that takes its place.
    row(page, 1).get_by_role("button", name="Delete").click()
    confirm = page.get_by_role("dialog").filter(has_text='Delete model "Beta"?')
    with page.expect_response("**/api/config/models/beta"):
        confirm.get_by_role("button", name="OK").click()
    expect(pane(page).locator(".lv-model-row-name")).to_have_text(
        names("Alpha", "gamma-1")
    )
    expect(row(page, 1)).to_be_focused()


GEOMETRY = """() => {
    const pane = document.querySelector('#settings-pane');
    const box = pane.getBoundingClientRect();
    const bar = pane.querySelector('.lv-cfg-form-actions').getBoundingClientRect();
    const section = pane.querySelector('.lv-cfg-advanced').getBoundingClientRect();
    const head = pane.querySelector('.lv-cfg-advanced summary').getBoundingClientRect();
    return {
        scroll: pane.scrollTop,
        top: box.top,
        bottom: Math.min(box.bottom, bar.top),
        sectionBottom: section.bottom,
        headTop: head.top,
        headBottom: head.bottom,
    };
}"""


def open_advanced_measured(tab: Any) -> tuple[dict[str, float], dict[str, float]]:
    """Open Advanced by its heading; the pane's geometry before and after."""
    before = tab.evaluate(GEOMETRY)
    pane(tab).locator(".lv-cfg-advanced summary").click()
    expect(pane(tab).locator(".lv-cfg-advanced")).to_have_attribute("open", "")
    settled(tab)
    return before, tab.evaluate(GEOMETRY)


@pytest.mark.parametrize("height", (*SHORT, 900))
def test_opening_advanced_reveals_it_with_its_heading_kept(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
    height: int,
) -> None:
    page.set_viewport_size({"width": 1500, "height": height})
    load(page, url)
    open_models(page)
    open_form(page, 2)
    before, after = open_advanced_measured(page)
    assert after["scroll"] >= before["scroll"], (before, after)
    # The heading just clicked stays wholly in sight...
    assert after["headTop"] >= after["top"] - 1, after
    assert after["headBottom"] <= after["bottom"] + 1, after
    # ...and the section shows to its end, or as far as the heading allows.
    shows_all = after["sectionBottom"] <= after["bottom"] + 1
    heading_on_top = abs(after["headTop"] - after["top"]) <= 1
    assert shows_all or heading_on_top, after
    assert after["scroll"] > before["scroll"], "it was below the fold: some must show"


def test_opening_advanced_that_fits_does_not_scroll(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    # The pane never grows past a cap and the section is taller than it, so a
    # form that fits is made here: no fields above Advanced, one row in it.
    load(page, url)
    page.add_style_tag(
        content=".lv-cfg-form > .lv-cfg-field,"
        " .lv-cfg-advanced-body > :not(:first-child) { display: none }"
    )
    open_models(page)
    open_form(page, 2)
    before, after = open_advanced_measured(page)
    assert after["sectionBottom"] <= after["bottom"] + 1, "it does not fit here"
    assert after["scroll"] == before["scroll"], (before, after)


def test_a_save_whose_refresh_fails_is_still_a_save(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    add_model(page)
    labelled(page, "Base URL").fill("http://127.0.0.1:9/v1")
    labelled(page, "Model ID").fill("once-1")
    labelled(page, "Display name").fill("Once")
    release = held(page, "**/api/config/models")
    with page.expect_request("**/api/config/models"):
        button(page, "Save").click()
    button(page, "Back").click()
    # Every refresh fails from here: the save's own, and the event's.
    page.route(
        "**/api/config",
        lambda route: (
            route.fulfill(status=500, json=BROKEN)
            if route.request.method == "GET"
            else route.continue_()
        ),
    )
    release()
    toasted(page, "Saved")
    settled(page)
    assert error_toasts(page) == []
    page.unroute("**/api/config")
    once = [m for m in saved(page, url)["models"] if m["name"] == "Once"]
    assert len(once) == 1


def test_an_action_ending_leaves_focus_the_user_moved(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    release = held(page, "**/api/config/roles")
    with page.expect_request("**/api/config/roles"):
        row(page, 1).get_by_role("button", name="Make default").click()
    aux = pane(page).get_by_role("combobox", name=re.compile("^Aux tasks"))
    aux.focus()  # where a keyboard user tabbed meanwhile
    release()
    toasted(page, "The default model is now Beta")
    expect(row(page, 1).locator(".lv-badge")).to_have_text(["Default", "No images"])
    settled(page)
    expect(aux).to_be_focused()


def test_save_and_test_pressed_by_keyboard_keep_the_focus(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    # A save refused on its own form: back on Save.
    page.route(
        "**/api/config/models/alpha",
        lambda route: route.fulfill(status=500, json=BROKEN),
    )
    button(page, "Save").focus()
    page.keyboard.press("Enter")
    expect(pane(page).locator(".lv-cfg-error")).to_have_text("disk is full")
    expect(button(page, "Save")).to_be_focused()
    # A connection test, whatever its outcome: back on Test connection.
    test = button(page, "Test connection")
    result = pane(page).locator(".lv-cfg-test-result")
    waiting = probes(page)
    test.focus()
    with page.expect_request("**/api/config/test"):
        page.keyboard.press("Enter")
    expect(test).to_be_disabled()
    waiting.pop().fulfill(json=UNREACHABLE)
    expect(result).to_have_text("✗ Cannot reach the endpoint (connection refused)")
    expect(test).to_be_focused()
    # Focus put elsewhere meanwhile stays there.
    with page.expect_request("**/api/config/test"):
        page.keyboard.press("Enter")
    name = labelled(page, "Display name")
    name.focus()
    waiting.pop().fulfill(status=500, json=BROKEN)
    expect(result).to_have_text("✗ disk is full")
    settled(page)
    expect(name).to_be_focused()
