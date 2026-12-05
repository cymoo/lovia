"""The line over the composer while the chat's project names MCP servers in
its own ``.mcp.json`` that nobody has turned on or off yet
(``settings/project-mcp.js``): when it shows and with what count, where its
Review button goes, and when it is asked again.

``lovia web`` on a model stub in this process (``_toast_pmcp_site.py``),
in ``ws`` with ``other`` on its list of directories. Skipped without
``playwright``.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import (
    Site,
    chat,
    config,
    idle,
    open_app,
    send,
    serving_agents,
    serving_site,
    settle,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)
from ._toast_pmcp_site import (
    Model,
    Step,
    fresh_model,  # noqa: F401  (a fixture)
    mcp_file,
    model,  # noqa: F401  (a fixture)
)

pytestmark = pytest.mark.browser
NOTE = "#mcp-pending"
LISTING = "**/api/config/project/mcp?*"
SETTINGS = "dialog.lv-dialog-xl"
# Two servers waiting, and one the file itself turns off: not counted.
PENDING = {
    "alpha": {"command": "nope-alpha"},
    "beta": {"command": "nope-beta", "args": ["x"]},
    "gone": {"command": "nope-gone", "disabled": True},
}


def says(n: int) -> str:
    servers = "1 MCP server" if n == 1 else f"{n} MCP servers"
    return f"This project’s .mcp.json names {servers} you haven’t turned on or off"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("pmcp"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    # No project file and no decision is left from another test.
    for d in (site.ws, site.other):
        mcp_file(d, None)
    (site.home / "mcp-projects.json").unlink(missing_ok=True)
    with new_page(browser) as fresh:
        errors: list = []
        fresh.on("pageerror", lambda e: errors.append(str(e)))
        yield fresh
        assert errors == []


def note(page: Any) -> Any:
    return page.locator(NOTE)


def review(page: Any) -> Any:
    return note(page).get_by_role("button", name="Review")


def opened(page: Any, site: Site, chat_id: Any = None) -> None:
    """Open the page (on ``chat_id``) and wait for the project's listing."""
    with page.expect_response(LISTING):
        open_app(page, site.url, chat_id)
    settle(page)


def two_chats(site: Site) -> dict:
    """ "In ws" and "In other", each in that directory; their ids."""
    return site.chats(
        chat("In ws", root=site.ws),
        chat("In other", root=site.other),
    )


def decide(site: Site, root: str, name: str, on: bool) -> None:
    site.api(
        "PUT",
        "/api/config/project/mcp",
        {"root": root, "source": "project", "name": name, "on": on},
    )


def test_the_note_counts_the_servers_waiting_for_a_decision(
    page: Any, site: Site
) -> None:
    mcp_file(site.ws, PENDING)
    opened(page, site)
    shown = note(page)
    expect(shown).to_be_visible()
    expect(shown).to_have_attribute("role", "status")
    expect(shown.locator(".lv-composer-note-text")).to_have_text(says(2))
    expect(shown.locator("svg")).to_have_count(1)  # the server icon, first
    assert shown.evaluate("n => n.firstElementChild.tagName") == "svg"
    expect(review(page)).to_be_visible()


def test_a_server_decided_either_way_is_no_longer_counted(
    page: Any, site: Site
) -> None:
    mcp_file(site.ws, PENDING)
    decide(site, site.ws, "alpha", True)
    opened(page, site)
    expect(note(page).locator(".lv-composer-note-text")).to_have_text(says(1))


@pytest.mark.parametrize(
    "servers",
    [
        None,  # no file
        {},  # a file naming none
        {"gone": {"command": "nope", "disabled": True}},  # turned off in the file
        {"unset": {"command": "${LOVIA_TEST_NOT_SET_ANYWHERE}"}},  # can't be used
        {"bad": {"url": 5}},  # not a server
    ],
)
def test_no_note_without_a_server_waiting(page: Any, site: Site, servers: Any) -> None:
    mcp_file(site.ws, servers)
    opened(page, site)
    expect(note(page)).to_be_hidden()
    expect(note(page)).to_be_empty()


def test_no_note_once_every_server_is_decided(page: Any, site: Site) -> None:
    mcp_file(site.ws, PENDING)
    decide(site, site.ws, "alpha", True)
    decide(site, site.ws, "beta", False)
    opened(page, site)
    expect(note(page)).to_be_hidden()


