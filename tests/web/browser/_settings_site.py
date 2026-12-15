"""What the Settings panes' browser tests share: a ``lovia web`` on a seeded
config.json (two models that point at a closed port, so no model is ever
called), a reset that puts the server's settings back as they started after
every test, a page that records its toasts and errors, and the steps that
open Settings on a tab.

No hosted service is ever asked: the page fixture answers Web search's
connection test and a model connection's probe itself, unless a test routes
them its own way (Playwright asks the newest route first).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

import pytest

from ._harness import AUTH, expect, new_page, serving, sync_api
from .test_models_pane import record_toasts

CLOSED = "http://127.0.0.1:9/v1"
ALPHA = {
    "id": "alpha",
    "name": "Alpha",
    "model": "alpha-1",
    "flavor": "openai",
    "base_url": CLOSED,
}
BETA = {  # not OpenAI-compatible: Voice input can't borrow it
    "id": "beta",
    "name": "Beta",
    "model": "beta-1",
    "flavor": "anthropic",
    "base_url": "http://127.0.0.1:9",
}
SLOW = 20_000  # ms, for what waits on a page load or two on a slow runner

SETTINGS = "dialog.lv-dialog-xl"
PANE = "#settings-pane"

# Web search's connection test, as the page fixture answers it.
SEARCH_OK = {"ok": True, "service": "Parallel", "skipped": []}
# A model connection's probe (Voice input's model suggestions), likewise.
PROBE = {
    "outcome": "unreachable",
    "detail": "connection refused",
    "context_window": None,
    "window_from_endpoint": False,
    "models": None,
    "note": None,
}


def config_file(**sections: Any) -> str:
    """A config.json with the two models, Alpha the chat's, and ``sections``."""
    return json.dumps(
        {
            "version": 4,
            "models": [ALPHA, BETA],
            "roles": {"chat": "alpha"},
            "skills": {"dirs": []},
            **sections,
        }
    )


class Site:
    """A served home, the directories it lists (as the server names them),
    and its settings as they were when it started."""

    def __init__(self, url: str, home: Path, roots: list[str]) -> None:
        self.url = url
        self.home = home
        self.roots = roots
        self.baseline: dict[str, Any] = {}


def _ask(method: str, url: str, body: Any = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **AUTH},
    )
    with urllib.request.urlopen(req, timeout=10) as answer:
        return json.loads(answer.read() or b"null")


def call(site: Site, method: str, path: str, body: Any = None) -> Any:
    """Ask the server directly (not through a page: no route holds it)."""
    return _ask(method, site.url + path.lstrip("/"), body)


@contextlib.contextmanager
def serve(
    root: Path,
    config: str | None,
    *,
    args: tuple[str, ...] = (),
    read_only: bool = False,
    second_project: bool = False,
) -> Iterator[Site]:
    """``lovia web`` on ``config`` (None: no config.json at all), working in
    ``root/ws``; with ``second_project``, ``root/ws2`` is on its list of
    directories too."""
    home, ws = root / "home", root / "ws"
    home.mkdir(exist_ok=True)  # a test may have put an extension there
    ws.mkdir()
    path = home / "config.json"
    if config is not None:
        path.write_text(config)

    def command(port: int) -> list[str]:
        return [
            "-m",
            "lovia.web",
            "--port",
            str(port),
            "--home",
            str(home),
            *args,
            str(ws),
        ]

    try:
        if read_only:
            path.chmod(0o444)
            if os.access(path, os.W_OK):  # root, say: the bits are not enforced
                pytest.skip("permission bits do not make a file read-only here")
        with serving(command, root) as url:
            try:
                roots = [_ask("GET", f"{url}api/workspaces")["default"]]
            except urllib.error.HTTPError:  # no model yet: no workspaces either
                roots = []
            if second_project:
                ws2 = root / "ws2"
                ws2.mkdir()
                roots.append(
                    _ask("POST", f"{url}api/workspaces", {"path": str(ws2)})["root"]
                )
            site = Site(url, home, roots)
            site.baseline = _ask("GET", f"{url}api/config")
            yield site
    finally:
        if path.exists():
            path.chmod(0o644)


