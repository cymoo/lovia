"""Settings → MCP: the bugs of #638 the Preact rewrite (#656) left — a save
refused after going back, a switch clicked during another write, project
switches on a read-only config, an editor on a server deleted elsewhere, a
row's test across a tab switch — and the acceptance run's stale error and
lost focus. The server, the seed and the helpers are ``test_mcp_pane.py``'s.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ._harness import expect, held, load, new_page
from .test_mcp_pane import (  # noqa: F401  (browser, site, url, page: fixtures)
    MASKED,
    ROW,
    SERVERS,
    SLOW,
    _config_file,
    _probe,
    _server,
    add_server,
    browser,
    button,
    confirm,
    edit,
    editor,
    error_toasts,
    form_error,
    one_project,
    open_mcp,
    page,
    pane,
    pretty,
    project_select,
    row,
    row_button,
    saved_spec,
    settled,
    site,
    status,
    switch,
    syntax,
    title,
    toasted,
    url,
)

pytestmark = pytest.mark.browser


def test_a_save_refused_after_going_back_says_so_in_a_toast(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "files")
    # Renamed onto a server that exists: refused (409).
    editor(page).fill(pretty({"mcpServers": {"docs": MASKED["files"]}}))
    release = held(page, "**/api/config/mcp/files")
    with page.expect_request("**/api/config/mcp/files"):
        button(page, "Save").click()
    button(page, "Back").click()
    release()
    toasted(page, "Couldn’t save files: an MCP server named 'docs' exists", error=True)
    expect(page.locator(ROW)).to_have_count(3)  # still the list


def test_a_switch_clicked_during_another_write_is_sent_after_it(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    asked: list[str] = []
    page.on("request", lambda r: asked.append(r.url) if r.method == "PUT" else None)
    release = held(page, "**/api/config/mcp/files/enabled")
    with page.expect_request("**/api/config/mcp/files/enabled"):
        switch(page, "Use files").click()
    switch(page, "Use docs").click()
    # Shown flipped while it waits its turn, and not sent before the first.
    expect(switch(page, "Use docs")).to_have_attribute("aria-checked", "false")
    settled(page)
    assert not any(u.endswith("/mcp/docs/enabled") for u in asked)
    with page.expect_response("**/api/config/mcp/docs/enabled") as answer:
        release()
    assert answer.value.request.post_data_json == {"enabled": False}
    expect(switch(page, "Use files")).to_have_attribute("aria-checked", "false")
    expect(switch(page, "Use docs")).to_have_attribute("aria-checked", "false")
    assert saved_spec(page, url, "files").get("disabled") is True
    assert saved_spec(page, url, "docs").get("disabled") is True
    assert error_toasts(page) == []


def test_a_read_only_config_disables_the_project_switches(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    config = _config_file(SERVERS)
    with _server(tmp_path, config, read_only=True) as s, new_page(browser) as page:  # noqa: F811
        page.set_default_timeout(SLOW)
        page.route(_probe, lambda route: route.fulfill(json={"results": []}))
        load(page, s.url)
        open_mcp(page)
        one_project(page)
        # A project's decisions are written under config.json's guard.
        expect(switch(page, "Use proj in this project")).to_be_disabled()
        for name in SERVERS:
            expect(switch(page, f"Use {name} in this project")).to_be_disabled()


def test_an_editor_on_a_server_deleted_elsewhere_says_so_and_cannot_save(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    # The change is heard on the event stream: open before the change is made.
    with page.expect_response(lambda r: "/api/events" in r.url):
        load(page, url)
    open_mcp(page)
    edit(page, "docs")
    expect(pane(page).get_by_role("note")).to_have_count(0)
    with page.expect_response("**/api/config"):  # the page heard of it
        assert page.request.delete(f"{url}api/config/mcp/docs").ok
    expect(pane(page).get_by_role("note")).to_have_text(
        "“docs” was deleted elsewhere, so this edit can’t be saved."
    )
    expect(button(page, "Save")).to_be_disabled()
    expect(title(page)).to_have_text("Edit docs")


def test_a_rows_test_still_running_after_a_tab_switch_says_testing(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    # Held, then answered here: let through, the outcome would be remembered.
    waiting: list[Any] = []
    page.route("**/api/config/mcp/test", lambda route: waiting.append(route))
    with page.expect_request("**/api/config/mcp/test"):
        row_button(page, "files", "Test").click()
    expect(status(page, "files")).to_have_text("Testing…")
    page.get_by_role("tab", name="Assistant").click()
    expect(page.locator(ROW)).to_have_count(0)
    page.get_by_role("tab", name="MCP").click()
    expect(status(page, "files")).to_have_text("Testing…")
    expect(row_button(page, "files", "Test")).to_be_disabled()
    with page.expect_response("**/api/config"):  # the refresh after the test
        waiting.pop().fulfill(json={"results": []})
    expect(status(page, "files")).to_have_text("Not connected yet")
    expect(row_button(page, "files", "Test")).to_be_enabled()


def test_a_new_error_replaces_the_one_shown_before(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    add_server(page)
    editor(page).fill('{"mcpServers": {"files": {"command": "nope-again"}}}')
    with page.expect_response("**/api/config/mcp"):
        button(page, "Save").click()
    expect(form_error(page)).to_contain_text("an MCP server named 'files' exists")
    editor(page).fill('{"mcpServers": ')
    button(page, "Save").click()
    expect(syntax(page)).to_contain_text("Not valid JSON")
    expect(form_error(page)).to_be_hidden()
    # And the other way round.
    editor(page).fill('{"mcpServers": {"files": {"command": "nope-again"}}}')
    with page.expect_response("**/api/config/mcp"):
        button(page, "Save").click()
    expect(form_error(page)).to_be_visible()
    expect(syntax(page)).to_be_hidden()


# ---- focus, after an action took it away ------------------------------------------


def test_a_rows_test_gives_the_focus_back_to_its_button(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    waiting: list[Any] = []
    page.route("**/api/config/mcp/test", lambda route: waiting.append(route))
    with page.expect_request("**/api/config/mcp/test"):
        row_button(page, "docs", "Test").click()
    expect(row_button(page, "docs", "Test")).to_be_disabled()
    with page.expect_response("**/api/config"):
        waiting.pop().fulfill(json={"results": []})
    expect(row_button(page, "docs", "Test")).to_be_enabled()
    expect(row_button(page, "docs", "Test")).to_be_focused()


def test_delete_leaves_the_focus_on_the_list(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    row_button(page, "files", "Delete").click()
    confirm(page, "files").get_by_role("button", name="Cancel").click()
    expect(row_button(page, "files", "Delete")).to_be_focused()
    row_button(page, "files", "Delete").click()
    with page.expect_response("**/api/config/mcp/files"):
        confirm(page, "files").get_by_role("button", name="OK").click()
    expect(page.locator(ROW)).to_have_count(2)
    # The row that took its place.
    expect(row_button(page, "docs", "Test")).to_be_focused()


def test_leaving_an_editor_gives_the_focus_to_what_opened_it(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "docs")
    button(page, "Cancel").click()
    expect(row_button(page, "docs", "Edit")).to_be_focused()
    edit(page, "off")
    button(page, "Back").click()
    expect(row_button(page, "off", "Edit")).to_be_focused()
    add_server(page)
    button(page, "Cancel").click()
    expect(button(page, "＋ Add server")).to_be_focused()


def test_delete_skips_a_disabled_button_in_the_next_row(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    waiting: list[Any] = []
    page.route("**/api/config/mcp/test", lambda route: waiting.append(route))
    with page.expect_request("**/api/config/mcp/test"):
        row_button(page, "docs", "Test").click()
    expect(row_button(page, "docs", "Test")).to_be_disabled()  # testing
    row_button(page, "files", "Delete").click()
    with page.expect_response("**/api/config/mcp/files"):
        confirm(page, "files").get_by_role("button", name="OK").click()
    expect(page.locator(ROW)).to_have_count(2)
    expect(row_button(page, "docs", "Edit")).to_be_focused()
    with page.expect_response("**/api/config"):
        waiting.pop().fulfill(json={"results": []})


# ---- the write queue and the shared tests (review of #658) ---------------------------


def test_a_queued_project_switch_stays_with_the_project_it_was_clicked_in(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
    site: Any,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    one_project(page)
    puts: list[Any] = []
    page.on(
        "request",
        lambda r: (
            puts.append(r)
            if r.method == "PUT" and r.url.endswith("/api/config/project/mcp")
            else None
        ),
    )
    release = held(page, "**/api/config/project/mcp")
    with page.expect_request("**/api/config/project/mcp"):
        switch(page, "Use files in this project").click()
    switch(page, "Use proj in this project").click()  # queued behind it
    project_select(page).select_option(label="ws2")
    with page.expect_response(
        lambda r: (
            r.request.method == "PUT"
            and r.url.endswith("/project/mcp")
            and r.request.post_data_json["name"] == "proj"
        )
    ):
        release()
    assert [(r.post_data_json["name"], r.post_data_json["root"]) for r in puts] == [
        ("files", site.roots[0]),
        ("proj", site.roots[0]),
    ]
    assert error_toasts(page) == []


def test_two_flips_of_one_switch_keep_edit_disabled_until_both_are_in(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    waiting: list[Any] = []
    page.route("**/api/config/mcp/files/enabled", lambda route: waiting.append(route))
    with page.expect_request("**/api/config/mcp/files/enabled"):
        switch(page, "Use files").click()
    switch(page, "Use files").click()  # back on, queued
    with page.expect_request("**/api/config/mcp/files/enabled") as second:
        waiting.pop().continue_()
    assert second.value.post_data_json == {"enabled": True}
    # Its server is still off: an editor now would hold that.
    expect(row_button(page, "files", "Edit")).to_be_disabled()
    with page.expect_response("**/api/config"):
        waiting.pop().continue_()
    expect(row_button(page, "files", "Edit")).to_be_enabled()
    expect(switch(page, "Use files")).to_have_attribute("aria-checked", "true")
    assert "disabled" not in saved_spec(page, url, "files")


def test_a_save_whose_refresh_fails_after_going_back_is_still_saved(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "files")
    changed = {**MASKED["files"], "args": ["refreshed"]}
    editor(page).fill(pretty({"mcpServers": {"files": changed}}))
    release = held(page, "**/api/config/mcp/files")
    with page.expect_request("**/api/config/mcp/files"):
        button(page, "Save").click()
    button(page, "Back").click()
    broken = {"detail": {"code": "broken", "message": "config read broke"}}
    page.route("**/api/config", lambda route: route.fulfill(status=500, json=broken))
    release()
    toasted(page, "Saved")
    assert not [t for t in error_toasts(page) if "Couldn’t save" in t]
    page.unroute("**/api/config")
    assert saved_spec(page, url, "files")["args"] == ["refreshed"]


def test_a_save_during_an_older_test_of_that_server_still_tries_it(
    page: Any,  # noqa: F811  (the fixture)
    url: str,  # noqa: F811  (the fixture)
) -> None:
    load(page, url)
    open_mcp(page)
    waiting: list[Any] = []
    page.route("**/api/config/mcp/test", lambda route: waiting.append(route))
    with page.expect_request("**/api/config/mcp/test"):
        row_button(page, "files", "Test").click()
    edit(page, "files")
    changed = {**MASKED["files"], "args": ["retried"]}
    editor(page).fill(pretty({"mcpServers": {"files": changed}}))
    with page.expect_response("**/api/config/mcp/files"):
        button(page, "Save").click()
    expect(status(page, "files")).to_have_text("Testing…")
    # The older test ends; the edited server is tried after it.
    with page.expect_request("**/api/config/mcp/test") as again:
        waiting.pop().fulfill(json={"results": []})
    assert again.value.post_data_json == {"name": "files"}
    expect(status(page, "files")).to_have_text("Testing…")
    with page.expect_response("**/api/config"):
        waiting.pop().fulfill(json={"results": []})
    expect(status(page, "files")).to_have_text("Not connected yet")
    expect(row_button(page, "files", "Test")).to_be_enabled()
