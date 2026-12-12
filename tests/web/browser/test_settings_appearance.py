"""Settings → Appearance in a real browser: the theme, the accent and
background swatches, the text size, font and chat width, each applied to the
page at once and kept in this browser (shown again on reopening Settings,
applied before first paint on a reload), and Reset appearance.

Skipped without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import json
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
)
from ._settings_site import (
    Site,
    checked,
    config_file,
    open_settings,
    pane,
    pick,
    reopen,
    segment,
    serve,
    settings_page,
    wait_ready,
)

pytestmark = pytest.mark.browser

LOOKS = ("accent", "tone", "size", "font", "width")


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serve(tmp_path_factory.mktemp("settings-appearance"), config_file()) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        yield fresh


def html(page: Any) -> Any:
    return page.locator("html")


def looks_on_page(page: Any) -> dict[str, Any]:
    """The look attributes <html> carries: only those off their default."""
    return page.evaluate(
        """(looks) => Object.fromEntries(looks
            .map((k) => [k, document.documentElement.getAttribute('data-lv-' + k)])
            .filter(([, v]) => v !== null))""",
        list(LOOKS),
    )


def stored(page: Any) -> Any:
    raw = page.evaluate("() => localStorage.getItem('lovia-appearance')")
    return None if raw is None else json.loads(raw)


def theme(page: Any) -> Any:
    return pane(page).get_by_role("radiogroup", name="Theme", exact=True)


def theme_card(page: Any, name: str) -> Any:
    return theme(page).locator(".lv-look-choice", has_text=name)


def swatches(page: Any, look: str) -> Any:
    return pane(page).get_by_role("radiogroup", name=look, exact=True)


def swatch(page: Any, look: str, value: str) -> Any:
    return swatches(page, look).locator(f'.lv-look-choice[data-value="{value}"]')


def row_hint(page: Any, label: str) -> Any:
    row = (
        pane(page)
        .locator(".lv-settings-row")
        .filter(has=page.locator(".lv-settings-label", has_text=label))
    )
    return row.locator(".lv-settings-hint")


def reset_button(page: Any) -> Any:
    return pane(page).get_by_role("button", name="Reset appearance")


def reload(page: Any) -> None:
    page.reload(wait_until="domcontentloaded")
    wait_ready(page)


# ---- what is drawn ----------------------------------------------------------------


def test_appearance_shows_every_look_at_its_default(page: Any, site: Site) -> None:
    load(page, site.url)
    open_settings(page, "Appearance")
    expect(pane(page).locator(".lv-settings-label")).to_have_text(
        [
            "Theme",
            "Accent",
            "Background",
            "Message text size",
            "Message font",
            "Chat width",
        ]
    )
    expect(theme(page).locator(".lv-theme-card-name")).to_have_text(
        ["Light", "Dark", "System"]
    )
    expect(theme(page).get_by_role("radio", name="System")).to_be_checked()
    # Swatches name their choice in a tooltip; the row says the current one.
    titles = swatches(page, "Accent").locator(".lv-swatch")
    expect(titles).to_have_count(6)
    assert [titles.nth(i).get_attribute("title") for i in range(6)] == [
        "Default",
        "Blue",
        "Violet",
        "Orange",
        "Pink",
        "Graphite",
    ]
    expect(swatches(page, "Accent").locator("input:checked")).to_have_value("default")
    expect(row_hint(page, "Accent")).to_have_text("Default")
    tones = swatches(page, "Background").locator(".lv-swatch")
    assert [tones.nth(i).get_attribute("title") for i in range(3)] == [
        "Neutral",
        "Warm",
        "Cool",
    ]
    expect(row_hint(page, "Background")).to_have_text("Neutral")
    for group, options, now in (
        ("Message text size", ["Small", "Default", "Large"], "Default"),
        ("Message font", ["Sans-serif", "Serif"], "Sans-serif"),
        ("Chat width", ["Standard", "Wide"], "Standard"),
    ):
        expect(segment(pane(page), group).locator(".lv-seg-btn")).to_have_text(options)
        expect(checked(pane(page), group)).to_have_text(now)
    expect(row_hint(page, "Message font")).to_have_text(
        "For what the chat says; the interface keeps its own"
    )
    expect(row_hint(page, "Chat width")).to_have_text(
        "Wide suits chats full of code and tables"
    )
    # Nothing to reset, nothing on the page.
    expect(reset_button(page)).to_be_hidden()
    assert looks_on_page(page) == {}


# ---- each look --------------------------------------------------------------------


def test_the_theme_applies_at_once_and_is_kept(page: Any, site: Site) -> None:
    page.emulate_media(color_scheme="light")
    load(page, site.url)
    expect(html(page)).to_have_attribute("data-theme", "light")
    open_settings(page, "Appearance")
    theme_card(page, "Dark").click()
    expect(theme(page).get_by_role("radio", name="Dark")).to_be_checked()
    expect(html(page)).to_have_attribute("data-theme", "dark")
    expect(reset_button(page)).to_be_visible()
    reopen(page, "Appearance")
    expect(theme(page).get_by_role("radio", name="Dark")).to_be_checked()
    reload(page)
    expect(html(page)).to_have_attribute("data-theme", "dark")
    # System follows the system's own.
    open_settings(page, "Appearance")
    theme_card(page, "System").click()
    expect(html(page)).to_have_attribute("data-theme", "light")
    expect(reset_button(page)).to_be_hidden()
    page.emulate_media(color_scheme="dark")
    expect(html(page)).to_have_attribute("data-theme", "dark")


def test_a_swatch_applies_at_once_names_itself_and_is_kept(
    page: Any, site: Site
) -> None:
    load(page, site.url)
    open_settings(page, "Appearance")
    swatch(page, "Accent", "violet").click()
    expect(html(page)).to_have_attribute("data-lv-accent", "violet")
    expect(row_hint(page, "Accent")).to_have_text("Violet")
    expect(swatches(page, "Accent").locator("input:checked")).to_have_value("violet")
    swatch(page, "Background", "warm").click()
    expect(html(page)).to_have_attribute("data-lv-tone", "warm")
    expect(row_hint(page, "Background")).to_have_text("Warm")
    expect(reset_button(page)).to_be_visible()
    assert stored(page) == {"accent": "violet", "tone": "warm"}
    reopen(page, "Appearance")
    expect(swatches(page, "Accent").locator("input:checked")).to_have_value("violet")
    expect(row_hint(page, "Accent")).to_have_text("Violet")
    expect(row_hint(page, "Background")).to_have_text("Warm")
    # Back to the default: the attribute goes, and so does the stored entry.
    swatch(page, "Accent", "default").click()
    expect(html(page)).not_to_have_attribute("data-lv-accent", "violet")
    assert looks_on_page(page) == {"tone": "warm"}
    assert stored(page) == {"tone": "warm"}
    expect(row_hint(page, "Accent")).to_have_text("Default")


def test_size_font_and_width_apply_at_once_and_are_kept(page: Any, site: Site) -> None:
    load(page, site.url)
    open_settings(page, "Appearance")
    pick(pane(page), "Message text size", "Large")
    pick(pane(page), "Message font", "Serif")
    pick(pane(page), "Chat width", "Wide")
    expect(html(page)).to_have_attribute("data-lv-width", "wide")
    assert looks_on_page(page) == {"size": "lg", "font": "serif", "width": "wide"}
    assert stored(page) == {"size": "lg", "font": "serif", "width": "wide"}
    expect(reset_button(page)).to_be_visible()
    reload(page)
    # Applied before Settings is ever opened.
    assert looks_on_page(page) == {"size": "lg", "font": "serif", "width": "wide"}
    open_settings(page, "Appearance")
    expect(checked(pane(page), "Message text size")).to_have_text("Large")
    expect(checked(pane(page), "Message font")).to_have_text("Serif")
    expect(checked(pane(page), "Chat width")).to_have_text("Wide")
    pick(pane(page), "Message text size", "Small")
    expect(html(page)).to_have_attribute("data-lv-size", "sm")
    pick(pane(page), "Message text size", "Default")
    expect(html(page)).not_to_have_attribute("data-lv-size", "sm")
    assert stored(page) == {"font": "serif", "width": "wide"}


def test_reset_puts_every_look_and_the_theme_back(page: Any, site: Site) -> None:
    page.emulate_media(color_scheme="light")
    load(page, site.url)
    open_settings(page, "Appearance")
    theme_card(page, "Dark").click()
    swatch(page, "Accent", "orange").click()
    swatch(page, "Background", "cool").click()
    pick(pane(page), "Message text size", "Small")
    pick(pane(page), "Chat width", "Wide")
    expect(html(page)).to_have_attribute("data-lv-width", "wide")
    reset_button(page).click()
    expect(reset_button(page)).to_be_hidden()
    assert looks_on_page(page) == {}
    assert stored(page) is None
    expect(html(page)).to_have_attribute("data-theme", "light")
    # The pane is drawn anew at the defaults.
    expect(theme(page).get_by_role("radio", name="System")).to_be_checked()
    expect(swatches(page, "Accent").locator("input:checked")).to_have_value("default")
    expect(row_hint(page, "Background")).to_have_text("Neutral")
    expect(checked(pane(page), "Message text size")).to_have_text("Default")
    expect(checked(pane(page), "Chat width")).to_have_text("Standard")
    reload(page)
    assert looks_on_page(page) == {}
    expect(html(page)).to_have_attribute("data-theme", "light")


def test_reset_is_offered_for_the_theme_alone(page: Any, site: Site) -> None:
    load(page, site.url)
    open_settings(page, "Appearance")
    theme_card(page, "Light").click()
    expect(reset_button(page)).to_be_visible()
    reopen(page, "Appearance")
    expect(reset_button(page)).to_be_visible()
    reset_button(page).click()
    expect(theme(page).get_by_role("radio", name="System")).to_be_checked()
    expect(reset_button(page)).to_be_hidden()


# ---- what was kept before -------------------------------------------------------------


def test_the_old_text_size_is_carried_over_once(page: Any, site: Site) -> None:
    load(page, site.url)
    page.evaluate("() => localStorage.setItem('lovia-text-size', 'lg')")
    reload(page)
    expect(html(page)).to_have_attribute("data-lv-size", "lg")
    assert page.evaluate("() => localStorage.getItem('lovia-text-size')") is None
    assert stored(page) == {"size": "lg"}
    open_settings(page, "Appearance")
    expect(checked(pane(page), "Message text size")).to_have_text("Large")


def test_an_unknown_stored_look_is_dropped(page: Any, site: Site) -> None:
    load(page, site.url)
    page.evaluate(
        """() => localStorage.setItem('lovia-appearance',
            JSON.stringify({ accent: 'neon', width: 'wide' }))"""
    )
    reload(page)
    expect(html(page)).to_have_attribute("data-lv-width", "wide")
    expect(html(page)).not_to_have_attribute("data-lv-accent", "neon")
    open_settings(page, "Appearance")
    expect(swatches(page, "Accent").locator("input:checked")).to_have_value("default")
    expect(row_hint(page, "Accent")).to_have_text("Default")
    expect(checked(pane(page), "Chat width")).to_have_text("Wide")


# ---- who wins ---------------------------------------------------------------------


def token(page: Any, name: str, selector: str = "html") -> str:
    return page.evaluate(
        "([s, n]) => getComputedStyle(document.querySelector(s)).getPropertyValue(n).trim()",
        [selector, name],
    )


def test_a_picked_accent_beats_a_deployers_token(page: Any, site: Site) -> None:
    load(page, site.url)
    # A theme.css as `lovia web init-ui` writes it: unlayered, on :root.
    page.add_style_tag(content=":root { --lv-accent: rgb(1, 2, 3); }")
    assert token(page, "--lv-accent") == "rgb(1, 2, 3)"
    open_settings(page, "Appearance")
    swatch(page, "Accent", "blue").click()
    assert token(page, "--lv-accent") == "#2f6bd8"
    swatch(page, "Accent", "default").click()
    assert token(page, "--lv-accent") == "rgb(1, 2, 3)"


# ---- palettes ---------------------------------------------------------------------

FOLIO = """
[data-lv-palette="folio"] { --lv-accent: rgb(164, 71, 31); }
[data-theme="dark"][data-lv-palette="folio"] { --lv-accent: rgb(224, 138, 92); }
"""


def register_folio(page: Any) -> None:
    """What an extension does: its stylesheet, and the palette's name."""
    page.add_style_tag(content=FOLIO)
    page.evaluate(
        "() => { window.undoFolio = window.lovia.registerPalette('folio', { label: 'Folio' }); }"
    )