# ---- putting the settings back -----------------------------------------------

ASSISTANT = (
    "instructions",
    "mode",
    "auto_allow",
    "search",
    "memory",
    "subagents",
    "followups",
)
VOICE = ("connection", "base_url", "model", "language")


def _drift(now: dict[str, Any], base: dict[str, Any]) -> list[str]:
    out = []
    if now["proxy"]["trust_env"] != base["proxy"]["trust_env"]:
        out.append(f"proxy is {now['proxy']}")
    if now["keep_awake"]["on"] != base["keep_awake"]["on"]:
        out.append(f"keep awake is {now['keep_awake']}")
    for k in ASSISTANT:
        if now["assistant"][k] != base["assistant"][k]:
            out.append(f"assistant {k} is {now['assistant'][k]!r}")
    if now["search"] != base["search"]:
        out.append(f"search is {now['search']}")
    if now["skills"] != base["skills"]:
        out.append(f"skills are {now['skills']}")
    for k in (*VOICE, "api_key"):
        if now["voice"][k] != base["voice"][k]:
            out.append(f"voice {k} is {now['voice'][k]!r}")
    return out


def reset(request: Any, site: Site) -> None:
    """Put the server's settings back as they started, writing only what
    differs — nothing at all when nothing does. The seeds hold no search or
    voice key: a key left behind is cleared."""
    api = f"{site.url}api/config"
    base = site.baseline
    now = request.get(api).json()
    drift = _drift(now, base)
    if not drift:
        return

    def put(path: str, body: dict[str, Any]) -> None:
        answer = request.put(f"{api}/{path}", data=body)
        assert answer.ok, f"could not restore {path} ({drift}): {answer.text()}"

    if now["proxy"]["trust_env"] != base["proxy"]["trust_env"]:
        put("proxy", {"trust_env": base["proxy"]["trust_env"]})
    if now["keep_awake"]["on"] != base["keep_awake"]["on"]:
        put("keep-awake", {"on": base["keep_awake"]["on"]})
    edited = {
        k: base["assistant"][k]
        for k in ASSISTANT
        if now["assistant"][k] != base["assistant"][k]
    }
    if edited:
        put("assistant", edited)
    if now["search"] != base["search"]:
        for service in now["search"]["keys"]:
            put("search", {"provider": service, "api_key": ""})
        put(
            "search",
            {
                "provider": base["search"]["provider"],
                "trust_env": base["search"]["trust_env"],
            },
        )
    if now["skills"] != base["skills"]:
        put("skills", base["skills"])
    if any(now["voice"][k] != base["voice"][k] for k in (*VOICE, "api_key")):
        put("voice", {**{k: base["voice"][k] for k in VOICE}, "api_key": ""})
    left = _drift(request.get(api).json(), base)
    assert not left, f"the reset left {left} (it found {drift})"


# ---- the page -----------------------------------------------------------------


@contextlib.contextmanager
def settings_page(browser: Any, site: Site) -> Iterator[Any]:
    """A fresh page (nothing in its storage), its toasts recorded; the
    server's settings put back before and after, and no page error."""
    with new_page(browser) as fresh:
        fresh.set_default_timeout(SLOW)
        errors: list[str] = []
        fresh.on("pageerror", lambda e: errors.append(str(e)))
        record_toasts(fresh)
        fresh.route("**/api/config/search/test", lambda r: r.fulfill(json=SEARCH_OK))
        fresh.route("**/api/config/test", lambda r: r.fulfill(json=PROBE))
        # The page's own writes still on their way: the reset must come after
        # them, or one landing late is the next test's surprise.
        writes: set[Any] = set()
        fresh.on("request", lambda r: writes.add(r) if r.method != "GET" else None)
        fresh.on("requestfinished", lambda r: writes.discard(r))
        fresh.on("requestfailed", lambda r: writes.discard(r))
        # Not through the page: a route a failed test left held would hold this.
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


def wait_ready(page: Any) -> None:
    """After a reload the page did itself: wait for its start to be over."""
    page.wait_for_function("() => window.lovia")
    page.evaluate("() => window.lovia.ready")


