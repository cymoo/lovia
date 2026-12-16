"""Settings → MCP in a real browser: the list of servers and what each row
says and offers (its last connection, its switch, Test, Edit, Delete), the
JSON editor that adds or edits servers (its secrets that stay masked, its
options over the JSON, its test), and the project scope: the servers a
project's own .mcp.json names and the added ones as that project has them.
An answer made to arrive late must land where it belongs and nowhere else.

No server is ever connected to unless a test means it to: every command is
one that doesn't exist and every url a closed port, and a connection test is
answered by the page fixture unless a test lets it through. Skipped without
``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
import urllib.request
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, urlsplit

import pytest

from ._harness import (
    AUTH,
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
    new_page,
    serving,
    sync_api,
)

pytestmark = pytest.mark.browser

MODEL = {
    "id": "alpha",
    "name": "Alpha",
    "model": "alpha-1",
    "flavor": "openai",
    "base_url": "http://127.0.0.1:9/v1",
}
FILES_TOKEN = "secret-token-1234"  # shown masked as "sec…1234"
DOCS_AUTH = "Bearer abcdefgh1234"  # shown masked as "Bea…1234"

# The servers every test starts from and leaves behind, in list order, as
# an mcpServers document names them.
SERVERS: dict[str, dict[str, Any]] = {
    "files": {
        "command": "nope-files",
        "args": ["-y", "dir"],
        "env": {"TOKEN": FILES_TOKEN},
    },
    "docs": {
        "type": "http",
        "url": "http://127.0.0.1:9/mcp",
        "headers": {"Authorization": DOCS_AUTH},
        "defer": True,
    },
    "off": {"command": "nope-off", "disabled": True},
}
# The same, as the page gets them: secrets masked.
MASKED: dict[str, dict[str, Any]] = {
    "files": {**SERVERS["files"], "env": {"TOKEN": "sec…1234"}},
    "docs": {**SERVERS["docs"], "headers": {"Authorization": "Bea…1234"}},
    "off": SERVERS["off"],
}
# What the project's own .mcp.json names.
OWN = {"proj": {"command": "nope-proj", "args": ["x"]}}
SLOW = 20_000  # ms, for what waits on a page load or two on a slow runner

PANE = "#settings-pane"
ROW = f"{PANE} .lv-mcp-row"


def _config_file(servers: dict[str, dict[str, Any]]) -> str:
    stored = []
    for name, spec in servers.items():
        entry: dict[str, Any] = {"name": name, "enabled": not spec.get("disabled")}
        for key in ("command", "args", "env", "url", "headers", "defer"):
            if key in spec:
                entry[key] = spec[key]
        stored.append(entry)
    return json.dumps(
        {
            "version": 4,
            "models": [MODEL],
            "roles": {"chat": "alpha"},
            "skills": {"dirs": []},
            "mcp": stored,
        }
    )


class Site:
    """A served home and the two project directories it lists."""

    def __init__(self, url: str, home: Path, roots: list[str]) -> None:
        self.url = url
        self.home = home
        self.roots = roots  # as the server names them: [ws, ws2]


@contextlib.contextmanager
def _server(root: Path, config: str, *, read_only: bool = False) -> Iterator[Site]:
    home, ws, ws2 = root / "home", root / "ws", root / "ws2"
    for d in (home, ws, ws2):
        d.mkdir()
    (ws / ".mcp.json").write_text(json.dumps({"mcpServers": OWN}))
    path = home / "config.json"
    path.write_text(config)

    def command(port: int) -> list[str]:
        return ["-m", "lovia.web", "--port", str(port), "--home", str(home), str(ws)]

    try:
        if read_only:
            path.chmod(0o444)
            if os.access(path, os.W_OK):  # root, say: the bits are not enforced
                pytest.skip("permission bits do not make a file read-only here")
        with serving(command, root) as url:
            # A second project, so the scope row offers a choice of two.
            ask = urllib.request.Request(
                f"{url}api/workspaces",
                data=json.dumps({"path": str(ws2)}).encode(),
                headers={"Content-Type": "application/json", **AUTH},
                method="POST",
            )
            with urllib.request.urlopen(ask, timeout=10) as answer:
                second = json.loads(answer.read())["root"]
            listed = urllib.request.Request(f"{url}api/workspaces", headers=AUTH)
            with urllib.request.urlopen(listed, timeout=10) as answer:
                first = json.loads(answer.read())["default"]
            yield Site(url, home, [first, second])
    finally:
        path.chmod(0o644)


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with _server(tmp_path_factory.mktemp("mcp-pane"), _config_file(SERVERS)) as s:
        yield s


@pytest.fixture
def url(site: Site) -> str:
    return site.url


def _drift(doc: dict[str, Any]) -> list[str]:
    served = [(s["name"], s["spec"]) for s in doc["mcp"]["servers"]]
    want = list(MASKED.items())
    return [] if served == want else [f"servers are {served}"]


def reset(request: Any, site: Site) -> None:
    """Put the server back on ``SERVERS``, in order, with no project's
    decisions — writing nothing when the config is as seeded."""
    decisions = site.home / "mcp-projects.json"  # read anew on every ask
    if decisions.exists():
        decisions.unlink()
    api = f"{site.url}api/config"
    drift = _drift(request.get(api).json())
    if not drift:
        return
    for s in request.get(api).json()["mcp"]["servers"]:
        answer = request.delete(f"{api}/mcp/{s['name']}")
        assert answer.ok, f"could not delete {s['name']} ({drift}): {answer.text()}"
    answer = request.post(f"{api}/mcp", data={"document": {"mcpServers": SERVERS}})
    assert answer.ok, f"could not restore the servers ({drift}): {answer.text()}"
    left = _drift(request.get(api).json())
    assert not left, f"the reset left {left} (it found {drift})"


def _probe(url: str) -> bool:
    return url.endswith("/api/config/mcp/test")


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.set_default_timeout(SLOW)
        errors: list[str] = []
        fresh.on("pageerror", lambda e: errors.append(str(e)))
        record_toasts(fresh)
        # No connection is tried unless a test lets one through (its own
        # route, newer, comes first): a status the server remembered would
        # show in the next test's rows.
        fresh.route(_probe, lambda route: route.fulfill(json={"results": []}))
        writes: set[Any] = set()
        fresh.on("request", lambda r: writes.add(r) if r.method != "GET" else None)
        fresh.on("requestfinished", lambda r: writes.discard(r))
        fresh.on("requestfailed", lambda r: writes.discard(r))
        reset(fresh.request, site)
        yield fresh
        while writes:
            try:
                fresh.wait_for_event("requestfinished", timeout=10_000)
            except sync_api.TimeoutError:
                break  # held by a route: it goes nowhere once the page closes
        fresh.close()
        reset(fresh.request, site)
        assert errors == []


def record_toasts(page: Any) -> None:
    """Keep every toast the page shows (given ``lv-show``), so a test can ask
    about one after it has timed out."""
    page.add_init_script(
        """(() => {
        window.__toasts = [];
        const shown = (n) => n.nodeType === 1
            && n.classList.contains('lv-toast') && n.classList.contains('lv-show');
        const keep = (n) => window.__toasts.push({
            text: n.textContent,
            error: n.classList.contains('lv-toast-error'),
        });
        new MutationObserver((records) => {
            for (const r of records) {
                if (r.type === 'attributes') {
                    const was = (r.oldValue || '').split(/\\s+/).includes('lv-show');
                    if (!was && shown(r.target)) keep(r.target);
                } else {
                    for (const n of r.addedNodes) if (shown(n)) keep(n);
                }
            }
        }).observe(document, {
            childList: true,
            subtree: true,
            attributes: true,
            attributeFilter: ['class'],
            attributeOldValue: true,
        });
    })()"""
    )


def toasted(page: Any, text: str, *, error: bool = False) -> None:
    """Wait until a toast containing ``text`` has been shown."""
    page.wait_for_function(
        "([text, error]) => window.__toasts.some("
        "(t) => t.text.includes(text) && t.error === error)",
        arg=[text, error],
    )


def error_toasts(page: Any) -> list[str]:
    return page.evaluate(
        "() => window.__toasts.filter((t) => t.error).map((t) => t.text)"
    )


# ---- helpers ----------------------------------------------------------------


def saved(page: Any, url: str) -> list[dict[str, Any]]:
    """The servers as the server has them now (secrets masked)."""
    return page.request.get(f"{url}api/config").json()["mcp"]["servers"]


def saved_spec(page: Any, url: str, name: str) -> dict[str, Any]:
    found = [s["spec"] for s in saved(page, url) if s["name"] == name]
    assert found, f"no server {name!r} on the server"
    return found[0]


def secrets(page: Any, url: str, name: str) -> dict[str, Any]:
    return page.request.get(f"{url}api/config/mcp/{name}/secrets").json()


def pane(page: Any) -> Any:
    return page.locator(PANE)


def open_settings(page: Any) -> None:
    page.click("#settings-btn")
    page.get_by_role("tab", name="MCP").click()


def open_mcp(page: Any, rows: int = 3) -> None:
    """Open the pane and let it settle: whatever it asks for on opening (the
    config, read again) is answered and drawn before the test goes on, so a
    redraw can't land in the middle of what it does next (dropping the
    focus, say)."""
    page.click("#settings-btn")
    with drained(page):
        page.get_by_role("tab", name="MCP").click()
        expect(page.locator(ROW)).to_have_count(rows)


def close_settings(page: Any) -> None:
    page.get_by_role("button", name="Close").click()
    expect(page.locator("dialog.lv-dialog-xl")).to_have_count(0)


def row(page: Any, name: str) -> Any:
    """The row of server ``name``, in whichever list shows it: the name is
    the text its name line starts with, before any badge."""
    assert "'" not in name
    return page.locator(ROW).filter(
        has=page.locator(
            f"xpath=.//div[contains(@class, 'lv-model-row-name')][text()[1] = '{name}']"
        )
    )


def names(page: Any) -> Any:
    """Each row's name, without its badges."""
    return page.locator(ROW).locator(".lv-model-row-name")


