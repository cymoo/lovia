"""The Settings dialog itself in a real browser: which tabs it offers (this
browser's, the server's when it lets Settings edit its config, Memory when
the assistant has one), the tab it opens on, switching tabs, and closing it.
What each tab shows is in its own ``test_settings_*.py``.

Skipped without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
    new_page,
    serving,
)
from ._settings_site import (
    Site,
    close_settings,
    config_file,
    dialog,
    go_to,
    open_settings,
    pane,
    serve,
    settings_page,
)

pytestmark = pytest.mark.browser

EVERY_TAB = [
    "General",
    "Appearance",
    "Extensions",
    "|",
    "Models",
    "Assistant",
    "Skills",
    "MCP",
    "Web search",
    "Voice input",
    "Memory",
    "|",
    "About",
]
APP = Path(__file__).with_name("extension_app.py")  # an embedder's: no Settings


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serve(tmp_path_factory.mktemp("settings-shell"), config_file()) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        yield fresh


def rail(page: Any) -> list[str]:
    """The rail as drawn: each tab's name, "|" for a separator."""
    return page.evaluate(
        """() => [...document.querySelector('.lv-settings-rail').children].map(
            (n) => n.getAttribute('role') === 'tab' ? n.textContent : '|')"""
    )


def selected(page: Any) -> Any:
    return page.locator('.lv-settings-rail [role=tab][aria-selected="true"]')


def open_from_module(page: Any, *args: Any) -> None:
    """Call ``openSettings(...args)`` as the page's own code does."""
    page.evaluate(
        """async (args) => {
            const main = document.querySelector('script[src$="js/main.js"]').src;
            const mod = await import(new URL('settings/settings.js', main).href);
            mod.openSettings(...args);
        }""",
        list(args),
    )
    expect(dialog(page)).to_be_visible()


# What each tab's pane shows first, to know it is the one drawn.
SHOWS = {
    "General": ("label.lv-settings-row", "Language"),
    "Appearance": (".lv-settings-row-theme", "Theme"),
    "Memory": (".lv-memory-pane .lv-memory-hint", "Durable facts about you"),
    "Models": (".lv-cfg-pane-title", "Models"),
    "Assistant": (".lv-cfg-pane-title", "Assistant"),
    "Skills": (".lv-cfg-pane-title", "Skill directories"),
    "MCP": (".lv-cfg-pane-title", "MCP"),
    "Web search": (".lv-cfg-pane-title", "Web search"),
    "Voice input": (".lv-cfg-pane-title", "Voice input"),
    "Extensions": (".lv-cfg-pane-title", "Extensions"),
    "About": (".lv-cfg-pane-title", "About"),
}


def shows(page: Any, tab: str) -> None:
    sel, text = SHOWS[tab]
    expect(pane(page).locator(sel).first).to_contain_text(text)
    expect(pane(page)).to_have_attribute("aria-labelledby", f"settings-tab-{_id(tab)}")


def _id(tab: str) -> str:
    return {"Web search": "search", "Voice input": "voice"}.get(tab, tab.lower())


# ---- the tabs ---------------------------------------------------------------------


def test_settings_opens_on_general_with_every_tab_in_three_groups(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page)
    expect(dialog(page).locator(".lv-settings-head h3")).to_have_text("Settings")
    assert rail(page) == EVERY_TAB
    expect(selected(page)).to_have_text("General")
    expect(selected(page)).to_have_class("lv-settings-rail-item lv-active")
    for tab in page.locator(".lv-settings-rail [role=tab]").all():
        expect(tab).to_have_attribute("aria-controls", "settings-pane")
    expect(pane(page)).to_have_attribute("role", "tabpanel")
    shows(page, "General")


def test_a_tab_shows_its_pane_and_is_the_only_one_selected(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page)
    tabs = [t for t in EVERY_TAB if t != "|"]
    for name in [*tabs[1:], "General"]:
        go_to(page, name)
        expect(selected(page)).to_have_count(1)
        expect(selected(page)).to_have_text(name)
        expect(page.locator(".lv-settings-rail .lv-active")).to_have_text(name)
        shows(page, name)