def test_review_opens_settings_mcp_on_the_chats_project(page: Any, site: Site) -> None:
    ids = two_chats(site)
    mcp_file(site.other, PENDING)
    opened(page, site, ids["In other"])
    expect(note(page).locator(".lv-composer-note-text")).to_have_text(says(2))
    review(page).click()
    dialog = page.locator(SETTINGS)
    expect(dialog).to_be_visible()
    expect(page.get_by_role("tab", name="MCP", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    pane = page.locator("#settings-pane")
    scope = pane.get_by_role("radiogroup", name="Scope", exact=True)
    expect(scope.locator(".lv-seg-btn:has(input:checked)")).to_have_text("One project")
    expect(pane.locator(".lv-mcp-intro").first).to_contain_text(
        "The servers chats in “other” can use."
    )
    for name in ("alpha", "beta"):
        expect(
            pane.get_by_role("switch", name=f"Use {name} in this project")
        ).to_be_visible()


def test_the_note_follows_the_chat_and_the_workspace(page: Any, site: Site) -> None:
    ids = two_chats(site)
    mcp_file(site.ws, PENDING)
    opened(page, site, ids["In ws"])
    expect(note(page)).to_be_visible()
    with page.expect_response(LISTING):
        page.evaluate("id => window.lovia.openSession(id)", ids["In other"])
    expect(note(page)).to_be_hidden()
    with page.expect_response(LISTING):
        page.evaluate("id => window.lovia.openSession(id)", ids["In ws"])
    expect(note(page).locator(".lv-composer-note-text")).to_have_text(says(2))
    # A new chat opens where the last one was; another folder picked for it
    # is asked about in turn.
    page.evaluate("() => window.lovia.newChat()")
    expect(note(page)).to_be_visible()
    with page.expect_response(LISTING) as answer:
        page.locator("#workspace-chip").click()
        page.get_by_role("menu").get_by_role("menuitemradio", name="other").click()
    assert "root=" in answer.value.url and "session_id=" not in answer.value.url
    expect(note(page)).to_be_hidden()
    with page.expect_response(LISTING):
        page.locator("#workspace-chip").click()
        page.get_by_role("menu").get_by_role("menuitemradio", name="ws").click()
    expect(note(page)).to_be_visible()


def test_the_note_is_asked_again_when_a_run_ends(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    ids = two_chats(site)
    opened(page, site, ids["In ws"])
    expect(note(page)).to_be_hidden()
    gate = threading.Event()
    model.steps = [Step(text="Wrote it.", gate=gate)]
    send(page, "Add an MCP server")
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
    mcp_file(site.ws, PENDING)  # as the run might have
    with page.expect_response(LISTING):
        gate.set()
        idle(page)
    expect(note(page).locator(".lv-composer-note-text")).to_have_text(says(2))


def test_the_note_is_asked_again_after_settings_switches_a_server(
    page: Any, site: Site
) -> None:
    mcp_file(site.ws, PENDING)
    opened(page, site)
    expect(note(page).locator(".lv-composer-note-text")).to_have_text(says(2))
    review(page).click()
    pane = page.locator("#settings-pane")
    with page.expect_response(
        lambda r: r.request.method == "GET" and "/project/mcp?" in r.url
    ):
        with page.expect_response(lambda r: r.request.method == "PUT"):
            pane.get_by_role("switch", name="Use alpha in this project").click()
    page.get_by_role("button", name="Close").click()
    expect(page.locator(SETTINGS)).to_have_count(0)
    expect(note(page).locator(".lv-composer-note-text")).to_have_text(says(1))
    review(page).click()
    with page.expect_response(
        lambda r: r.request.method == "GET" and "/project/mcp?" in r.url
    ):
        with page.expect_response(lambda r: r.request.method == "PUT"):
            page.locator("#settings-pane").get_by_role(
                "switch", name="Use beta in this project"
            ).click()
    page.get_by_role("button", name="Close").click()
    expect(note(page)).to_be_hidden()


def test_an_older_slower_answer_is_dropped(page: Any, site: Site) -> None:
    ids = two_chats(site)
    mcp_file(site.ws, PENDING)
    opened(page, site, ids["In other"])
    expect(note(page)).to_be_hidden()
    release = held(page, f"**/api/config/project/mcp?session_id={ids['In ws']}")
    page.evaluate("id => window.lovia.openSession(id)", ids["In ws"])
    expect(page.locator("#chat-title")).to_have_text("In ws")
    with page.expect_response(LISTING):
        page.evaluate("id => window.lovia.openSession(id)", ids["In other"])
    expect(page.locator("#chat-title")).to_have_text("In other")
    release()  # "In ws"'s answer, with two servers waiting, comes last
    expect(note(page)).to_be_hidden()


def asked_nothing(page: Any, url: str) -> None:
    """Open ``url`` and expect no question about a project's servers."""
    asked: list = []
    page.on(
        "request", lambda r: asked.append(r.url) if "/project/mcp" in r.url else None
    )
    open_app(page, url)
    settle(page)
    expect(note(page)).to_be_hidden()
    assert asked == []


def test_nothing_is_asked_before_a_model_is_configured(
    browser: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    with serving_site(tmp_path, None) as unconfigured:
        mcp_file(unconfigured.ws, PENDING)
        with new_page(browser) as fresh:
            asked_nothing(fresh, unconfigured.url)
            # The first-run setup shows instead.
            expect(fresh.locator("#transcript")).to_contain_text(
                re.compile(r"model", re.I)
            )


def test_nothing_is_asked_where_the_page_has_no_settings(
    browser: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    with serving_agents(tmp_path) as url:
        with new_page(browser) as fresh:
            asked_nothing(fresh, url)