def badges(page: Any, name: str) -> Any:
    return row(page, name).locator(".lv-badge")


def status(page: Any, name: str) -> Any:
    return row(page, name).locator(".lv-mcp-status")


def switch(page: Any, label: str) -> Any:
    return pane(page).get_by_role("switch", name=label, exact=True)


def button(page: Any, name: str) -> Any:
    return pane(page).get_by_role("button", name=name, exact=True)


def row_button(page: Any, server: str, name: str) -> Any:
    return row(page, server).get_by_role("button", name=name, exact=True)


def title(page: Any) -> Any:
    return pane(page).locator(".lv-cfg-form-head .lv-cfg-pane-title")


def editor(page: Any) -> Any:
    return pane(page).get_by_label("Configuration (JSON)", exact=True)


def add_server(page: Any) -> None:
    pane(page).get_by_role("button", name=re.compile(r"\bAdd server$")).click()
    expect(title(page)).to_have_text("Add MCP servers")


def edit(page: Any, name: str) -> None:
    row_button(page, name, "Edit").click()
    expect(title(page)).to_have_text(f"Edit {name}")


def document_of(page: Any) -> Any:
    return json.loads(editor(page).input_value())


def pretty(doc: Any) -> str:
    """``doc`` as the editor writes it (``JSON.stringify(doc, null, 2)``)."""
    return json.dumps(doc, indent=2, ensure_ascii=False)


def radios(page: Any, group: str) -> Any:
    return pane(page).get_by_role("radiogroup", name=group)


def choose(page: Any, group: str, option: str) -> None:
    radios(page, group).locator(".lv-seg-btn", has_text=option).click()
    expect(radios(page, group).get_by_role("radio", name=option)).to_be_checked()


def checked(page: Any, group: str, option: str) -> None:
    expect(radios(page, group).get_by_role("radio", name=option)).to_be_checked()


def syntax(page: Any) -> Any:
    return pane(page).locator(".lv-mcp-syntax")


def form_error(page: Any) -> Any:
    return pane(page).locator(".lv-cfg-error:not(.lv-mcp-syntax)")


def results(page: Any) -> Any:
    return pane(page).locator(".lv-mcp-results")


def save(page: Any, method: str) -> Any:
    """Click Save and wait for its write to be answered."""
    with page.expect_response(
        lambda r: "/api/config/mcp" in r.url and r.request.method == method
    ) as answer:
        button(page, "Save").click()
    return answer.value


def confirm(page: Any, name: str) -> Any:
    return page.get_by_role("dialog").filter(
        has_text=f"Delete the MCP server “{name}”?"
    )


def scope(page: Any, option: str) -> None:
    choose(page, "Scope", option)


def one_project(page: Any) -> None:
    """The project scope, on the server's own directory (``ws``)."""
    scope(page, "One project")
    expect(pane(page).locator(".lv-mcp-intro").first).to_have_text(
        "The servers chats in “ws” can use. A switch here is for this project"
        " alone, from its next run."
    )


def project_select(page: Any) -> Any:
    return pane(page).get_by_role("combobox", name="Project")


def sent(page: Any, method: str) -> list[Any]:
    """Every ``method`` request the page makes from now on."""
    out: list[Any] = []
    page.on("request", lambda r: out.append(r) if r.method == method else None)
    return out


def settled(page: Any) -> None:
    """Let the page's handlers run out their turn: a frame, then a task."""
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => setTimeout(r, 0)))"
    )


@contextlib.contextmanager
def drained(page: Any, *also: Any) -> Iterator[None]:
    """Let what the block sets off run out: every request the page sends from
    then on (the event stream aside), and ``also``, answered in full and its
    answer drawn — and so on, for what the page asks on hearing one. Whatever
    the page asks, and in whatever order: nothing here names a request."""
    waiting: set[Any] = set(also)

    def asked(r: Any) -> None:
        if "/api/events" not in r.url:
            waiting.add(r)

    page.on("request", asked)
    try:
        yield
        while True:
            for r in list(waiting):
                answer = r.response()
                if answer is not None:
                    answer.finished()
                waiting.discard(r)
            settled(page)
            if not waiting:
                break
    finally:
        page.remove_listener("request", asked)


def with_statuses(page: Any, statuses: dict[str, Any]) -> None:
    """Have ``GET /api/config`` say these were the servers' last
    connections, as the server says once it tried them."""

    def answer(route: Any) -> None:
        got = route.fetch()
        doc = got.json()
        for s in doc["mcp"]["servers"]:
            if s["name"] in statuses:
                s["status"] = statuses[s["name"]]
        route.fulfill(response=got, json=doc)

    page.route("**/api/config", answer)


A_YEAR_AGO = time.time() - 400 * 86400  # a date and a time, never "today"
WHEN = r"\d{4}-\d\d-\d\d \d\d:\d\d"