def saved(page: Any, site: Site) -> dict[str, Any]:
    """The configuration as the server has it now (keys masked)."""
    return page.request.get(f"{site.url}api/config").json()


def pane(page: Any) -> Any:
    return page.locator(PANE)


def dialog(page: Any) -> Any:
    return page.locator(SETTINGS)


def open_settings(page: Any, tab: str | None = None) -> None:
    """Open Settings from the sidebar, then go to ``tab`` (its name)."""
    page.click("#settings-btn")
    expect(dialog(page)).to_be_visible()
    if tab is not None:
        go_to(page, tab)


def go_to(page: Any, tab: str) -> None:
    button = page.get_by_role("tab", name=tab, exact=True)
    button.click()
    expect(button).to_have_attribute("aria-selected", "true")


def close_settings(page: Any) -> None:
    page.get_by_role("button", name="Close").click()
    expect(dialog(page)).to_have_count(0)


def reopen(page: Any, tab: str | None = None) -> None:
    close_settings(page)
    open_settings(page, tab)


def segment(scope: Any, group: str) -> Any:
    """A segmented control (a radio group) by its name."""
    return scope.get_by_role("radiogroup", name=group, exact=True)


def pick(scope: Any, group: str, option: str) -> None:
    """Click ``option`` of the segmented control ``group``."""
    exactly = re.compile(rf"^\s*{re.escape(option)}\s*$")
    segment(scope, group).locator(".lv-seg-btn", has_text=exactly).click()


def checked(scope: Any, group: str) -> Any:
    """The checked option's label of the segmented control ``group``."""
    return segment(scope, group).locator(".lv-seg-btn:has(input:checked)")


def writes_to(page: Any, path: str) -> list[Any]:
    """Every request that writes to ``path`` (a URL's path) from now on."""
    out: list[Any] = []

    def keep(r: Any) -> None:
        if r.method != "GET" and r.url.split("?")[0].endswith(path):
            out.append(r)

    page.on("request", keep)
    return out


def bodies(requests: list[Any]) -> list[Any]:
    return [r.post_data_json for r in requests]


def at(path: str) -> Callable[[str], bool]:
    """A route matcher: a URL whose path is ``path``, whatever its query."""
    return lambda url: urlsplit(url).path == path


def hold_first(
    page: Any, path: str, *, status: int = 0, message: str = ""
) -> Callable[[int], None]:
    """Hold the first write to ``path``; the ones after it go on. The returned
    ``release(n)`` lets it go — refused with ``status`` and ``message`` when
    a status is given — and waits until ``n`` writes to ``path`` have been
    answered: a pick made slow, and the picks made while it is."""
    first: list[Any] = []
    answered: list[Any] = []

    def done(r: Any) -> None:
        if r.method != "GET" and urlsplit(r.url).path == path:
            answered.append(r)

    def hold(route: Any) -> None:
        if route.request.method == "GET" or first:
            route.fallback()
        else:
            first.append(route)

    page.on("requestfinished", done)
    page.route(at(path), hold)

    def turn() -> None:
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => setTimeout(r, 50)))"
        )

    def release(n: int) -> None:
        assert first, f"nothing wrote to {path}: the test proves nothing"
        turn()  # what the page sends meanwhile goes out first
        if status:
            error = {"code": "invalid_request", "message": message}
            first[0].fulfill(status=status, json={"detail": error})
        else:
            first[0].continue_()
        for _ in range(500):
            if len(answered) >= n:
                break
            page.evaluate("() => new Promise((r) => setTimeout(r, 10))")
        assert len(answered) >= n, f"{len(answered)} of {n} writes answered"
        turn()

    return release


def refuse(
    page: Any, path: str, message: str, *, status: int = 400, method: str = "write"
) -> None:
    """Answer every write to ``path`` (or every ``method`` request) with an
    error saying ``message``."""

    def answer(route: Any) -> None:
        verb = route.request.method
        if verb == method or (method == "write" and verb != "GET"):
            error = {"code": "invalid_request", "message": message}
            route.fulfill(status=status, json={"detail": error})
        else:
            route.fallback()

    page.route(at(path), answer)