def palettes(page: Any) -> Any:
    return pane(page).get_by_role("radiogroup", name="Palette", exact=True)


def test_no_palette_row_until_one_is_registered(page: Any, site: Site) -> None:
    load(page, site.url)
    open_settings(page, "Appearance")
    expect(palettes(page)).to_have_count(0)
    register_folio(page)
    expect(palettes(page).locator(".lv-theme-card-name")).to_have_text(
        ["Default", "Folio"]
    )
    expect(palettes(page).locator("input:checked")).to_have_value("default")
    expect(row_hint(page, "Palette")).to_have_text("Default")
    # Each card is drawn in its palette's own colours, light and dark.
    card = '.lv-look-choice[data-value="folio"] .lv-palette-half'
    assert (
        token(page, "--lv-accent", f'{card}[data-theme="light"]') == "rgb(164, 71, 31)"
    )
    assert (
        token(page, "--lv-accent", f'{card}[data-theme="dark"]') == "rgb(224, 138, 92)"
    )


def test_a_palette_decides_the_colours_while_it_is_registered(
    page: Any, site: Site
) -> None:
    page.emulate_media(color_scheme="light")
    load(page, site.url)
    page.evaluate(
        "() => { window.themes = 0; window.lovia.on('theme', () => window.themes++); }"
    )
    open_settings(page, "Appearance")
    swatch(page, "Accent", "violet").click()
    register_folio(page)
    palettes(page).locator('.lv-look-choice[data-value="folio"]').click()
    expect(html(page)).to_have_attribute("data-lv-palette", "folio")
    expect(html(page)).not_to_have_attribute("data-lv-accent", "violet")
    assert token(page, "--lv-accent") == "rgb(164, 71, 31)"
    assert stored(page) == {"accent": "violet", "palette": "folio"}
    assert page.evaluate("() => window.themes") >= 2  # the accent, then the palette
    # Accent and background say who decides; nothing there shows picked.
    expect(row_hint(page, "Palette")).to_have_text("Folio")
    expect(row_hint(page, "Accent")).to_have_text("Set by the palette “Folio”")
    expect(row_hint(page, "Background")).to_have_text("Set by the palette “Folio”")
    expect(swatches(page, "Accent").locator("input:checked")).to_have_count(0)
    expect(swatches(page, "Accent").locator("input").first).to_be_disabled()

    # Its extension gone at the next start: not applied, the accent holds,
    # and the pick is kept for when it comes back.
    reload(page)
    expect(html(page)).not_to_have_attribute("data-lv-palette", "folio")
    expect(html(page)).to_have_attribute("data-lv-accent", "violet")
    assert stored(page) == {"accent": "violet", "palette": "folio"}
    register_folio(page)
    expect(html(page)).to_have_attribute("data-lv-palette", "folio")
    expect(html(page)).not_to_have_attribute("data-lv-accent", "violet")

    # Unregistered while in use: lovia's colours, the person's accent back.
    page.evaluate("() => window.undoFolio()")
    expect(html(page)).not_to_have_attribute("data-lv-palette", "folio")
    expect(html(page)).to_have_attribute("data-lv-accent", "violet")

    # Picking Default forgets it.
    register_folio(page)
    open_settings(page, "Appearance")
    palettes(page).locator('.lv-look-choice[data-value="default"]').click()
    expect(html(page)).not_to_have_attribute("data-lv-palette", "folio")
    assert stored(page) == {"accent": "violet"}
    expect(row_hint(page, "Accent")).to_have_text("Violet")