def test_a_tab_switch_scrolls_the_pane_back_to_its_top(page: Any, site: Site) -> None:
    page.set_viewport_size({"width": 1200, "height": 500})  # Assistant overflows
    load(page, site.url)
    open_settings(page, "Assistant")
    expect(pane(page).get_by_text("Capabilities")).to_be_visible()
    top = page.evaluate(
        """() => {
            const p = document.getElementById('settings-pane');
            p.scrollTop = p.scrollHeight;
            return p.scrollTop;
        }"""
    )
    assert top > 0, "the pane does not scroll: the test proves nothing"
    # To a pane long enough to keep a scroll position of its own.
    go_to(page, "Appearance")
    shows(page, "Appearance")
    at = page.evaluate(
        """() => {
            const p = document.getElementById('settings-pane');
            return [p.scrollTop, p.scrollHeight - p.clientHeight];
        }"""
    )
    assert at[1] > 0, "Appearance does not scroll: the test proves nothing"
    assert at[0] == 0


def test_settings_closes_by_its_button_by_escape_and_by_the_backdrop(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page, "About")
    close_settings(page)
    # It opens on General again, not on the tab it was left on.
    open_settings(page)
    expect(selected(page)).to_have_text("General")
    go_to(page, "Appearance")
    page.keyboard.press("Escape")
    expect(dialog(page)).to_have_count(0)
    open_settings(page)
    # Pressed and released outside the dialog's box.
    page.mouse.click(5, 5)
    expect(dialog(page)).to_have_count(0)
    # A press that starts inside (a text selection, say) doesn't close it.
    open_settings(page, "Memory")
    box = pane(page).locator("#memory-editor").bounding_box()
    page.mouse.move(box["x"] + 5, box["y"] + 5)
    page.mouse.down()
    page.mouse.move(5, 5)
    page.mouse.up()
    expect(dialog(page)).to_have_count(1)


def test_the_model_chip_opens_settings_on_models(page: Any, site: Site) -> None:
    load(page, site.url)
    page.click("#model-chip")
    page.get_by_role("button", name="Manage models…").click()
    expect(selected(page)).to_have_text("Models")
    shows(page, "Models")


def test_opening_on_a_tab_by_its_id_and_on_general_for_one_not_offered(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_from_module(page, "about")
    expect(selected(page)).to_have_text("About")
    shows(page, "About")
    close_settings(page)
    open_from_module(page, "voice")
    expect(selected(page)).to_have_text("Voice input")
    close_settings(page)
    open_from_module(page, "nonsense")
    expect(selected(page)).to_have_text("General")
    shows(page, "General")


def test_without_memory_there_is_no_memory_tab(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    config = config_file(assistant={"memory": False})
    with serve(tmp_path, config) as site, settings_page(browser, site) as page:
        load(page, site.url)
        open_settings(page)
        assert rail(page) == [t for t in EVERY_TAB if t != "Memory"]
        close_settings(page)
        open_from_module(page, "memory")
        expect(selected(page)).to_have_text("General")


def test_a_server_without_settings_offers_this_browsers_tabs_and_about(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    command = lambda port: [str(APP), str(port), str(tmp_path / "chat.db")]  # noqa: E731
    with serving(command, tmp_path) as url, new_page(browser) as page:
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        load(page, url)
        open_settings(page)
        assert rail(page) == ["General", "Appearance", "|", "About"]
        expect(selected(page)).to_have_text("General")
        # This browser's rows only: nothing of the server's, but the
        # pairing serve() keeps on loopback.
        expect(pane(page).locator(".lv-settings-label")).to_have_text(
            [
                "Language",
                "Enter key",
                "Desktop notifications",
                "Sound",
                "Pair another browser",
            ]
        )
        close_settings(page)
        open_from_module(page, "models")
        expect(selected(page)).to_have_text("General")
        assert errors == []
