"""Settings → About in a real browser: the version, where the server keeps
its config, chat history and memory (where Settings edits that config), and
the link to the documentation.

Skipped without ``playwright`` (``_harness.py`` says what runs where).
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
    new_page,
    serving,
)
from ._settings_site import (
    Site,
    call,
    config_file,
    open_settings,
    pane,
    serve,
    settings_page,
)

pytestmark = pytest.mark.browser

APP = Path(__file__).with_name("extension_app.py")  # an embedder's: no Settings
NOTE = "config.json"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serve(tmp_path_factory.mktemp("settings-about"), config_file()) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with settings_page(browser, site) as fresh:
        yield fresh


def labels(page: Any) -> Any:
    return pane(page).locator(".lv-cfg-about-label")


def value(page: Any, label: str) -> Any:
    row = (
        pane(page)
        .locator(".lv-cfg-about-row")
        .filter(has=page.locator(".lv-cfg-about-label", has_text=label))
    )
    return row.locator(".lv-cfg-about-value, .lv-cfg-about-link")


def docs_link(page: Any) -> Any:
    return pane(page).get_by_role("link", name="github.com/cymoo/lovia")


def test_about_names_the_version_and_where_everything_is_kept(
    page: Any, site: Site
) -> None:
    scope = call(site, "GET", "/api/config")["scope"]
    version = call(site, "GET", "/api/info")["version"]
    load(page, site.url)
    open_settings(page, "About")
    expect(pane(page).locator(".lv-cfg-pane-title")).to_have_text("About")
    expect(labels(page)).to_have_text(
        ["Version", "Config file", "Chat history", "Memory", "Documentation"]
    )
    expect(value(page, "Version")).to_have_text(version)
    expect(value(page, "Config file")).to_have_text(scope["label"])
    expect(value(page, "Chat history")).to_have_text(scope["history"])
    expect(value(page, "Memory")).to_have_text(scope["memory"])
    expect(docs_link(page)).to_have_attribute("href", "https://github.com/cymoo/lovia")
    expect(docs_link(page)).to_have_attribute("target", "_blank")
    expect(docs_link(page)).to_have_attribute("rel", "noreferrer")
    expect(pane(page).locator(".lv-cfg-footnote")).to_be_visible()


def test_about_opened_before_the_config_arrives_shows_it_once_it_does(
    page: Any, site: Site
) -> None:
    scope = call(site, "GET", "/api/config")["scope"]
    release = held(page, "**/api/config")
    load(page, site.url)
    open_settings(page, "About")
    expect(labels(page)).to_have_text(["Version", "Config file", "Documentation"])
    release()
    expect(labels(page)).to_have_text(
        ["Version", "Config file", "Chat history", "Memory", "Documentation"]
    )
    expect(value(page, "Config file")).to_have_text(scope["label"])
    expect(value(page, "Chat history")).to_have_text(scope["history"])


def test_a_config_not_written_yet_says_so(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    with serve(tmp_path, None) as s, settings_page(browser, s) as page:
        scope = call(s, "GET", "/api/config")["scope"]
        load(page, s.url)
        open_settings(page, "About")
        expect(value(page, "Config file")).to_have_text(
            f"{scope['label']} (not written to a file yet)"
        )


def test_memory_switched_off_is_not_listed(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    config = config_file(assistant={"memory": False})
    with serve(tmp_path, config) as s, settings_page(browser, s) as page:
        load(page, s.url)
        open_settings(page, "About")
        expect(labels(page)).to_have_text(
            ["Version", "Config file", "Chat history", "Documentation"]
        )


def test_a_server_without_settings_names_its_version_and_the_docs_only(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    command = lambda port: [str(APP), str(port), str(tmp_path / "chat.db")]  # noqa: E731
    with serving(command, tmp_path) as url, new_page(browser) as page:
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        load(page, url)
        open_settings(page, "About")
        expect(labels(page)).to_have_text(["Version", "Documentation"])
        expect(value(page, "Version")).not_to_have_text("—")
        expect(docs_link(page)).to_be_visible()
        expect(pane(page).locator(".lv-cfg-footnote")).to_have_count(0)
        assert errors == []
