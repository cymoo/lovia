"""Settings → Web search in a real browser: which service ``web_search``
asks (Auto, one of three, or none), saved as picked and tested at once; and,
folded under Advanced, a service's own API key and its proxy route. One save
at a time; a test's late answer never draws over a newer one.

No service is ever connected to: every connection test is answered by the
test (``_settings_site.SEARCH_OK`` unless it says otherwise). Skipped without
``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Iterator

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
    writes_to,
)
from .test_models_pane import error_toasts, settled, toasted

pytestmark = pytest.mark.browser

PUT = "/api/config/search"
TEST = "/api/config/search/test"
STRIP = "Web search"
KEY = "tvly-test-1234"  # shown as "tvl…1234"
AUTO = (
    "Asks Parallel, and Exa then Tavily when it can’t be reached; your searches "
    "go only to the one that answers. A spent allowance is not passed on to another."
)


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serve(tmp_path_factory.mktemp("settings-search"), config_file()) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        yield fresh


def desc(page: Any) -> Any:
    return pane(page).locator(".lv-search-desc")


def status(page: Any) -> Any:
    return pane(page).locator(".lv-mcp-status")


def reasons(page: Any) -> Any:
    return pane(page).locator(".lv-mcp-error")


def advanced(page: Any) -> Any:
    return pane(page).locator(".lv-cfg-advanced")


def said(page: Any) -> Any:
    return advanced(page).locator(".lv-cfg-advanced-set")


def unfold(page: Any) -> None:
    advanced(page).locator("summary").click()
    expect(advanced(page)).to_have_attribute("open", "")


def key_input(page: Any) -> Any:
    return pane(page).locator(".lv-cfg-key-edit input")


def key_button(page: Any, name: str) -> Any:
    return (
        pane(page).locator(".lv-cfg-key").get_by_role("button", name=name, exact=True)
    )


def answers(page: Any, answer: dict[str, Any]) -> None:
    """From now on, a connection test is answered with ``answer``."""
    page.route(at(TEST), lambda route: route.fulfill(json=answer))


def probes(page: Any) -> list[Any]:
    """Every connection test the page asks for from now on."""
    out: list[Any] = []
    page.on("request", lambda r: out.append(r) if r.url.endswith(TEST) else None)
    return out


def until(page: Any, done: Callable[[], bool]) -> None:
    """Give the page turns (no sleeping) until ``done()`` holds: a route's
    handler runs while this side waits on the page."""
    for _ in range(500):
        if done():
            return
        page.evaluate("() => new Promise((r) => setTimeout(r, 0))")
    raise AssertionError("it never came")


def saving(page: Any) -> Any:
    return page.expect_response(
        lambda r: r.url.endswith(PUT) and r.request.method == "PUT"
    )


def search(page: Any, site: Site) -> dict[str, Any]:
    return saved(page, site)["search"]


def open_search(page: Any) -> None:
    open_settings(page, "Web search")
    expect(segment(pane(page), STRIP)).to_be_visible()


# ---- what is drawn ----------------------------------------------------------------


def test_search_starts_on_auto_and_says_which_service_answered(
    page: Any, site: Site
) -> None:
    answers(
        page,
        {
            "ok": True,
            "service": "Exa",
            "skipped": [{"service": "Parallel", "error": "refused by the exit"}],
        },
    )
    asked = probes(page)
    load(page, site.url)
    open_search(page)
    expect(pane(page).locator(".lv-cfg-pane-title")).to_have_text("Web search")
    expect(pane(page).get_by_role("note")).to_have_count(0)
    expect(segment(pane(page), STRIP).locator(".lv-seg-btn")).to_have_text(
        ["Auto", "Parallel", "Exa", "Tavily", "Off"]
    )
    expect(checked(pane(page), STRIP)).to_have_text("Auto")
    expect(desc(page)).to_have_text(AUTO)
    expect(status(page)).to_have_text("Available · answered by Exa")
    expect(status(page)).to_have_class(re.compile(r"\blv-mcp-status-ok\b"))
    # Why the one before it was passed over: quietly, it answered after all.
    expect(reasons(page)).to_have_text(["Parallel: refused by the exit"])
    expect(reasons(page)).to_have_class(re.compile(r"\blv-mcp-error-muted\b"))
    assert [r.post_data_json for r in asked] == [{}]  # what is saved
    # Folded: nothing set inside; no key under Auto.
    expect(advanced(page)).not_to_have_attribute("open", "")
    expect(said(page)).to_have_text("All defaults")
    unfold(page)
    expect(pane(page).get_by_text("API key", exact=True)).to_be_hidden()
    expect(segment(pane(page), "System proxy").locator(".lv-seg-btn")).to_have_text(
        ["Default", "Direct", "Use proxy"]
    )
    expect(checked(pane(page), "System proxy")).to_have_text("Default")


def test_while_a_test_runs_it_says_so(page: Any, site: Site) -> None:
    release = held(page, at(TEST), stub=True)  # never the live service
    load(page, site.url)
    open_search(page)
    expect(status(page)).to_have_text("Testing…")
    expect(status(page)).to_have_class(re.compile(r"\blv-mcp-status-testing\b"))
    release()
    expect(status(page)).to_have_text("Available · answered by Parallel")


# ---- picking a service --------------------------------------------------------------


def test_a_service_picked_is_saved_described_and_tested(page: Any, site: Site) -> None:
    load(page, site.url)
    open_search(page)
    expect(status(page)).to_have_text("Available · answered by Parallel")
    sent = writes_to(page, PUT)
    asked = probes(page)
    answers(page, {"ok": True, "service": "Tavily", "skipped": []})
    with saving(page):
        pick(pane(page), STRIP, "Tavily")
    assert bodies(sent) == [{"provider": "tavily"}]
    expect(desc(page)).to_have_text(
        "No key needed for a small allowance shared by everyone behind the same "
        "exit; add an API key once it runs out. Your searches go to Tavily."
    )
    expect(status(page)).to_have_text("Available")  # one service: no "answered by"
    assert len(asked) == 1
    assert search(page, site)["provider"] == "tavily"
    reopen(page, "Web search")
    expect(checked(pane(page), STRIP)).to_have_text("Tavily")
    expect(desc(page)).to_contain_text("Your searches go to Tavily.")
    unfold(page)
    expect(pane(page).get_by_text("API key", exact=True)).to_be_visible()


def test_off_asks_no_service_and_folds_nothing_away(page: Any, site: Site) -> None:
    load(page, site.url)
    open_search(page)
    expect(status(page)).to_have_text("Available · answered by Parallel")
    asked = probes(page)
    sent = writes_to(page, PUT)
    with saving(page):
        pick(pane(page), STRIP, "Off")
    assert bodies(sent) == [{"provider": "off"}]
    expect(desc(page)).to_have_text(
        "The model can’t search the web, but can still open a URL it is given. "
        "Another search service can be added in MCP."
    )
    expect(status(page)).to_be_hidden()
    expect(advanced(page)).to_be_hidden()
    settled(page)
    assert asked == []
    reopen(page, "Web search")
    expect(checked(pane(page), STRIP)).to_have_text("Off")
    expect(status(page)).to_be_hidden()
    assert asked == []


def test_a_failing_service_says_why(page: Any, site: Site) -> None:
    answers(
        page,
        {
            "ok": False,
            "service": None,
            "skipped": [
                {"service": "Parallel", "error": "timed out"},
                {"service": "Exa", "error": "refused"},
                {"service": "Tavily", "error": "401 unauthorized"},
            ],
        },
    )
    load(page, site.url)
    open_search(page)
    expect(status(page)).to_have_text("Can’t connect")
    expect(status(page)).to_have_class(re.compile(r"\blv-mcp-status-fail\b"))
    expect(reasons(page)).to_have_text(
        ["Parallel: timed out", "Exa: refused", "Tavily: 401 unauthorized"]
    )
    expect(reasons(page).first).not_to_have_class(re.compile(r"\blv-mcp-error-muted\b"))
    # One service: its reason alone.
    answers(
        page,
        {
            "ok": False,
            "service": None,
            "skipped": [{"service": "Tavily", "error": "401"}],
        },
    )
    with saving(page):
        pick(pane(page), STRIP, "Tavily")
    expect(reasons(page)).to_have_text(["401"])
    # A test that could not be asked at all says why too.
    refuse(page, TEST, "the server is gone", status=502)
    reopen(page, "Web search")
    expect(status(page)).to_have_text("Can’t connect")
    expect(reasons(page)).to_have_text(["the server is gone"])


# ---- the key and the proxy ----------------------------------------------------------


def test_a_services_key_is_saved_shown_masked_replaced_and_cleared(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_search(page)
    with saving(page):
        pick(pane(page), STRIP, "Tavily")
    unfold(page)
    expect(key_input(page)).to_have_attribute("type", "password")
    expect(key_input(page)).to_have_attribute("placeholder", "Not set")
    expect(key_button(page, "Keep current")).to_have_count(0)  # nothing to keep
    sent = writes_to(page, PUT)
    key_button(page, "Save").click()  # nothing typed: nothing sent
    settled(page)
    assert sent == []
    key_input(page).fill(f"  {KEY}  ")
    with saving(page):
        key_button(page, "Save").click()
    assert bodies(sent) == [{"provider": "tavily", "api_key": KEY}]
    expect(pane(page).locator(".lv-cfg-key-mask")).to_have_text("Set · tvl…1234")
    assert search(page, site)["keys"]["tavily"] == {"set": True, "hint": "tvl…1234"}
    advanced(page).locator("summary").click()  # folded, it says what is set
    expect(said(page)).to_have_text("key saved")
    unfold(page)
    # Replace offers the field again, and Keep current takes it back.
    key_button(page, "Replace").click()
    expect(key_input(page)).to_be_focused()
    expect(key_input(page)).to_have_value("")
    key_input(page).fill("half typed")
    key_button(page, "Keep current").click()
    expect(pane(page).locator(".lv-cfg-key-mask")).to_have_text("Set · tvl…1234")
    assert len(sent) == 1
    # Enter in the field saves a replacement.
    key_button(page, "Replace").click()
    key_input(page).fill("tvly-other-5678")
    with saving(page):
        key_input(page).press("Enter")
    assert bodies(sent)[-1] == {"provider": "tavily", "api_key": "tvly-other-5678"}
    expect(pane(page).locator(".lv-cfg-key-mask")).to_have_text("Set · tvl…5678")
    with saving(page):
        key_button(page, "Clear").click()
    assert bodies(sent)[-1] == {"provider": "tavily", "api_key": ""}
    expect(key_input(page)).to_be_visible()
    assert search(page, site)["keys"] == {}


def test_keep_current_by_keyboard_puts_focus_back_on_replace(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_search(page)
    with saving(page):
        pick(pane(page), STRIP, "Tavily")
    unfold(page)
    key_input(page).fill(KEY)
    with saving(page):
        key_button(page, "Save").click()
    sent = writes_to(page, PUT)
    key_button(page, "Replace").press("Enter")
    expect(key_input(page)).to_be_focused()
    key_button(page, "Keep current").focus()
    key_button(page, "Keep current").press("Enter")
    expect(pane(page).locator(".lv-cfg-key-mask")).to_have_text("Set · tvl…1234")
    # Not Clear, where a second Enter would wipe the key unasked.
    expect(key_button(page, "Replace")).to_be_focused()
    page.keyboard.press("Enter")  # the button that opened the field, again
    expect(key_input(page)).to_be_focused()
    settled(page)
    assert sent == []
    assert search(page, site)["keys"]["tavily"]["set"] is True
    # A key saved by keyboard leaves focus on Replace too.
    key_input(page).fill("tvly-other-5678")
    with saving(page):
        key_input(page).press("Enter")
    expect(pane(page).locator(".lv-cfg-key-mask")).to_have_text("Set · tvl…5678")
    expect(key_button(page, "Replace")).to_be_focused()


def test_a_key_half_typed_is_not_carried_to_another_service(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_search(page)
    with saving(page):
        pick(pane(page), STRIP, "Tavily")
    unfold(page)
    key_input(page).fill("meant for tavily")
    with saving(page):
        pick(pane(page), STRIP, "Exa")
    expect(key_input(page)).to_have_value("")
    expect(desc(page)).to_contain_text("Your searches go to Exa.")


def test_the_proxy_route_is_saved_as_picked(page: Any, site: Site) -> None:
    load(page, site.url)
    open_search(page)
    unfold(page)
    sent = writes_to(page, PUT)
    with saving(page):
        pick(pane(page), "System proxy", "Direct")
    assert bodies(sent) == [{"trust_env": False}]
    assert search(page, site)["trust_env"] is False
    advanced(page).locator("summary").click()
    expect(said(page)).to_have_text("Direct")
    reopen(page, "Web search")
    expect(said(page)).to_have_text("Direct")
    unfold(page)
    expect(checked(pane(page), "System proxy")).to_have_text("Direct")
    with saving(page):
        pick(pane(page), "System proxy", "Default")
    assert bodies(sent)[-1] == {"trust_env": None}
    assert search(page, site)["trust_env"] is None


def test_the_proxy_radios_carry_their_values(page: Any, site: Site) -> None:
    load(page, site.url)
    open_search(page)
    unfold(page)
    radios = segment(pane(page), "System proxy").locator("input")
    expect(radios).to_have_count(3)
    for i, value in enumerate(("default", "off", "on")):
        expect(radios.nth(i)).to_have_attribute("value", value)


# ---- refusals and late answers ----------------------------------------------------


def test_a_refused_pick_says_why_and_shows_the_saved_one(page: Any, site: Site) -> None:
    load(page, site.url)
    open_search(page)
    refuse(page, PUT, "searching is switched off here")
    pick(pane(page), STRIP, "Exa")
    toasted(page, "searching is switched off here", error=True)
    expect(checked(pane(page), STRIP)).to_have_text("Auto")
    expect(desc(page)).to_have_text(AUTO)
    assert search(page, site)["provider"] == "auto"


def test_an_older_tests_answer_is_dropped(page: Any, site: Site) -> None:
    waiting: list[Any] = []
    page.route(at(TEST), lambda route: waiting.append(route))
    load(page, site.url)
    open_search(page)
    expect(status(page)).to_have_text("Testing…")
    until(page, lambda: len(waiting) == 1)
    with saving(page):
        pick(pane(page), STRIP, "Tavily")
    until(page, lambda: len(waiting) == 2)
    waiting[1].fulfill(json={"ok": True, "service": "Tavily", "skipped": []})
    expect(status(page)).to_have_text("Available")
    with page.expect_response(lambda r: r.url.endswith(TEST)):
        waiting[0].fulfill(
            json={
                "ok": False,
                "service": None,
                "skipped": [{"service": "", "error": "x"}],
            }
        )
    settled(page)
    expect(status(page)).to_have_text("Available")
    expect(reasons(page)).to_have_count(0)


def test_picks_are_saved_one_at_a_time_in_the_order_made(page: Any, site: Site) -> None:
    load(page, site.url)
    open_search(page)
    sent = writes_to(page, PUT)
    release = held(page, at(PUT))
    pick(pane(page), STRIP, "Exa")
    pick(pane(page), STRIP, "Tavily")
    settled(page)
    assert bodies(sent) == [{"provider": "exa"}]
    with page.expect_response(
        lambda r: (
            r.url.endswith(PUT) and r.request.post_data_json == {"provider": "tavily"}
        )
    ):
        release()
    assert search(page, site)["provider"] == "tavily"
    expect(checked(pane(page), STRIP)).to_have_text("Tavily")
    expect(desc(page)).to_contain_text("Your searches go to Tavily.")
    assert error_toasts(page) == []


def test_a_pick_saved_behind_a_refused_one_is_shown_as_saved(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_search(page)
    release = hold_first(page, PUT, status=400, message="not this one")
    pick(pane(page), STRIP, "Exa")
    pick(pane(page), STRIP, "Tavily")
    release(2)
    toasted(page, "not this one", error=True)
    assert search(page, site)["provider"] == "tavily"
    expect(checked(pane(page), STRIP)).to_have_text("Tavily")
    expect(desc(page)).to_contain_text("Your searches go to Tavily.")
    assert error_toasts(page) == ["not this one"]


def test_a_pick_answered_after_leaving_the_tab_is_kept(page: Any, site: Site) -> None:
    load(page, site.url)
    open_search(page)
    release = held(page, at(PUT))
    pick(pane(page), STRIP, "Exa")
    go_to(page, "General")
    release()
    assert search(page, site)["provider"] == "exa"
    go_to(page, "Web search")
    expect(checked(pane(page), STRIP)).to_have_text("Exa")
    assert error_toasts(page) == []


def test_a_read_only_config_says_so_and_offers_nothing_to_change(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    config = config_file(search={"provider": "tavily"})
    with (
        serve(tmp_path, config, read_only=True) as ro,
        settings_page(browser, ro) as page,
    ):
        load(page, ro.url)
        open_search(page)
        expect(pane(page).get_by_role("note")).to_contain_text(
            "config.json isn't writable"
        )
        unfold(page)
        for group in (STRIP, "System proxy"):
            radios = segment(pane(page), group).locator("input")
            expect(radios.first).to_be_visible()
            for radio in radios.all():
                expect(radio).to_be_disabled()
        expect(key_input(page)).to_be_disabled()
        expect(key_button(page, "Save")).to_be_disabled()
        expect(status(page)).to_have_text("Available")  # a test is no write
        assert search(page, ro)["provider"] == "tavily"
