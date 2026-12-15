"""``create_app(agent, settings_dir=)`` in a real browser: the first-run
setup, Settings → Models and the model chip, and none of the assistant's
settings. The model points at a closed port and no message is sent, so no
model is ever called. Skipped without ``playwright``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lovia.web.config.storage import display_path

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
    new_page,
    serving,
)
from ._settings_site import CLOSED, SLOW, close_settings, open_settings, pane
from .test_models_pane import CHIP, add_model, button, labelled
from .test_settings_shell import rail, selected

pytestmark = pytest.mark.browser
APP = Path(__file__).with_name("settings_dir_app.py")
TABS = ["General", "Appearance", "|", "Models", "|", "About"]


def test_the_first_model_starts_the_agent_and_settings_has_models_only(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    db, home = str(tmp_path / "chat.db"), str(tmp_path / "settings")
    command = lambda port: [str(APP), str(port), db, home]  # noqa: E731
    with serving(command, tmp_path) as url, new_page(browser) as page:
        page.set_default_timeout(SLOW)
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        failed: list[str] = []
        page.on("response", lambda r: failed.append(r.url) if r.status >= 400 else None)
        load(page, url)
        hero = page.locator("#transcript .lv-setup-hero")
        expect(hero.locator("h2")).to_have_text("Connect your first model")
        # Not lovia's assistant, and not lovia's home.
        expect(hero.locator("p")).to_contain_text("A model endpoint is needed to chat.")
        expect(hero.locator(".lv-setup-hero-alt")).to_have_text(
            f"Or hand-edit {display_path(Path(home) / 'config.json')}"
        )
        expect(page.locator(CHIP)).to_have_text("Set up a model")
        hero.get_by_role("button", name="Configure a model").click()
        expect(selected(page)).to_have_text("Models")
        assert rail(page) == TABS
        add_model(page)
        labelled(page, "Base URL").fill(CLOSED)
        labelled(page, "Model ID").fill("first-1")
        labelled(page, "Display name").fill("First")
        button(page, "Save").click()
        # The agent is up: the page starts over as a chat, on that model.
        expect(page.locator(CHIP)).to_have_text("First")
        expect(hero).to_have_count(0)
        open_settings(page)
        assert rail(page) == TABS
        # This browser's rows only: no Keep awake, no System proxy. serve()
        # on loopback pairs browsers: this one pairs others.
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
        open_settings(page, "About")
        expect(pane(page).locator(".lv-cfg-about-label")).to_have_text(
            ["Version", "Config file", "Documentation"]
        )
        expect(pane(page).locator(".lv-cfg-footnote")).to_have_count(0)
        assert failed == []
        assert errors == []