def answered(results: list[dict[str, Any]]) -> Any:
    """A connection test's answer as the server words it."""

    def fulfil(route: Any) -> None:
        route.fulfill(json={"results": results})

    return fulfil


# ---- the list ---------------------------------------------------------------


def test_the_list_shows_each_server_with_how_it_connects_and_its_switch(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    expect(pane(page).locator(".lv-cfg-pane-title")).to_have_text("MCP servers")
    expect(pane(page).locator(".lv-mcp-intro")).to_have_text(
        "Chats can use these servers’ tools; each call asks you first, except in"
        " Full access."
    )
    expect(button(page, "＋ Add server")).to_be_enabled()
    expect(names(page)).to_have_text(
        [re.compile("^files"), re.compile("^docs"), re.compile("^off")]
    )
    # How it connects, then how it differs: off, its tools on demand.
    expect(badges(page, "files")).to_have_text(["stdio"])
    expect(badges(page, "docs")).to_have_text(["HTTP", "On demand"])
    expect(badges(page, "off")).to_have_text(["stdio", "Off"])
    # What it runs, or where it is — in full on hover too.
    targets = pane(page).locator(".lv-mcp-target")
    expect(targets).to_have_text(
        ["nope-files -y dir", "http://127.0.0.1:9/mcp", "nope-off"]
    )
    expect(targets.first).to_have_attribute("title", "nope-files -y dir")
    expect(pane(page).locator(".lv-mcp-status")).to_have_text(["Not connected yet"] * 3)
    for name in ("files", "docs", "off"):
        expect(row(page, name).locator("button:not([role=switch])")).to_have_text(
            ["Test", "Edit", "Delete"]
        )
        for b in ("Test", "Edit", "Delete"):
            expect(row_button(page, name, b)).to_be_enabled()
    # The switch says the state, and what a click does.
    for name, on in (("files", True), ("docs", True), ("off", False)):
        sw = switch(page, f"Use {name}")
        expect(sw).to_have_attribute("aria-checked", "true" if on else "false")
        expect(sw).to_have_attribute("title", "Turn off" if on else "Turn on")
        expect(sw).to_be_enabled()
    expect(row(page, "off")).to_have_class(re.compile(r"\blv-off\b"))
    expect(row(page, "files")).not_to_have_class(re.compile(r"\blv-off\b"))
    # Two projects: a scope to pick, on every project's to start with.
    checked(page, "Scope", "All projects")
    expect(project_select(page)).to_have_count(0)
    expect(pane(page).get_by_role("note")).to_have_count(0)  # writable


def test_a_status_says_the_last_connection_and_lists_its_tools(
    page: Any, url: str
) -> None:
    with_statuses(
        page,
        {
            "files": {
                "ok": True,
                "at": A_YEAR_AGO,
                "tools": ["read", "write", "list"],
                "error": None,
            },
            "docs": {
                "ok": False,
                "at": A_YEAR_AGO,
                "tools": [],
                "error": "connection refused",
            },
            "off": {"ok": True, "at": A_YEAR_AGO, "tools": [], "error": None},
        },
    )
    load(page, url)
    open_mcp(page)
    expect(status(page, "files")).to_have_text(
        re.compile(rf"^Last connected · 3 tools · {WHEN}$")
    )
    expect(status(page, "files").locator("time")).to_have_attribute(
        "title", re.compile(r"\d\d:\d\d:\d\d")
    )
    tools = row(page, "files").locator("details")
    expect(tools.locator("summary")).to_have_text("Show tools")
    expect(tools.locator("code").first).to_be_hidden()
    tools.locator("summary").click()
    expect(tools.locator("code")).to_have_text(["read", "write", "list"])
    expect(status(page, "docs")).to_have_text(
        re.compile(rf"^Couldn’t connect last time · {WHEN}$")
    )
    expect(row(page, "docs").locator(".lv-mcp-error")).to_have_text(
        "connection refused"
    )
    expect(row(page, "docs").locator("details")).to_have_count(0)
    # Connected, but no tools: nothing to show.
    expect(status(page, "off")).to_have_text(
        re.compile(rf"^Last connected · 0 tools · {WHEN}$")
    )
    expect(row(page, "off").locator("details")).to_have_count(0)


def test_no_servers_offers_a_first_one(page: Any, url: str) -> None:
    for name in SERVERS:
        assert page.request.delete(f"{url}api/config/mcp/{name}").ok
    load(page, url)
    open_settings(page)
    expect(pane(page).locator(".lv-mcp-empty")).to_contain_text(
        "No servers yet. You can paste the mcpServers JSON from Claude Desktop,"
        " Cursor and other clients as it is."
    )
    expect(page.locator(ROW)).to_have_count(0)
    # One way to add: the one in the empty list, not one in the head too.
    add = pane(page).get_by_role("button", name=re.compile(r"\bAdd server$"))
    expect(add).to_have_count(1)
    expect(pane(page).locator(".lv-mcp-empty").get_by_role("button")).to_have_count(1)
    add.click()
    expect(title(page)).to_have_text("Add MCP servers")


def test_the_switch_turns_a_server_off_and_on(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    with page.expect_response("**/api/config/mcp/files/enabled") as answer:
        switch(page, "Use files").click()
    assert answer.value.request.post_data_json == {"enabled": False}
    expect(switch(page, "Use files")).to_have_attribute("aria-checked", "false")
    expect(switch(page, "Use files")).to_have_attribute("title", "Turn on")
    expect(badges(page, "files")).to_have_text(["stdio", "Off"])
    expect(row(page, "files")).to_have_class(re.compile(r"\blv-off\b"))
    assert saved_spec(page, url, "files").get("disabled") is True
    with page.expect_response("**/api/config/mcp/off/enabled") as answer:
        switch(page, "Use off").click()
    assert answer.value.request.post_data_json == {"enabled": True}
    expect(switch(page, "Use off")).to_have_attribute("aria-checked", "true")
    expect(badges(page, "off")).to_have_text(["stdio"])
    assert "disabled" not in saved_spec(page, url, "off")
    # Kept: a fresh page says the same.
    load(page, url)
    open_mcp(page)
    expect(switch(page, "Use files")).to_have_attribute("aria-checked", "false")
    expect(switch(page, "Use off")).to_have_attribute("aria-checked", "true")


def test_delete_asks_first_and_cancel_or_escape_keep_the_server(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    deletes = sent(page, "DELETE")
    question = page.locator("dialog.lv-custom-dialog", has_text="Delete the MCP server")
    row_button(page, "docs", "Delete").click()
    expect(confirm(page, "docs")).to_be_visible()
    confirm(page, "docs").get_by_role("button", name="Cancel").click()
    expect(question).to_have_count(0)
    settled(page)
    row_button(page, "docs", "Delete").click()
    expect(confirm(page, "docs")).to_be_visible()
    page.keyboard.press("Escape")  # closes the question, not Settings
    expect(question).to_have_count(0)
    settled(page)
    expect(page.locator(ROW)).to_have_count(3)
    expect(page.locator("dialog.lv-dialog-xl")).to_have_count(1)
    assert deletes == []
    assert [s["name"] for s in saved(page, url)] == ["files", "docs", "off"]


def test_delete_confirmed_removes_the_server(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    row_button(page, "docs", "Delete").click()
    with page.expect_response("**/api/config/mcp/docs"):
        confirm(page, "docs").get_by_role("button", name="OK").click()
    expect(names(page)).to_have_text([re.compile("^files"), re.compile("^off")])
    assert [s["name"] for s in saved(page, url)] == ["files", "off"]
    load(page, url)
    open_mcp(page, rows=2)


def test_a_rows_test_says_testing_then_what_the_server_found(
    page: Any, url: str
) -> None:
    # A server of this test alone: the outcome is remembered by its name.
    doc = {"mcpServers": {"probe-row": {"command": "nope-probe-row"}}}
    assert page.request.post(f"{url}api/config/mcp", data={"document": doc}).ok
    load(page, url)
    open_mcp(page, rows=4)
    expect(status(page, "probe-row")).to_have_text("Not connected yet")
    release = held(page, "**/api/config/mcp/test")  # then to the server, for real
    with page.expect_request("**/api/config/mcp/test") as asked:
        row_button(page, "probe-row", "Test").click()
    assert asked.value.post_data_json == {"name": "probe-row"}
    expect(status(page, "probe-row")).to_have_text("Testing…")
    expect(row_button(page, "probe-row", "Test")).to_be_disabled()
    expect(status(page, "files")).to_have_text("Not connected yet")  # one row only
    expect(row_button(page, "files", "Test")).to_be_enabled()
    release()
    expect(status(page, "probe-row")).to_have_text(
        re.compile(r"^Couldn’t connect last time · \d\d:\d\d$")
    )
    expect(row(page, "probe-row").locator(".lv-mcp-error")).not_to_have_text("")
    expect(row_button(page, "probe-row", "Test")).to_be_enabled()
    assert error_toasts(page) == []


def test_a_test_that_fails_to_run_says_why(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    page.route(
        "**/api/config/mcp/test",
        lambda route: route.fulfill(
            status=500, json={"detail": {"code": "broken", "message": "probe broke"}}
        ),
    )
    row_button(page, "files", "Test").click()
    toasted(page, "probe broke", error=True)
    expect(status(page, "files")).to_have_text("Not connected yet")
    expect(row_button(page, "files", "Test")).to_be_enabled()


def test_a_read_only_config_says_so_and_refuses_every_change(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    config = _config_file(SERVERS)
    with _server(tmp_path, config, read_only=True) as s, new_page(browser) as page:
        page.set_default_timeout(SLOW)
        page.route(_probe, lambda route: route.fulfill(json={"results": []}))
        load(page, s.url)
        open_mcp(page)
        notice = pane(page).get_by_role("note")
        expect(notice).to_contain_text("config.json isn't writable")
        expect(button(page, "＋ Add server")).to_be_disabled()
        for name in SERVERS:
            expect(row_button(page, name, "Delete")).to_be_disabled()
            expect(switch(page, f"Use {name}")).to_be_disabled()
            # A test writes nothing: it is still offered, as is a look.
            expect(row_button(page, name, "Test")).to_be_enabled()
            expect(row_button(page, name, "Edit")).to_be_enabled()
        edit(page, "files")
        expect(notice).to_contain_text("config.json isn't writable")  # above the form
        expect(button(page, "Save")).to_be_disabled()
        expect(button(page, "Test")).to_be_enabled()


# ---- adding servers -----------------------------------------------------------


def test_add_opens_an_empty_editor(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    add_server(page)
    expect(editor(page)).to_have_value("")
    expect(editor(page)).to_be_focused()
    example = editor(page).get_attribute("placeholder")
    assert example is not None and '"mcpServers"' in example
    assert set(json.loads(example)["mcpServers"]) == {"filesystem", "docs"}
    expect(pane(page).locator(".lv-cfg-field .lv-cfg-hint").first).to_have_text(
        "The usual mcpServers JSON; add several at once. command and url work, SSE"
        " doesn’t. Put secrets in env or headers."
    )
    # No server named yet: no options for one, no secrets to show.
    expect(radios(page, "Tool definitions")).to_be_hidden()
    expect(radios(page, "System proxy")).to_be_hidden()
    expect(button(page, "Show secrets")).to_have_count(0)
    expect(syntax(page)).to_be_hidden()
    for name in ("Back", "Test", "Cancel", "Save"):
        expect(button(page, name)).to_be_enabled()


def test_an_empty_or_broken_document_is_refused_in_place(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    add_server(page)
    posts = sent(page, "POST")
    button(page, "Save").click()
    expect(syntax(page)).to_have_text("Paste or write a configuration first")
    editor(page).fill('{"mcpServers": {')
    button(page, "Save").click()
    expect(syntax(page)).to_have_text(re.compile(r"^Not valid JSON: \S"))
    expect(editor(page)).to_have_class(re.compile(r"\blv-invalid\b"))
    # Once said, it follows the typing: fixed, it goes.
    editor(page).fill('{"mcpServers": {}}')
    expect(syntax(page)).to_be_hidden()
    expect(editor(page)).not_to_have_class(re.compile(r"\blv-invalid\b"))
    # Test refuses it the same way, before asking.
    editor(page).fill("nope")
    button(page, "Test").click()
    expect(syntax(page)).to_have_text(re.compile(r"^Not valid JSON: \S"))
    settled(page)
    assert posts == []
    expect(title(page)).to_have_text("Add MCP servers")
    expect(editor(page)).to_have_value("nope")


def test_added_servers_are_listed_saved_and_tried_at_once(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    add_server(page)
    doc = {
        "mcpServers": {
            "add-one": {"command": "nope-one", "args": ["--flag"], "env": {"K": "v-1"}},
            "add-two": {"url": "http://127.0.0.1:9/two"},
        }
    }
    editor(page).fill(json.dumps(doc))
    release = held(page, "**/api/config/mcp/test")
    posted = save(page, "POST")
    assert posted.status == 201
    assert posted.request.post_data_json == {"document": doc}
    toasted(page, "Saved")
    expect(names(page)).to_have_text(
        [re.compile(f"^{n}") for n in ("files", "docs", "off", "add-one", "add-two")]
    )
    expect(badges(page, "add-two")).to_have_text(["HTTP"])
    expect(row(page, "add-one").locator(".lv-mcp-target")).to_have_text(
        "nope-one --flag"
    )
    # Tried as soon as saved, each on its own — the list never says "not
    # connected yet" about one just saved.
    expect(status(page, "add-one")).to_have_text("Testing…")
    expect(status(page, "add-two")).to_have_text("Testing…")
    expect(row_button(page, "add-one", "Test")).to_be_disabled()
    expect(status(page, "files")).to_have_text("Not connected yet")
    release()
    expect(status(page, "add-one")).to_have_text(
        re.compile("^Couldn’t connect last time")
    )
    expect(status(page, "add-two")).to_have_text(
        re.compile("^Couldn’t connect last time")
    )
    assert saved_spec(page, url, "add-one")["env"] == {"K": "…"}  # short: all masked
    assert secrets(page, url, "add-one")["env"] == {"K": "v-1"}
    assert error_toasts(page) == []


def test_a_bare_server_object_saves_too(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    add_server(page)
    editor(page).fill('{"bare": {"command": "nope-bare"}}')
    save(page, "POST")
    expect(page.locator(ROW)).to_have_count(4)
    expect(row(page, "bare").locator(".lv-mcp-target")).to_have_text("nope-bare")


def test_a_refused_save_says_why_and_keeps_the_editor(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    add_server(page)
    taken = '{"mcpServers": {"files": {"command": "nope-again"}}}'
    editor(page).fill(taken)
    answer = save(page, "POST")
    assert answer.status == 409
    expect(form_error(page)).to_be_visible()
    expect(form_error(page)).to_contain_text("an MCP server named 'files' exists")
    expect(title(page)).to_have_text("Add MCP servers")
    expect(editor(page)).to_have_value(taken)
    expect(button(page, "Save")).to_be_enabled()
    # A server the server can't take: the same place says so.
    editor(page).fill(
        '{"mcpServers": {"old": {"type": "sse", "url": "http://127.0.0.1:9/sse"}}}'
    )
    assert save(page, "POST").status == 400
    expect(form_error(page)).to_contain_text("SSE transport is not supported")
    # Fixed, the error goes with the save.
    editor(page).fill('{"mcpServers": {"fixed": {"command": "nope-fixed"}}}')
    save(page, "POST")
    expect(page.locator(ROW)).to_have_count(4)
    assert [s["name"] for s in saved(page, url)][-1] == "fixed"


def test_ctrl_or_cmd_enter_saves_from_the_editor(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    add_server(page)
    editor(page).fill('{"mcpServers": {"keyed": {"command": "nope-keyed"}}}')
    with page.expect_response(
        lambda r: r.url.endswith("/api/config/mcp") and r.request.method == "POST"
    ):
        editor(page).press("Control+Enter")
    expect(page.locator(ROW)).to_have_count(4)
    add_server(page)
    editor(page).fill('{"mcpServers": {"meta": {"command": "nope-meta"}}}')
    with page.expect_response(
        lambda r: r.url.endswith("/api/config/mcp") and r.request.method == "POST"
    ):
        editor(page).press("Meta+Enter")
    expect(page.locator(ROW)).to_have_count(5)
    # A plain Enter is a new line.
    add_server(page)
    editor(page).press("Enter")
    expect(editor(page)).to_have_value("\n")
    expect(title(page)).to_have_text("Add MCP servers")


# ---- editing a server ---------------------------------------------------------


def test_the_edit_form_shows_the_server_with_its_secrets_masked(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "files")
    expect(editor(page)).to_have_value(
        pretty({"mcpServers": {"files": MASKED["files"]}})
    )
    expect(editor(page)).to_be_focused()
    expect(pane(page).locator(".lv-cfg-field .lv-cfg-hint").first).to_have_text(
        "The usual mcpServers JSON; add several at once. command and url work, SSE"
        " doesn’t. Put secrets in env or headers. Saved secrets stay hidden, and"
        " are kept as long as you leave them."
    )
    reveal = button(page, "Show secrets")
    expect(reveal).to_have_attribute("aria-pressed", "false")
    assert FILES_TOKEN not in page.content()
    button(page, "Back").click()
    edit(page, "off")  # no secrets: nothing to show, nothing said of them
    expect(editor(page)).to_have_value(pretty({"mcpServers": {"off": MASKED["off"]}}))
    expect(button(page, "Show secrets")).to_have_count(0)
    expect(pane(page).locator(".lv-cfg-field .lv-cfg-hint").first).not_to_contain_text(
        "Saved secrets"
    )


def test_show_secrets_swaps_in_the_stored_values_and_back(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "docs")
    asks: list[str] = []
    page.on("request", lambda r: asks.append(r.url) if "/secrets" in r.url else None)
    with page.expect_response("**/api/config/mcp/docs/secrets"):
        button(page, "Show secrets").click()
    expect(button(page, "Hide secrets")).to_have_attribute("aria-pressed", "true")
    assert document_of(page)["mcpServers"]["docs"]["headers"] == {
        "Authorization": DOCS_AUTH
    }
    button(page, "Hide secrets").click()
    expect(button(page, "Show secrets")).to_have_attribute("aria-pressed", "false")
    expect(editor(page)).to_have_value(pretty({"mcpServers": {"docs": MASKED["docs"]}}))
    # One typed over is left as typed, both ways; asked for once.
    shown = {**MASKED["docs"], "headers": {"Authorization": "typed"}}
    editor(page).fill(pretty({"mcpServers": {"docs": shown}}))
    button(page, "Show secrets").click()
    expect(button(page, "Hide secrets")).to_be_visible()
    assert document_of(page)["mcpServers"]["docs"]["headers"] == {
        "Authorization": "typed"
    }
    assert len(asks) == 1
    # Not JSON: nothing to swap, and it says so.
    editor(page).fill("{")
    button(page, "Hide secrets").click()
    toasted(page, "Make the configuration valid JSON first", error=True)
    expect(editor(page)).to_have_value("{")
    expect(button(page, "Hide secrets")).to_have_attribute("aria-pressed", "true")


def test_an_edit_keeps_the_masked_secrets_and_saves_the_rest(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "files")
    changed = {**MASKED["files"], "args": ["-y", "other"]}
    editor(page).fill(pretty({"mcpServers": {"files": changed}}))
    put = save(page, "PUT")
    assert put.url.endswith("/api/config/mcp/files")
    assert put.request.post_data_json == {
        "document": {"mcpServers": {"files": changed}}
    }
    toasted(page, "Saved")
    expect(row(page, "files").locator(".lv-mcp-target")).to_have_text(
        "nope-files -y other"
    )
    assert secrets(page, url, "files")["env"] == {"TOKEN": FILES_TOKEN}
    # A secret emptied is removed.
    edit(page, "files")
    editor(page).fill(
        pretty({"mcpServers": {"files": {**changed, "env": {"TOKEN": ""}}}})
    )
    save(page, "PUT")
    expect(page.locator(ROW)).to_have_count(3)
    assert secrets(page, url, "files")["env"] == {}


def test_an_edit_can_rename_the_server(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "off")
    editor(page).fill(pretty({"mcpServers": {"renamed": MASKED["off"]}}))
    save(page, "PUT")
    expect(names(page)).to_have_text(
        [re.compile("^files"), re.compile("^docs"), re.compile("^renamed")]
    )
    assert [s["name"] for s in saved(page, url)] == ["files", "docs", "renamed"]


def test_cancel_and_back_discard_the_edit(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    puts = sent(page, "PUT")
    for leave in ("Cancel", "Back"):
        edit(page, "off")
        editor(page).fill(f'{{"mcpServers": {{"off": {{"command": "{leave}"}}}}}}')
        button(page, leave).click()
        expect(page.locator(ROW)).to_have_count(3)
        expect(title(page)).to_have_count(0)
        edit(page, "off")
        expect(editor(page)).to_have_value(
            pretty({"mcpServers": {"off": MASKED["off"]}})
        )
        button(page, "Back").click()
        expect(page.locator(ROW)).to_have_count(3)
    assert puts == []
    assert saved_spec(page, url, "off") == MASKED["off"]


# ---- the options over the JSON --------------------------------------------------


def test_the_options_follow_the_json_and_rewrite_it(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "docs")
    tools, proxy = radios(page, "Tool definitions"), radios(page, "System proxy")
    expect(tools).to_be_visible()
    expect(proxy).to_be_visible()  # a url: it has a proxy to choose
    checked(page, "Tool definitions", "On demand")
    checked(page, "System proxy", "Default")
    choose(page, "Tool definitions", "Load all")
    assert "defer" not in document_of(page)["mcpServers"]["docs"]
    choose(page, "System proxy", "Use proxy")
    assert document_of(page)["mcpServers"]["docs"]["trustEnv"] is True
    choose(page, "System proxy", "Direct")
    assert document_of(page)["mcpServers"]["docs"]["trustEnv"] is False
    choose(page, "System proxy", "Default")
    assert "trustEnv" not in document_of(page)["mcpServers"]["docs"]
    # Written by hand, the controls follow.
    spec = {**MASKED["docs"], "defer": True, "trustEnv": False}
    editor(page).fill(pretty({"mcpServers": {"docs": spec}}))
    checked(page, "Tool definitions", "On demand")
    checked(page, "System proxy", "Direct")
    # Mid-edit, held where they were and not to be used.
    editor(page).fill('{"mcpServers": {"docs": ')
    expect(tools).to_be_visible()
    for r in (*tools.get_by_role("radio").all(), *proxy.get_by_role("radio").all()):
        expect(r).to_be_disabled()
    checked(page, "Tool definitions", "On demand")
    # A command has no proxy to choose; two servers have no options here.
    editor(page).fill('{"mcpServers": {"x": {"command": "nope"}}}')
    expect(tools).to_be_visible()
    expect(tools.get_by_role("radio", name="Load all")).to_be_enabled()
    checked(page, "Tool definitions", "Load all")
    expect(proxy).to_be_hidden()
    editor(page).fill('{"a": {"command": "nope"}, "b": {"command": "nope"}}')
    expect(tools).to_be_hidden()
    expect(proxy).to_be_hidden()


def test_an_option_set_in_the_editor_is_saved(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    add_server(page)
    editor(page).fill('{"mcpServers": {"opted": {"url": "http://127.0.0.1:9/o"}}}')
    choose(page, "Tool definitions", "On demand")
    choose(page, "System proxy", "Direct")
    body = save(page, "POST").request.post_data_json
    assert body["document"]["mcpServers"]["opted"] == {
        "url": "http://127.0.0.1:9/o",
        "defer": True,
        "trustEnv": False,
    }
    expect(badges(page, "opted")).to_have_text(["HTTP", "On demand"])


# ---- the editor's test ------------------------------------------------------------


def test_the_editors_test_lists_each_outcome(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "files")
    waiting: list[Any] = []
    page.route("**/api/config/mcp/test", lambda route: waiting.append(route))
    test = button(page, "Test")
    with page.expect_request("**/api/config/mcp/test") as asked:
        test.click()
    assert asked.value.post_data_json == {
        "document": {"mcpServers": {"files": MASKED["files"]}},
        "original": "files",
    }
    expect(pane(page).locator(".lv-cfg-test-btn")).to_have_text("Testing…")
    expect(pane(page).locator(".lv-cfg-test-btn")).to_be_disabled()
    expect(results(page)).to_have_text("Connecting and listing tools — up to 30 s…")
    expect(results(page)).to_have_attribute("aria-live", "polite")
    many = [f"t{i}" for i in range(1, 10)]
    waiting.pop().fulfill(
        json={
            "results": [
                {
                    "name": "files",
                    "ok": True,
                    "at": 1,
                    "tools": ["read", "write"],
                    "error": None,
                },
                {"name": "more", "ok": True, "at": 1, "tools": many, "error": None},
                {
                    "name": "bad",
                    "ok": False,
                    "at": 1,
                    "tools": [],
                    "error": "no such command",
                },
                {"name": "mute", "ok": False, "at": 1, "tools": [], "error": None},
            ]
        }
    )
    expect(results(page).locator(".lv-mcp-result")).to_have_text(
        [
            "files connected, 2 tools: read, write",
            "more connected, 9 tools: t1, t2, t3, t4, t5, t6, t7, t8 …",
            "bad no such command",
            "mute Couldn’t connect last time",
        ]
    )
    expect(test).to_have_text("Test")
    expect(test).to_be_enabled()
    expect(title(page)).to_have_text("Edit files")
    # A new document has no original.
    button(page, "Back").click()
    add_server(page)
    editor(page).fill('{"mcpServers": {"n": {"command": "nope"}}}')
    page.route("**/api/config/mcp/test", answered([]))
    with page.expect_request("**/api/config/mcp/test") as asked:
        button(page, "Test").click()
    assert asked.value.post_data_json["original"] is None
    assert len(saved(page, url)) == 3  # a test saves nothing


def test_an_editors_test_that_cannot_run_says_why_in_the_form(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    add_server(page)
    editor(page).fill(
        '{"mcpServers": {"x": {"type": "sse", "url": "http://127.0.0.1:9"}}}'
    )
    page.route(
        "**/api/config/mcp/test",
        lambda route: route.fulfill(
            status=400,
            json={"detail": {"code": "invalid_request", "message": "x: no SSE"}},
        ),
    )
    button(page, "Test").click()
    expect(form_error(page)).to_be_visible()
    expect(form_error(page)).to_have_text("x: no SSE")
    expect(results(page)).to_have_text("")
    expect(button(page, "Test")).to_be_enabled()
    # The next try clears it.
    page.route("**/api/config/mcp/test", answered([]))
    button(page, "Test").click()
    expect(form_error(page)).to_be_hidden()


# ---- one project ---------------------------------------------------------------


def test_one_project_lists_its_own_servers_then_the_added_ones(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    one_project(page)
    expect(page.locator(ROW)).to_have_count(4)
    expect(button(page, "＋ Add to this project")).to_be_enabled()
    expect(pane(page).locator(".lv-mcp-heading")).to_have_text(
        ["Came with the project", "Added by you"]
    )
    expect(project_select(page)).to_be_visible()
    expect(project_select(page).locator("option")).to_have_text(["ws", "ws2"])
    expect(project_select(page)).to_have_value(re.compile(r"/ws$"))
    # Its own: what it runs, to confirm, the entry as written, a switch.
    expect(badges(page, "proj")).to_have_text(["To confirm"])
    expect(row(page, "proj").locator(".lv-mcp-target")).to_have_text("nope-proj x")
    expect(row(page, "proj")).to_have_class(re.compile(r"\blv-off\b"))
    entry = row(page, "proj").locator("details")
    expect(entry.locator("summary")).to_have_text("The whole entry")
    entry.locator("summary").click()
    assert json.loads(entry.locator("pre").inner_text()) == OWN["proj"]
    own = switch(page, "Use proj in this project")
    expect(own).to_have_attribute("aria-checked", "false")
    expect(row(page, "proj").get_by_role("button", name="Test")).to_have_count(0)
    expect(row(page, "proj").locator(".lv-mcp-status")).to_have_count(0)
    # The added ones as this project has them; one on for every project
    # isn't deleted from here.
    for name, on in (("files", True), ("docs", True), ("off", False)):
        expect(switch(page, f"Use {name} in this project")).to_have_attribute(
            "aria-checked", "true" if on else "false"
        )
    expect(row(page, "files").locator("button:not([role=switch])")).to_have_text(
        ["Test", "Edit"]
    )
    expect(row(page, "off").locator("button:not([role=switch])")).to_have_text(
        ["Test", "Edit", "Delete"]
    )
    expect(badges(page, "off")).to_have_text(["stdio"])  # off here as everywhere
    # Back to every project's.
    scope(page, "All projects")
    expect(page.locator(ROW)).to_have_count(3)
    expect(project_select(page)).to_have_count(0)


def test_a_projects_own_server_is_turned_on_there(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    one_project(page)
    with page.expect_response("**/api/config/project/mcp") as answer:
        switch(page, "Use proj in this project").click()
    body = answer.value.request.post_data_json
    assert body["source"] == "project" and body["name"] == "proj" and body["on"] is True
    expect(switch(page, "Use proj in this project")).to_have_attribute(
        "aria-checked", "true"
    )
    expect(badges(page, "proj")).to_have_count(0)
    expect(row(page, "proj")).not_to_have_class(re.compile(r"\blv-off\b"))
    expect(status(page, "proj")).to_have_text("Not connected yet")
    # Off is a decision too: nothing left to confirm.
    with page.expect_response("**/api/config/project/mcp"):
        switch(page, "Use proj in this project").click()
    expect(switch(page, "Use proj in this project")).to_have_attribute(
        "aria-checked", "false"
    )
    expect(badges(page, "proj")).to_have_count(0)
    expect(status(page, "proj")).to_have_count(0)


def test_a_switch_in_one_project_is_for_that_project_alone(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    one_project(page)
    with page.expect_response("**/api/config/project/mcp") as answer:
        switch(page, "Use files in this project").click()
    body = answer.value.request.post_data_json
    assert (
        body["source"] == "global" and body["name"] == "files" and body["on"] is False
    )
    expect(switch(page, "Use files in this project")).to_have_attribute(
        "aria-checked", "false"
    )
    expect(badges(page, "files")).to_have_text(["stdio", "Off in this project"])
    with page.expect_response("**/api/config/project/mcp"):
        switch(page, "Use off in this project").click()
    expect(badges(page, "off")).to_have_text(["stdio", "On in this project only"])
    # Every project's: unchanged, but it says where else one is on.
    scope(page, "All projects")
    expect(switch(page, "Use files")).to_have_attribute("aria-checked", "true")
    expect(badges(page, "files")).to_have_text(["stdio"])
    expect(switch(page, "Use off")).to_have_attribute("aria-checked", "false")
    expect(badges(page, "off")).to_have_text(["stdio", "In 1 project(s) only"])
    assert saved_spec(page, url, "files") == MASKED["files"]
    # Back as the switch has it: the note goes.
    scope(page, "One project")
    with page.expect_response("**/api/config/project/mcp"):
        switch(page, "Use files in this project").click()
    expect(badges(page, "files")).to_have_text(["stdio"])


def test_a_server_added_in_a_project_is_on_there_only(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    one_project(page)
    button(page, "＋ Add to this project").click()
    expect(title(page)).to_have_text("Add to this project")
    expect(pane(page).locator(".lv-cfg-field .lv-cfg-hint").first).to_have_text(
        re.compile(
            r"Put secrets in env or headers\. On in “ws” only\. Saved in lovia’s own"
            r" settings, never written into the project’s files\.$"
        )
    )
    editor(page).fill('{"mcpServers": {"here": {"command": "nope-here"}}}')
    body = save(page, "POST").request.post_data_json
    assert body["root"].endswith("/ws")
    toasted(page, "Saved")
    expect(page.locator(ROW)).to_have_count(5)
    expect(switch(page, "Use here in this project")).to_have_attribute(
        "aria-checked", "true"
    )
    expect(badges(page, "here")).to_have_text(["stdio", "On in this project only"])
    scope(page, "All projects")
    expect(switch(page, "Use here")).to_have_attribute("aria-checked", "false")
    expect(badges(page, "here")).to_have_text(["stdio", "In 1 project(s) only"])


def test_a_project_without_a_file_says_where_its_servers_can_come_from(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    one_project(page)
    project_select(page).select_option(label="ws2")
    expect(pane(page).locator(".lv-mcp-intro")).to_have_text(
        "The servers chats in “ws2” can use. A switch here is for this project"
        " alone, from its next run."
    )
    expect(pane(page).locator(".lv-mcp-heading")).to_have_count(0)
    expect(page.locator(ROW)).to_have_count(3)
    expect(row(page, "proj")).to_have_count(0)
    expect(pane(page).locator(".lv-cfg-footnote")).to_have_text(
        "Servers in a .mcp.json at the project’s root are listed here too, each for"
        " you to turn on or leave off."
    )
    # A switch here is ws2's, not ws's.
    with page.expect_response("**/api/config/project/mcp") as answer:
        switch(page, "Use docs in this project").click()
    assert answer.value.request.post_data_json["root"].endswith("/ws2")
    expect(badges(page, "docs")).to_have_text(
        ["HTTP", "Off in this project", "On demand"]
    )
    project_select(page).select_option(label="ws")
    expect(badges(page, "docs")).to_have_text(["HTTP", "On demand"])


def test_the_scope_row_keeps_the_keyboard(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    radios(page, "Scope").get_by_role("radio", name="All projects").focus()
    page.keyboard.press("ArrowRight")
    checked(page, "Scope", "One project")
    expect(row(page, "proj")).to_have_count(1)
    expect(
        radios(page, "Scope").get_by_role("radio", name="One project")
    ).to_be_focused()
    project_select(page).focus()
    project_select(page).select_option(label="ws2")
    expect(pane(page).locator(".lv-cfg-footnote")).to_be_visible()
    expect(project_select(page)).to_be_focused()


def test_the_composers_review_opens_the_projects_servers(page: Any, url: str) -> None:
    load(page, url)
    note = page.locator("#mcp-pending")
    expect(note).to_contain_text(
        "This project’s .mcp.json names 1 MCP server you haven’t turned on or off"
    )
    note.get_by_role("button", name="Review").click()
    expect(page.get_by_role("tab", name="MCP")).to_have_attribute(
        "aria-selected", "true"
    )
    checked(page, "Scope", "One project")
    expect(badges(page, "proj")).to_have_text(["To confirm"])
    with page.expect_response("**/api/config/project/mcp"):
        switch(page, "Use proj in this project").click()
    close_settings(page)
    expect(note).to_be_hidden()


# ---- leaving and coming back ------------------------------------------------------


def test_another_tab_or_reopening_settings_starts_on_the_list(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "files")
    editor(page).fill("typed")
    page.get_by_role("tab", name="Models").click()
    page.get_by_role("tab", name="MCP").click()
    expect(page.locator(ROW)).to_have_count(3)
    expect(title(page)).to_have_count(0)
    edit(page, "files")
    expect(editor(page)).to_have_value(
        pretty({"mcpServers": {"files": MASKED["files"]}})
    )
    editor(page).fill("typed again")
    close_settings(page)
    open_mcp(page)
    expect(title(page)).to_have_count(0)
    # The scope picked is kept while Settings is open, not across opening it.
    scope(page, "One project")
    page.get_by_role("tab", name="Models").click()
    page.get_by_role("tab", name="MCP").click()
    checked(page, "Scope", "One project")
    expect(row(page, "proj")).to_have_count(1)
    close_settings(page)
    open_mcp(page)
    checked(page, "Scope", "All projects")
    # Escape in the editor goes back to the list, discarding it as Back
    # does; the next Escape closes Settings.
    add_server(page)
    editor(page).fill('{"mcpServers": {"esc": {"command": "x"}}}')
    page.keyboard.press("Escape")
    expect(title(page)).to_have_count(0)
    page.keyboard.press("Escape")
    expect(page.locator("dialog.lv-dialog-xl")).to_have_count(0)
    assert [s["name"] for s in saved(page, url)] == ["files", "docs", "off"]


def test_a_change_made_elsewhere_keeps_the_open_form_and_shows_on_the_list(
    page: Any, url: str
) -> None:
    # The change is heard on the event stream: open before the change is made.
    with page.expect_response(lambda r: "/api/events" in r.url):
        load(page, url)
    open_mcp(page)
    edit(page, "files")
    editor(page).fill('{"mcpServers": {"files": {"command": "typed-here"}}}')
    with page.expect_response("**/api/config"):  # the page heard of it
        doc = {"mcpServers": {"elsewhere": {"command": "nope-elsewhere"}}}
        assert page.request.post(f"{url}api/config/mcp", data={"document": doc}).ok
    settled(page)
    expect(editor(page)).to_have_value(
        '{"mcpServers": {"files": {"command": "typed-here"}}}'
    )
    expect(title(page)).to_have_text("Edit files")
    button(page, "Back").click()
    expect(page.locator(ROW)).to_have_count(4)
    expect(row(page, "elsewhere")).to_have_count(1)


# ---- answers that arrive late ------------------------------------------------------


def test_a_save_answered_after_going_back_lands_on_the_list(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "files")
    changed = {**MASKED["files"], "args": ["late"]}
    editor(page).fill(pretty({"mcpServers": {"files": changed}}))
    release = held(page, "**/api/config/mcp/files")
    with page.expect_request("**/api/config/mcp/files"):
        button(page, "Save").click()
    expect(button(page, "Save")).to_be_disabled()  # one save at a time
    button(page, "Back").click()
    expect(row(page, "files").locator(".lv-mcp-target")).to_have_text(
        "nope-files -y dir"
    )
    release()
    toasted(page, "Saved")
    expect(row(page, "files").locator(".lv-mcp-target")).to_have_text("nope-files late")
    assert error_toasts(page) == []


def test_a_save_answered_after_a_tab_switch_draws_nothing_there(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    add_server(page)
    editor(page).fill('{"mcpServers": {"late-tab": {"command": "nope"}}}')
    release = held(page, "**/api/config/mcp")
    with page.expect_request("**/api/config/mcp"):
        button(page, "Save").click()
    assistant = page.get_by_role("tab", name="Assistant")
    assistant.click()
    instructions = pane(page).get_by_label("Custom instructions", exact=True)
    instructions.fill("A draft not saved yet")  # what a redraw would lose
    release()
    toasted(page, "Saved")
    expect(assistant).to_have_attribute("aria-selected", "true")
    expect(instructions).to_have_value("A draft not saved yet")
    expect(pane(page).locator(".lv-mcp-row, .lv-mcp-form")).to_have_count(0)
    assert error_toasts(page) == []
    page.get_by_role("tab", name="MCP").click()
    expect(row(page, "late-tab")).to_have_count(1)


def test_a_save_answered_after_settings_closed_opens_nothing(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    add_server(page)
    editor(page).fill('{"mcpServers": {"late-close": {"command": "nope"}}}')
    release = held(page, "**/api/config/mcp")
    with page.expect_request("**/api/config/mcp"):
        button(page, "Save").click()
    close_settings(page)
    release()
    toasted(page, "Saved")
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(page.locator(".lv-mcp-row, .lv-mcp-form")).to_have_count(0)
    assert error_toasts(page) == []
    open_mcp(page, rows=4)


def test_a_second_save_waits_for_the_first(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "off")
    puts = sent(page, "PUT")
    release = held(page, "**/api/config/mcp/off")
    with page.expect_request("**/api/config/mcp/off"):
        button(page, "Save").click()
    expect(button(page, "Save")).to_be_disabled()
    button(page, "Save").click(force=True)  # what a quick second click does
    editor(page).press("Control+Enter")  # nor from the keyboard
    with drained(page):
        release()
    expect(page.locator(ROW)).to_have_count(3)
    assert error_toasts(page) == []
    # Saved once, all told: no second write, now or once the first is in.
    assert len(puts) == 1


def test_a_rows_test_answered_while_a_form_is_open_leaves_the_form(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    # Held, then answered here: let through, docs' outcome would be
    # remembered for the next test.
    waiting: list[Any] = []
    page.route("**/api/config/mcp/test", lambda route: waiting.append(route))
    with page.expect_request("**/api/config/mcp/test"):
        row_button(page, "docs", "Test").click()
    expect(status(page, "docs")).to_have_text("Testing…")
    edit(page, "files")
    editor(page).fill("typed while it tested")
    route = waiting.pop()
    with drained(page, route.request):  # the answer and all it sets off
        route.fulfill(json={"results": []})
    expect(title(page)).to_have_text("Edit files")
    expect(editor(page)).to_have_value("typed while it tested")
    button(page, "Back").click()
    expect(status(page, "docs")).not_to_have_text("Testing…")
    expect(row_button(page, "docs", "Test")).to_be_enabled()


def test_a_slower_answer_for_another_project_is_dropped(
    page: Any, url: str, site: Site
) -> None:
    load(page, url)
    open_mcp(page)

    def for_ws(u: str) -> bool:
        parts = urlsplit(u)
        on = parse_qs(parts.query).get("root")
        return parts.path.endswith("/api/config/project/mcp") and on == [site.roots[0]]

    release = held(page, for_ws)
    with page.expect_request(lambda r: "/api/config/project/mcp" in r.url):
        scope(page, "One project")
    expect(pane(page).locator(".lv-cfg-hint", has_text="…")).to_have_count(1)
    with page.expect_response(lambda r: "/api/config/project/mcp" in r.url):
        project_select(page).select_option(label="ws2")
    expect(pane(page).locator(".lv-cfg-footnote")).to_be_visible()
    release()
    expect(project_select(page)).to_have_value(site.roots[1])
    expect(pane(page).locator(".lv-mcp-intro")).to_contain_text("“ws2”")
    expect(row(page, "proj")).to_have_count(0)
    expect(page.locator(ROW)).to_have_count(3)


def test_a_slow_project_list_shows_a_placeholder_then_the_servers(
    page: Any, url: str
) -> None:
    load(page, url)
    open_mcp(page)
    release = held(page, lambda u: "/api/config/project/mcp" in u)
    with page.expect_request(lambda r: "/api/config/project/mcp" in r.url):
        scope(page, "One project")
    expect(pane(page).locator(".lv-cfg-hint", has_text="…")).to_have_count(1)
    expect(page.locator(ROW)).to_have_count(0)
    release()
    expect(page.locator(ROW)).to_have_count(4)


def test_a_slow_config_shows_a_placeholder_then_the_list(page: Any, url: str) -> None:
    release = held(page, "**/api/config")
    load(page, url)
    open_settings(page)
    expect(pane(page).locator(".lv-cfg-hint")).to_have_text("…")
    expect(page.locator(ROW)).to_have_count(0)
    release()
    expect(page.locator(ROW)).to_have_count(3)


def test_a_config_that_fails_to_load_says_why_in_the_pane(page: Any, url: str) -> None:
    page.route(
        "**/api/config",
        lambda route: route.fulfill(
            status=500,
            json={"detail": {"code": "broken", "message": "config is broken"}},
        ),
    )
    load(page, url)
    open_settings(page)
    expect(pane(page).locator(".lv-cfg-error")).to_have_text("config is broken")
    expect(page.locator(ROW)).to_have_count(0)


# ---- names ---------------------------------------------------------------------


def test_the_editor_names_every_field_and_button(page: Any, url: str) -> None:
    load(page, url)
    open_mcp(page)
    edit(page, "docs")
    expect(editor(page)).to_have_count(1)
    pane(page).locator("label.lv-cfg-label", has_text="Configuration (JSON)").click()
    expect(editor(page)).to_be_focused()  # a click on the label goes to its field
    for group in ("Tool definitions", "System proxy"):
        expect(radios(page, group)).to_have_count(1)
    for name in ("Back", "Show secrets", "Test", "Cancel", "Save"):
        expect(button(page, name)).to_have_count(1)
