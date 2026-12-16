"""Settings → Models in a real browser: the list of models and what each row
says and offers, the form that adds or edits one (its fields, the API key that
is never shown, the extra request fields, the connection test), Make default,
Duplicate, Delete and the role pickers, and what is kept or dropped on leaving.
An answer made to arrive late must land where it belongs and nowhere else.

The models point at a closed port and no message is sent, so no model is ever
called; a connection test is answered by the test itself. Skipped without
``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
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
    sync_api,
)

pytestmark = pytest.mark.browser

CLOSED = "http://127.0.0.1:9/v1"
ALPHA_KEY = "sk-test-alpha-1234"  # shown masked as "sk-…1234"

# The configuration every test starts from and leaves behind, in list order.
MODELS: list[dict[str, Any]] = [
    {
        "id": "alpha",
        "name": "Alpha",
        "model": "alpha-1",
        "flavor": "openai",
        "base_url": CLOSED,
        "api_key": ALPHA_KEY,
        "context_window": None,
        "max_tokens": None,
        "vision": "auto",
        "extra_body": {},
        "trust_env": None,
        "note": None,
    },
    {
        "id": "beta",
        "name": "Beta",
        "model": "beta-1",
        "flavor": "anthropic",
        "base_url": "http://127.0.0.1:9",
        "api_key": "",
        "context_window": 64000,
        "max_tokens": None,
        "vision": "off",
        "extra_body": {"thinking": {"type": "adaptive"}},
        "trust_env": None,
        "note": "slow but careful",
    },
    {
        "id": "gamma",
        "name": None,
        "model": "gamma-1",
        "flavor": "openai",
        "base_url": None,
        "api_key": "",
        "context_window": None,
        "max_tokens": None,
        "vision": "auto",
        "extra_body": {},
        "trust_env": None,
        "note": None,
    },
]
ROLES: dict[str, Any] = {"chat": "alpha", "vision": None, "aux": None}
SLOW = 20_000  # ms, for what waits on a page load or two on a slow runner

PANE = "#settings-pane"
ROW = f"{PANE} .lv-model-row"
CHIP = "#model-chip .lv-model-chip-label"
MENU_NAMES = ".lv-model-chip-menu [role=menuitemradio] .lv-model-chip-item-name"


def _config_file(models: list[dict[str, Any]], chat: str | None) -> str:
    stored = [{k: v for k, v in m.items() if v not in (None, "")} for m in models]
    return json.dumps(
        {
            "version": 4,
            "models": stored,
            "roles": {**ROLES, "chat": chat},
            "skills": {"dirs": []},
        }
    )


@contextlib.contextmanager
def _server(root: Path, config: str, *, read_only: bool = False) -> Iterator[str]:
    home, ws = root / "home", root / "ws"
    home.mkdir()
    ws.mkdir()
    path = home / "config.json"
    path.write_text(config)

    def command(port: int) -> list[str]:
        return ["-m", "lovia.web", "--port", str(port), "--home", str(home), str(ws)]

    try:
        if read_only:
            path.chmod(0o444)
            if os.access(path, os.W_OK):  # root, say: the bits are not enforced
                pytest.skip("permission bits do not make a file read-only here")
        with serving(command, root) as served:
            yield served
    finally:
        path.chmod(0o644)


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with _server(
        tmp_path_factory.mktemp("models-pane"), _config_file(MODELS, "alpha")
    ) as u:
        yield u


def _as_served(m: dict[str, Any]) -> dict[str, Any]:
    """A seeded model as ``GET /api/config`` describes it (the key masked)."""
    key = m["api_key"]
    return {
        **{k: v for k, v in m.items() if k != "api_key"},
        "api_key": {"set": bool(key), "hint": f"{key[:3]}…{key[-4:]}" if key else None},
    }


def _drift(doc: dict[str, Any]) -> list[str]:
    """How the served config differs from the seed; empty when it doesn't."""
    out = []
    served = {m["id"]: m for m in doc["models"]}
    if list(served) != [m["id"] for m in MODELS]:
        out.append(f"models are {list(served)}")
    for m in MODELS:
        want, have = _as_served(m), served.get(m["id"])
        if have is not None:
            diff = sorted(k for k in want if have.get(k) != want[k])
            if diff:
                out.append(f"{m['id']}'s {', '.join(diff)} changed")
    if {k: doc["roles"].get(k) for k in ROLES} != ROLES:
        out.append(f"roles are {doc['roles']}")
    return out


def reset(request: Any, url: str) -> None:
    """Put the server back on ``MODELS`` and ``ROLES``, in order, writing only
    what differs — nothing at all when the config is as seeded, so a test
    that changed nothing never depends on a write endpoint. A model can only
    be added at the end: everything after the first one out of place is
    deleted and added again."""
    api = f"{url}api/config"
    drift = _drift(request.get(api).json())
    if not drift:
        return
    seed = [m["id"] for m in MODELS]
    first = MODELS[0]

    def ok(answer: Any, what: str) -> None:
        assert answer.ok, f"could not restore {what} ({drift}): {answer.text()}"

    def served() -> dict[str, Any]:
        return request.get(api).json()

    if first["id"] not in [m["id"] for m in served()["models"]]:
        ok(request.post(f"{api}/models", data=first), f"model {first['id']}")
    if served()["roles"].get("chat") != ROLES["chat"]:  # the default can't go
        ok(request.put(f"{api}/roles", data=ROLES), "the roles")
    have = [m["id"] for m in served()["models"]]
    kept = 0
    while kept < min(len(have), len(seed)) and have[kept] == seed[kept]:
        kept += 1
    for extra in have[kept:]:
        if extra != first["id"]:
            ok(request.delete(f"{api}/models/{extra}"), f"the list (deleting {extra})")
    kept = max(kept, 1)  # the default alone is left at the head
    now = {m["id"]: m for m in served()["models"]}
    for i, m in enumerate(MODELS):
        if i >= kept:
            ok(request.post(f"{api}/models", data=m), f"model {m['id']}")
        elif any(now[m["id"]].get(k) != v for k, v in _as_served(m).items()):
            body = {k: v for k, v in m.items() if k != "id"}
            ok(request.put(f"{api}/models/{m['id']}", data=body), f"model {m['id']}")
    if {k: served()["roles"].get(k) for k in ROLES} != ROLES:
        ok(request.put(f"{api}/roles", data=ROLES), "the roles")
    left = _drift(served())
    assert not left, f"the reset left {left} (it found {drift})"


@pytest.fixture
def page(browser: Any, url: str) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        # Waits for the server's answers (a write rebuilds the assistant) and
        # for a page load get room on a slow runner; expect() keeps its 5 s.
        fresh.set_default_timeout(SLOW)
        errors: list[str] = []
        fresh.on("pageerror", lambda e: errors.append(str(e)))
        record_toasts(fresh)
        # The page's own writes still on their way: the reset must come after
        # them, or one landing late is the next test's surprise.
        writes: set[Any] = set()
        fresh.on("request", lambda r: writes.add(r) if r.method != "GET" else None)
        fresh.on("requestfinished", lambda r: writes.discard(r))
        fresh.on("requestfailed", lambda r: writes.discard(r))
        # Not through the page: a route a failed test left held would hold this.
        reset(fresh.request, url)
        yield fresh
        while writes:
            try:
                fresh.wait_for_event("requestfinished", timeout=10_000)
            except sync_api.TimeoutError:
                break  # held by a route: it goes nowhere once the page closes
        fresh.close()
        reset(fresh.request, url)
        assert errors == []


def record_toasts(page: Any) -> None:
    """Keep every toast the page shows, so a test can ask about one after it
    has timed out (3.2 s is short on a slow runner). Shown means given
    ``lv-show`` (until then the CSS keeps it transparent), not inserted."""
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


def saved(page: Any, url: str) -> dict[str, Any]:
    """The configuration as the server has it now (keys masked)."""
    return page.request.get(f"{url}api/config").json()


def saved_model(page: Any, url: str, model_id: str) -> dict[str, Any]:
    found = [m for m in saved(page, url)["models"] if m["id"] == model_id]
    assert found, f"no model {model_id!r} on the server"
    return found[0]


def names(*shown: str) -> list[re.Pattern[str]]:
    """A row's name as drawn: the name, then its badges."""
    return [re.compile(rf"^{re.escape(n)}(Default|No images)*$") for n in shown]


def pane(page: Any) -> Any:
    return page.locator(PANE)


def open_settings(page: Any) -> None:
    page.click("#settings-btn")
    page.get_by_role("tab", name="Models").click()


def open_models(page: Any, rows: int = 3) -> None:
    open_settings(page)
    expect(page.locator(ROW)).to_have_count(rows)


def close_settings(page: Any) -> None:
    page.get_by_role("button", name="Close").click()
    expect(page.locator("dialog.lv-dialog-xl")).to_have_count(0)


def row(page: Any, i: int) -> Any:
    return page.locator(ROW).nth(i)


def open_form(page: Any, i: int) -> None:
    row(page, i).locator(".lv-model-row-info").click()
    expect(form_title(page)).to_have_text("Edit model")


def form_title(page: Any) -> Any:
    return pane(page).locator(".lv-cfg-form-head .lv-cfg-pane-title")


def button(page: Any, name: str) -> Any:
    return pane(page).get_by_role("button", name=name, exact=True)


def add_model(page: Any) -> None:
    pane(page).get_by_role("button", name=re.compile(r"\bAdd model$")).click()
    expect(form_title(page)).to_have_text("New model")


def labelled(page: Any, name: str) -> Any:
    return pane(page).get_by_label(name, exact=True)


def radios(page: Any, group: str) -> Any:
    return pane(page).get_by_role("radiogroup", name=group)


def choose(page: Any, group: str, option: str) -> None:
    radios(page, group).locator(".lv-seg-btn", has_text=option).click()
    expect(radios(page, group).get_by_role("radio", name=option)).to_be_checked()


def advanced(page: Any) -> Any:
    return pane(page).locator(".lv-cfg-advanced-set")


def open_advanced(page: Any) -> None:
    pane(page).locator(".lv-cfg-advanced summary").click()
    expect(pane(page).locator(".lv-cfg-advanced")).to_have_attribute("open", "")


def fold_advanced(page: Any) -> None:
    """Fold the section: its row says what is set only while folded."""
    pane(page).locator(".lv-cfg-advanced summary").click()
    expect(pane(page).locator(".lv-cfg-advanced")).not_to_have_attribute("open", "")
    expect(advanced(page)).to_be_visible()


def extras(page: Any) -> Any:
    return pane(page).locator(".lv-cfg-extra textarea")


def save(page: Any, path: str) -> Any:
    """Click Save and wait for its write to be answered."""
    with page.expect_response(
        lambda r: r.url.endswith(path) and r.request.method != "GET"
    ) as answer:
        button(page, "Save").click()
    return answer.value


def chip_menu(page: Any) -> Any:
    page.click("#model-chip")
    return page.locator(MENU_NAMES)


def settled(page: Any) -> None:
    """Let the page's handlers run out their turn: a frame, then a task."""
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => setTimeout(r, 0)))"
    )


def sent(page: Any, method: str) -> list[Any]:
    """Every ``method`` request the page makes from now on."""
    out: list[Any] = []
    page.on("request", lambda r: out.append(r) if r.method == method else None)
    return out


# A connection test's answer as the server words it (``TestOut``), so no test
# depends on what happens to listen at the models' port.
UNREACHABLE = {
    "outcome": "unreachable",
    "detail": "connection refused",
    "context_window": None,
    "window_from_endpoint": False,
    "models": None,
    "note": None,
}


def probes(page: Any) -> list[Any]:
    """Hold every connection test, for the test to answer itself."""
    waiting: list[Any] = []
    page.route("**/api/config/test", lambda route: waiting.append(route))
    return waiting


# ---- the list ---------------------------------------------------------------


def test_the_list_shows_each_model_with_its_id_host_and_marks(
    page: Any, url: str
) -> None:
    load(page, url)
    open_models(page)
    expect(pane(page).locator(".lv-model-row-name")).to_have_text(
        names("Alpha", "Beta", "gamma-1")
    )
    # The model ID and the endpoint's host; none for a model on its flavor's default.
    expect(pane(page).locator(".lv-model-row-meta")).to_have_text(
        ["alpha-1 · 127.0.0.1:9", "beta-1 · 127.0.0.1:9", "gamma-1"]
    )
    expect(row(page, 0).locator(".lv-badge")).to_have_text(["Default"])
    expect(row(page, 1).locator(".lv-badge")).to_have_text(["No images"])
    expect(row(page, 2).locator(".lv-badge")).to_have_count(0)
    # The default can be neither made default nor deleted; the others can.
    for i in (1, 2):
        expect(row(page, i).locator("button")).to_have_text(
            ["Duplicate", "Make default", "Delete"]
        )
    expect(row(page, 0).locator("button")).to_have_text(["Duplicate"])
    for i in range(3):
        expect(row(page, i)).to_have_attribute("role", "button")
        expect(row(page, i)).to_have_attribute("tabindex", "0")
    # The role pickers, under the list.
    expect(pane(page).get_by_text("Role assignment")).to_be_visible()
    vision = pane(page).get_by_role("combobox", name=re.compile("^Vision"))
    aux = pane(page).get_by_role("combobox", name=re.compile("^Aux tasks"))
    expect(vision.locator("option")).to_have_text(["Off", "Alpha", "Beta", "gamma-1"])
    expect(vision).to_have_value("")
    expect(aux.locator("option")).to_have_text(
        ["Follow the chat model", "Alpha", "Beta", "gamma-1", "Off"]
    )
    expect(aux).to_have_value("")
    expect(pane(page).get_by_role("note")).to_have_count(0)  # writable: no notice


def test_a_row_opens_its_form_by_click_enter_or_space(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    # On its name: the row's middle may be one of its buttons (Duplicate…).
    row(page, 1).locator(".lv-model-row-name").click()
    expect(form_title(page)).to_have_text("Edit model")
    expect(labelled(page, "Model ID")).to_have_value("beta-1")
    expect(labelled(page, "Display name")).to_have_value("Beta")  # not a copy
    button(page, "Back").click()
    expect(page.locator(ROW)).to_have_count(3)
    row(page, 2).focus()
    page.keyboard.press("Enter")
    expect(labelled(page, "Model ID")).to_have_value("gamma-1")
    button(page, "Back").click()
    row(page, 0).focus()
    page.keyboard.press(" ")
    expect(labelled(page, "Model ID")).to_have_value("alpha-1")


def test_an_unconfigured_server_lists_nothing_and_its_first_model_starts_it(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    with _server(tmp_path, _config_file([], None)) as url, new_page(browser) as page:
        page.set_default_timeout(SLOW)
        load(page, url)
        open_settings(page)
        # It starts on the form; the empty list is behind it.
        expect(form_title(page)).to_have_text("New model")
        button(page, "Back").click()
        expect(pane(page).locator(".lv-model-list")).to_have_text(
            "No models configured yet."
        )
        expect(pane(page).get_by_text("Role assignment")).to_have_count(0)
        expect(page.locator(ROW)).to_have_count(0)
        add_model(page)
        expect(form_title(page)).to_have_text("New model")
        labelled(page, "Base URL").fill(CLOSED)
        labelled(page, "Model ID").fill("first-1")
        labelled(page, "Display name").fill("First")
        page.evaluate("() => { window.__before = true }")
        button(page, "Save").click()
        # The server now has its assistant: the page starts over as a chat,
        # reloaded once or twice (by the save and by the config event). The
        # chip names a model only on a page that started configured, and no
        # reload is asked for from there.
        expect(page.locator(CHIP)).to_have_text("First", timeout=SLOW)
        assert page.evaluate("() => window.__before") is None
        expect(page.locator("dialog.lv-dialog-xl")).to_have_count(0)
        open_models(page, rows=1)
        expect(pane(page).locator(".lv-model-row-name")).to_have_text(names("First"))
        expect(row(page, 0).locator(".lv-badge")).to_have_text(["Default"])


def test_a_read_only_config_says_so_and_refuses_every_change(
    browser: Any,  # noqa: F811  (the fixture)
    tmp_path: Path,
) -> None:
    config = _config_file(MODELS[:2], "alpha")
    with _server(tmp_path, config, read_only=True) as url, new_page(browser) as page:
        page.set_default_timeout(SLOW)
        record_toasts(page)
        load(page, url)
        open_models(page, rows=2)
        notice = pane(page).get_by_role("note")
        expect(notice).to_contain_text("config.json isn't writable")
        # What would write is not offered; a model still opens, to be read.
        expect(
            pane(page).get_by_role("button", name=re.compile(r"\bAdd model$"))
        ).to_be_disabled()
        for i in range(2):
            expect(
                row(page, i).get_by_role("button", name="Duplicate")
            ).to_be_disabled()
        for name in ("Make default", "Delete"):
            expect(row(page, 1).get_by_role("button", name=name)).to_be_disabled()
        for role in ("^Vision", "^Aux tasks"):
            expect(
                pane(page).get_by_role("combobox", name=re.compile(role))
            ).to_be_disabled()
        expect(row(page, 0).locator(".lv-badge")).to_have_text(["Default"])
        open_form(page, 0)
        expect(notice).to_contain_text("config.json isn't writable")  # above the form
        labelled(page, "Display name").fill("Renamed")
        button(page, "Save").click()
        expect(pane(page).locator(".lv-cfg-error")).to_be_visible()
        expect(pane(page).locator(".lv-cfg-error")).to_contain_text("writable")
        expect(form_title(page)).to_have_text("Edit model")
        expect(labelled(page, "Display name")).to_have_value("Renamed")
        assert saved_model(page, url, "alpha")["name"] == "Alpha"


# ---- adding a model -----------------------------------------------------------


def test_add_opens_an_empty_form(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    add_model(page)
    expect(form_title(page)).to_have_text("New model")
    expect(
        radios(page, "API format").get_by_role("radio", name="OpenAI-compatible")
    ).to_be_checked()
    for name in ("Base URL", "Model ID", "Display name", "Note for the assistant"):
        expect(labelled(page, name)).to_have_value("")
    defaults = saved(page, url)["defaults"]
    expect(labelled(page, "Base URL")).to_have_attribute(
        "placeholder", defaults["openai_base_url"]
    )
    expect(labelled(page, "Note for the assistant")).to_have_attribute(
        "maxlength", "200"
    )
    # No key yet: a field to type one, and nothing to keep.
    key = pane(page).locator(".lv-cfg-key input")
    expect(key).to_have_attribute("type", "password")
    expect(key).to_have_value("")
    expect(button(page, "Keep current")).to_have_count(0)
    expect(advanced(page)).to_have_text("All defaults")
    # Nothing to test without a model ID.
    test = button(page, "Test connection")
    expect(test).to_be_disabled()
    expect(test).to_have_attribute("title", "Enter a model ID first")
    labelled(page, "Model ID").fill("x")
    expect(test).to_be_enabled()
    labelled(page, "Model ID").fill(" ")
    expect(test).to_be_disabled()


def test_a_new_model_without_a_model_id_is_refused_and_the_form_stays(
    page: Any, url: str
) -> None:
    load(page, url)
    open_models(page)
    add_model(page)
    labelled(page, "Display name").fill("Nameless")
    button(page, "Save").click()  # refused here or by the server, as may be
    model = labelled(page, "Model ID")
    expect(model).to_be_focused()
    said = page.locator(f"#{model.get_attribute('aria-describedby')}")
    expect(said).to_be_visible()
    expect(said).to_have_text("Model ID is required")
    expect(form_title(page)).to_have_text("New model")
    expect(labelled(page, "Display name")).to_have_value("Nameless")
    expect(button(page, "Save")).to_be_enabled()
    assert len(saved(page, url)["models"]) == 3
    # Given a model ID, the same form saves.
    labelled(page, "Model ID").fill("named-1")
    save(page, "/api/config/models")
    expect(page.locator(ROW)).to_have_count(4)


def test_a_new_model_is_listed_saved_kept_and_offered_on_the_chip(
    page: Any, url: str
) -> None:
    load(page, url)
    open_models(page)
    add_model(page)
    choose(page, "API format", "Anthropic")
    labelled(page, "Base URL").fill("http://127.0.0.1:9/anthropic")
    pane(page).locator(".lv-cfg-key input").fill("sk-test-delta-5678")
    labelled(page, "Model ID").fill("delta-1")
    labelled(page, "Display name").fill("Delta")
    labelled(page, "Note for the assistant").fill("for tests")
    open_advanced(page)
    labelled(page, "Context window").fill("128,000")
    labelled(page, "Max output tokens").fill("4096")
    choose(page, "Vision capability", "Not supported")
    choose(page, "System proxy", "Direct")
    fold_advanced(page)
    expect(advanced(page)).to_have_text(
        "context 128,000 · output cap 4,096 · Vision capability: Not supported · Direct"
    )
    open_advanced(page)
    pane(page).locator(".lv-cfg-extra-chips .lv-chip", has_text="cache_ttl").click()
    expect(extras(page)).to_have_value('{\n  "cache_ttl": "1h"\n}')
    posted = save(page, "/api/config/models")
    assert posted.status == 201
    assert posted.request.post_data_json == {
        "name": "Delta",
        "model": "delta-1",
        "flavor": "anthropic",
        "base_url": "http://127.0.0.1:9/anthropic",
        "context_window": 128000,
        "max_tokens": 4096,
        "vision": "off",
        "extra_body": {"cache_ttl": "1h"},
        "trust_env": False,
        "note": "for tests",
        "api_key": "sk-test-delta-5678",
    }
    toasted(page, "Saved")
    expect(page.locator(ROW)).to_have_count(4)
    expect(pane(page).locator(".lv-model-row-name")).to_have_text(
        names("Alpha", "Beta", "gamma-1", "Delta")
    )
    expect(row(page, 3).locator(".lv-model-row-meta")).to_have_text(
        "delta-1 · 127.0.0.1:9"
    )
    expect(row(page, 3).locator(".lv-badge")).to_have_text(["No images"])
    delta = saved_model(page, url, "delta")
    assert delta["api_key"] == {"set": True, "hint": "sk-…5678"}
    assert delta["context_window"] == 128000 and delta["trust_env"] is False
    # Kept: a fresh page shows it, in the list and on the chip.
    load(page, url)
    expect(chip_menu(page)).to_have_text(["Alpha", "Beta", "gamma-1", "Delta"])
    page.keyboard.press("Escape")
    open_models(page, rows=4)
    expect(row(page, 3).locator(".lv-model-row-name")).to_have_text(names("Delta"))


def test_numbers_that_are_not_positive_are_saved_as_unset(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    add_model(page)
    labelled(page, "Base URL").fill(CLOSED)
    labelled(page, "Model ID").fill("eps-1")
    open_advanced(page)
    labelled(page, "Context window").fill("lots")
    labelled(page, "Max output tokens").fill("0")
    fold_advanced(page)
    expect(advanced(page)).to_have_text("All defaults")
    body = save(page, "/api/config/models").request.post_data_json
    assert body["context_window"] is None and body["max_tokens"] is None
    assert body["name"] is None and body["note"] is None
    assert "api_key" not in body  # nothing typed: no key
    expect(page.locator(ROW)).to_have_count(4)
    expect(row(page, 3).locator(".lv-model-row-name")).to_have_text(names("eps-1"))


# ---- editing a model ----------------------------------------------------------


def test_the_edit_form_shows_the_saved_values(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 1)
    expect(
        radios(page, "API format").get_by_role("radio", name="Anthropic")
    ).to_be_checked()
    expect(labelled(page, "Base URL")).to_have_value("http://127.0.0.1:9")
    expect(labelled(page, "Model ID")).to_have_value("beta-1")
    expect(labelled(page, "Display name")).to_have_value("Beta")
    expect(labelled(page, "Note for the assistant")).to_have_value("slow but careful")
    # Folded, its row says what is set inside.
    expect(advanced(page)).to_have_text(
        "context 64,000 · Vision capability: Not supported · Extra request fields"
    )
    expect(labelled(page, "Context window")).to_be_hidden()
    open_advanced(page)
    expect(labelled(page, "Context window")).to_have_value("64000")
    expect(labelled(page, "Max output tokens")).to_have_value("")
    expect(labelled(page, "Max output tokens")).to_have_attribute(
        "placeholder", "Default 16,384"
    )
    expect(
        radios(page, "Vision capability").get_by_role("radio", name="Not supported")
    ).to_be_checked()
    expect(
        radios(page, "System proxy").get_by_role("radio", name="Default")
    ).to_be_checked()
    assert json.loads(extras(page).input_value()) == {"thinking": {"type": "adaptive"}}
    # Beta has no key: a field to type one.
    expect(pane(page).locator(".lv-cfg-key input[type=password]")).to_have_value("")
    button(page, "Back").click()
    open_form(page, 0)
    # Alpha's key: set, masked, never in a field.
    expect(pane(page).locator(".lv-cfg-key-mask")).to_have_text("Set · sk-…1234")
    expect(pane(page).locator(".lv-cfg-key input")).to_have_count(0)
    expect(button(page, "Replace")).to_be_visible()
    expect(button(page, "Clear")).to_be_visible()
    assert ALPHA_KEY not in page.content()


def test_an_edit_changes_the_list_the_server_and_the_chip(page: Any, url: str) -> None:
    load(page, url)
    expect(page.locator(CHIP)).to_have_text("Alpha")
    open_models(page)
    open_form(page, 0)
    labelled(page, "Display name").fill("Alpha Prime")
    labelled(page, "Note for the assistant").fill("the usual")
    body = save(page, "/api/config/models/alpha").request.post_data_json
    # The key was not retyped: it is not sent, and the server keeps it.
    assert "api_key" not in body
    toasted(page, "Saved")
    expect(pane(page).locator(".lv-model-row-name")).to_have_text(
        names("Alpha Prime", "Beta", "gamma-1")
    )
    alpha = saved_model(page, url, "alpha")
    assert alpha["name"] == "Alpha Prime" and alpha["note"] == "the usual"
    assert alpha["api_key"] == {"set": True, "hint": "sk-…1234"}
    close_settings(page)
    expect(page.locator(CHIP)).to_have_text("Alpha Prime")
    load(page, url)
    open_models(page)
    expect(row(page, 0).locator(".lv-model-row-name")).to_have_text(
        names("Alpha Prime")
    )


def test_replace_takes_a_new_key_and_keep_current_goes_back(
    page: Any, url: str
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    button(page, "Replace").click()
    key = pane(page).locator(".lv-cfg-key input[type=password]")
    expect(key).to_be_focused()
    page.keyboard.type("sk-typed-then-dropped")
    button(page, "Keep current").click()
    expect(pane(page).locator(".lv-cfg-key-mask")).to_have_text("Set · sk-…1234")
    button(page, "Replace").click()
    expect(key).to_have_value("")  # what was typed went with Keep current
    key.fill("sk-test-new-98765")
    assert save(page, "/api/config/models/alpha").request.post_data_json["api_key"] == (
        "sk-test-new-98765"
    )
    expect(page.locator(ROW)).to_have_count(3)
    assert saved_model(page, url, "alpha")["api_key"] == {
        "set": True,
        "hint": "sk-…8765",
    }
    open_form(page, 0)
    expect(pane(page).locator(".lv-cfg-key-mask")).to_have_text("Set · sk-…8765")


def test_clear_removes_the_key_on_save(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    button(page, "Clear").click()
    expect(pane(page).locator(".lv-cfg-key-mask")).to_have_text(
        "Not set (fine for keyless gateways)"
    )
    expect(button(page, "Keep current")).to_be_visible()
    button(page, "Keep current").click()  # changed my mind…
    expect(pane(page).locator(".lv-cfg-key-mask")).to_have_text("Set · sk-…1234")
    button(page, "Clear").click()  # …and back
    assert (
        save(page, "/api/config/models/alpha").request.post_data_json["api_key"] == ""
    )
    expect(page.locator(ROW)).to_have_count(3)
    assert saved_model(page, url, "alpha")["api_key"] == {"set": False, "hint": None}
    open_form(page, 0)
    expect(pane(page).locator(".lv-cfg-key input[type=password]")).to_have_value("")
    expect(button(page, "Keep current")).to_have_count(0)


def test_cancel_and_back_discard_the_edit(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    puts = sent(page, "PUT")
    for leave in ("Cancel", "Back"):
        open_form(page, 1)
        labelled(page, "Display name").fill(f"Not {leave}")
        button(page, leave).click()
        expect(page.locator(ROW)).to_have_count(3)
        expect(row(page, 1).locator(".lv-model-row-name")).to_have_text(names("Beta"))
        open_form(page, 1)
        expect(labelled(page, "Display name")).to_have_value("Beta")
        button(page, "Back").click()
        expect(page.locator(ROW)).to_have_count(3)
    assert puts == []
    assert saved_model(page, url, "beta")["name"] == "Beta"


def test_the_api_format_sets_the_hints_and_the_presets(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    add_model(page)
    defaults = saved(page, url)["defaults"]
    open_advanced(page)
    chips = pane(page).locator(".lv-cfg-extra-chips .lv-chip")
    expect(chips).to_have_text(["reasoning_effort", "chat_template_kwargs", "thinking"])
    expect(labelled(page, "Max output tokens")).to_have_attribute(
        "placeholder", "Empty: the provider decides"
    )
    extras(page).fill('{"kept": true}')
    choose(page, "API format", "Anthropic")
    expect(chips).to_have_text(
        ["output_config.effort", "thinking", "cache_system", "cache_ttl"]
    )
    expect(labelled(page, "Base URL")).to_have_attribute(
        "placeholder", defaults["anthropic_base_url"]
    )
    expect(labelled(page, "Max output tokens")).to_have_attribute(
        "placeholder", "Default 16,384"
    )
    expect(extras(page)).to_have_value('{"kept": true}')  # the JSON is left alone
    choose(page, "API format", "OpenAI-compatible")
    expect(chips).to_have_text(["reasoning_effort", "chat_template_kwargs", "thinking"])
    expect(labelled(page, "Base URL")).to_have_attribute(
        "placeholder", defaults["openai_base_url"]
    )


# ---- extra request fields -----------------------------------------------------


def test_a_preset_adds_its_fields_and_keeps_the_rest(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 2)  # gamma: OpenAI-compatible, nothing set
    open_advanced(page)
    expect(extras(page)).to_have_value("")
    extras(page).fill('{"a": 1, "chat_template_kwargs": {"x": 1}}')
    fold_advanced(page)
    expect(advanced(page)).to_have_text("Extra request fields")
    open_advanced(page)
    pane(page).locator(".lv-chip", has_text="chat_template_kwargs").click()
    expect(extras(page)).to_be_focused()
    merged = {"a": 1, "chat_template_kwargs": {"x": 1, "enable_thinking": False}}
    assert json.loads(extras(page).input_value()) == merged
    pane(page).locator(".lv-chip", has_text="reasoning_effort").click()
    merged["reasoning_effort"] = "medium"
    assert json.loads(extras(page).input_value()) == merged
    assert (
        save(page, "/api/config/models/gamma").request.post_data_json["extra_body"]
        == merged
    )
    expect(page.locator(ROW)).to_have_count(3)
    assert saved_model(page, url, "gamma")["extra_body"] == merged


def test_json_that_is_not_an_object_is_refused_before_saving(
    page: Any, url: str
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 1)
    open_advanced(page)
    error = pane(page).locator(".lv-cfg-extra-error")
    expect(error).to_be_hidden()
    for bad in ("[1, 2]", '{"thinking": '):
        extras(page).fill(bad)
        expect(error).to_have_text("Must be a JSON object")
        expect(extras(page)).to_have_class(re.compile(r"\blv-invalid\b"))
        # A preset would drop what is there: it waits for the JSON to be fixed.
        pane(page).locator(".lv-chip", has_text="cache_system").click()
        expect(extras(page)).to_have_value(bad)
    puts = sent(page, "PUT")
    # Folded away, Save opens the section and puts the cursor in the JSON.
    pane(page).locator(".lv-cfg-advanced summary").click()
    expect(pane(page).locator(".lv-cfg-advanced")).not_to_have_attribute("open", "")
    button(page, "Save").click()
    expect(pane(page).locator(".lv-cfg-advanced")).to_have_attribute("open", "")
    expect(extras(page)).to_be_focused()
    expect(form_title(page)).to_have_text("Edit model")
    assert puts == []
    # Emptied, it is valid again and saves as no fields.
    extras(page).fill("")
    expect(error).to_be_hidden()
    expect(extras(page)).not_to_have_class(re.compile(r"\blv-invalid\b"))
    assert (
        save(page, "/api/config/models/beta").request.post_data_json["extra_body"] == {}
    )
    expect(page.locator(ROW)).to_have_count(3)
    assert saved_model(page, url, "beta")["extra_body"] == {}


# ---- the connection test ------------------------------------------------------


def test_a_saved_models_test_uses_its_kept_key_and_says_it_failed(
    page: Any, url: str
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    test = button(page, "Test connection")
    result = pane(page).locator(".lv-cfg-test-result")
    waiting = probes(page)
    with page.expect_request("**/api/config/test") as asked:
        test.click()
    body = asked.value.post_data_json
    assert body["profile_id"] == "alpha" and "api_key" not in body
    assert body["model"] == "alpha-1" and body["base_url"] == CLOSED
    expect(test).to_be_disabled()
    expect(result).to_have_text("Testing…")
    assert len(waiting) == 1
    waiting.pop().fulfill(json=UNREACHABLE)
    expect(result).to_have_text("✗ Cannot reach the endpoint (connection refused)")
    expect(result).to_have_class(re.compile(r"\blv-bad\b"))
    expect(test).to_be_enabled()
    expect(form_title(page)).to_have_text("Edit model")


def test_a_new_models_test_sends_the_key_as_typed(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    add_model(page)
    labelled(page, "Base URL").fill(CLOSED)
    pane(page).locator(".lv-cfg-key input").fill("sk-test-typed-0000")
    labelled(page, "Model ID").fill("probe-1")
    page.route("**/api/config/test", lambda route: route.fulfill(json=UNREACHABLE))
    with page.expect_request("**/api/config/test") as asked:
        button(page, "Test connection").click()
    body = asked.value.post_data_json
    assert body["api_key"] == "sk-test-typed-0000" and "profile_id" not in body
    result = pane(page).locator(".lv-cfg-test-result")
    expect(result).to_have_text("✗ Cannot reach the endpoint (connection refused)")
    expect(result).to_have_class(re.compile(r"\blv-bad\b"))
    assert len(saved(page, url)["models"]) == 3  # a test saves nothing


# ---- make default, duplicate, delete, roles ---------------------------------------


def test_make_default_moves_the_mark_and_the_chip(page: Any, url: str) -> None:
    load(page, url)
    expect(page.locator(CHIP)).to_have_text("Alpha")
    open_models(page)
    with page.expect_response("**/api/config/roles"):
        row(page, 1).get_by_role("button", name="Make default").click()
    toasted(page, "The default model is now Beta")
    expect(row(page, 1).locator(".lv-badge")).to_have_text(["Default", "No images"])
    expect(row(page, 0).locator(".lv-badge")).to_have_count(0)
    expect(row(page, 0).locator("button")).to_have_text(
        ["Duplicate", "Make default", "Delete"]
    )
    expect(row(page, 1).locator("button")).to_have_text(["Duplicate"])
    expect(form_title(page)).to_have_count(0)  # the row's button did not open it
    assert saved(page, url)["roles"]["chat"] == "beta"
    close_settings(page)
    expect(page.locator(CHIP)).to_have_text("Beta")


def test_duplicate_opens_the_copy_with_the_key_kept(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    with page.expect_response("**/api/config/models/alpha/duplicate"):
        row(page, 0).get_by_role("button", name="Duplicate").click()
    expect(form_title(page)).to_have_text("Edit model")
    expect(labelled(page, "Display name")).to_have_value("Alpha copy")
    expect(labelled(page, "Model ID")).to_have_value("alpha-1")
    expect(pane(page).locator(".lv-cfg-key-mask")).to_have_text("Set · sk-…1234")
    button(page, "Back").click()
    expect(pane(page).locator(".lv-model-row-name")).to_have_text(
        names("Alpha", "Beta", "gamma-1", "Alpha copy")
    )
    copy = saved_model(page, url, "alpha-copy")
    assert copy["api_key"] == {"set": True, "hint": "sk-…1234"}
    assert saved(page, url)["roles"]["chat"] == "alpha"


def test_delete_asks_first_and_cancel_or_escape_keep_the_model(
    page: Any, url: str
) -> None:
    load(page, url)
    open_models(page)
    deletes = sent(page, "DELETE")
    confirm = page.get_by_role("dialog").filter(has_text='Delete model "gamma-1"?')
    # The element itself: the answer is taken when it closes and is removed,
    # after it stops being a visible dialog.
    question = page.locator("dialog.lv-custom-dialog", has_text="Delete model")
    row(page, 2).get_by_role("button", name="Delete").click()
    expect(confirm).to_be_visible()
    expect(form_title(page)).to_have_count(0)
    confirm.get_by_role("button", name="Cancel").click()
    expect(question).to_have_count(0)
    settled(page)
    assert deletes == []
    row(page, 2).get_by_role("button", name="Delete").click()
    expect(confirm).to_be_visible()
    page.keyboard.press("Escape")  # closes the question, not Settings
    expect(question).to_have_count(0)
    settled(page)
    assert deletes == []
    assert len(saved(page, url)["models"]) == 3
    expect(page.locator(ROW)).to_have_count(3)
    expect(row(page, 2).locator(".lv-model-row-name")).to_have_text(names("gamma-1"))
    assert deletes == []  # nor once the server was asked something since


def test_delete_confirmed_removes_the_model_everywhere(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    row(page, 2).get_by_role("button", name="Delete").click()
    confirm = page.get_by_role("dialog").filter(has_text='Delete model "gamma-1"?')
    with page.expect_response("**/api/config/models/gamma"):
        confirm.get_by_role("button", name="OK").click()
    expect(pane(page).locator(".lv-model-row-name")).to_have_text(
        names("Alpha", "Beta")
    )
    assert [m["id"] for m in saved(page, url)["models"]] == ["alpha", "beta"]
    close_settings(page)
    expect(chip_menu(page)).to_have_text(["Alpha", "Beta"])


def test_the_role_pickers_save_as_picked(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    aux = pane(page).get_by_role("combobox", name=re.compile("^Aux tasks"))
    vision = pane(page).get_by_role("combobox", name=re.compile("^Vision"))
    with page.expect_response("**/api/config/roles") as answer:
        aux.select_option(label="Beta")
    assert answer.value.request.post_data_json == {"aux": "beta"}
    with page.expect_response("**/api/config/roles"):
        vision.select_option(label="gamma-1")
    roles = saved(page, url)["roles"]
    assert (
        roles["aux"] == "beta"
        and roles["vision"] == "gamma"
        and roles["chat"] == "alpha"
    )
    load(page, url)
    open_models(page)
    expect(aux).to_have_value("beta")
    expect(vision).to_have_value("gamma")
    # Titles off: no model makes them.
    with page.expect_response("**/api/config/roles") as answer:
        aux.select_option(label="Off")
    assert answer.value.request.post_data_json == {"aux": False}
    assert saved(page, url)["roles"]["aux"] is False
    load(page, url)
    open_models(page)
    expect(aux.locator("option:checked")).to_have_text("Off")
    with page.expect_response("**/api/config/roles") as answer:
        aux.select_option(label="Follow the chat model")
    assert answer.value.request.post_data_json == {"aux": None}
    assert saved(page, url)["roles"]["aux"] is None


# ---- leaving and coming back ----------------------------------------------------


def test_another_tab_or_reopening_settings_starts_on_the_list(
    page: Any, url: str
) -> None:
    load(page, url)
    open_models(page)
    add_model(page)
    labelled(page, "Model ID").fill("typed")
    page.get_by_role("tab", name="Assistant").click()
    expect(page.get_by_role("tab", name="Assistant")).to_have_attribute(
        "aria-selected", "true"
    )
    page.get_by_role("tab", name="Models").click()
    expect(page.locator(ROW)).to_have_count(3)
    expect(form_title(page)).to_have_count(0)
    add_model(page)
    expect(labelled(page, "Model ID")).to_have_value("")
    button(page, "Back").click()
    open_form(page, 0)
    labelled(page, "Display name").fill("Typed")
    close_settings(page)
    open_models(page)
    expect(form_title(page)).to_have_count(0)
    open_form(page, 0)
    expect(labelled(page, "Display name")).to_have_value("Alpha")
    # Escape in the form goes back to the list, discarding it as Back does;
    # the next Escape closes Settings.
    labelled(page, "Display name").fill("Typed again")
    page.keyboard.press("Escape")
    expect(form_title(page)).to_have_count(0)
    page.keyboard.press("Escape")
    expect(page.locator("dialog.lv-dialog-xl")).to_have_count(0)
    assert saved_model(page, url, "alpha")["name"] == "Alpha"


def test_a_change_made_elsewhere_keeps_the_open_form_and_shows_on_the_list(
    page: Any, url: str
) -> None:
    # The change is heard on the event stream: open before the change is made.
    with page.expect_response(lambda r: "/api/events" in r.url):
        load(page, url)
    expect(page.locator(CHIP)).to_have_text("Alpha")
    open_models(page)
    open_form(page, 1)
    labelled(page, "Display name").fill("Typed here")
    # The default renamed from another tab: the chip shows the page took it in.
    alpha = {k: v for k, v in MODELS[0].items() if k != "id"}
    answer = page.request.put(
        f"{url}api/config/models/alpha", data={**alpha, "name": "Alpha Renamed"}
    )
    assert answer.ok
    expect(page.locator(CHIP)).to_have_text("Alpha Renamed", timeout=SLOW)
    expect(labelled(page, "Display name")).to_have_value("Typed here")
    expect(form_title(page)).to_have_text("Edit model")
    button(page, "Back").click()
    expect(pane(page).locator(".lv-model-row-name")).to_have_text(
        names("Alpha Renamed", "Beta", "gamma-1")
    )


# ---- answers that arrive late ------------------------------------------------------


def test_a_save_answered_after_going_back_lands_on_the_list(
    page: Any, url: str
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    labelled(page, "Display name").fill("Alpha Late")
    release = held(page, "**/api/config/models/alpha")
    with page.expect_request("**/api/config/models/alpha"):
        button(page, "Save").click()
    expect(button(page, "Save")).to_be_disabled()  # one save at a time
    button(page, "Back").click()
    expect(row(page, 0).locator(".lv-model-row-name")).to_have_text(names("Alpha"))
    release()
    toasted(page, "Saved")
    expect(row(page, 0).locator(".lv-model-row-name")).to_have_text(names("Alpha Late"))
    assert error_toasts(page) == []


def test_a_save_answered_after_a_tab_switch_draws_nothing_there(
    page: Any, url: str
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    labelled(page, "Display name").fill("Alpha Late")
    release = held(page, "**/api/config/models/alpha")
    with page.expect_request("**/api/config/models/alpha"):
        button(page, "Save").click()
    assistant = page.get_by_role("tab", name="Assistant")
    assistant.click()
    instructions = pane(page).get_by_label("Custom instructions", exact=True)
    instructions.fill("A draft not saved yet")  # what a redraw would lose
    release()
    toasted(page, "Saved")
    expect(assistant).to_have_attribute("aria-selected", "true")
    expect(instructions).to_have_value("A draft not saved yet")
    expect(page.locator(".lv-model-list")).to_have_count(0)  # nor anywhere else
    assert error_toasts(page) == []
    page.get_by_role("tab", name="Models").click()
    expect(row(page, 0).locator(".lv-model-row-name")).to_have_text(names("Alpha Late"))


def test_a_save_answered_after_settings_closed_opens_nothing(
    page: Any, url: str
) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    labelled(page, "Display name").fill("Alpha Late")
    release = held(page, "**/api/config/models/alpha")
    with page.expect_request("**/api/config/models/alpha"):
        button(page, "Save").click()
    close_settings(page)
    release()
    toasted(page, "Saved")
    expect(page.locator(CHIP)).to_have_text("Alpha Late")
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(page.locator(".lv-model-list, .lv-cfg-form")).to_have_count(0)
    assert error_toasts(page) == []
    open_models(page)
    expect(row(page, 0).locator(".lv-model-row-name")).to_have_text(names("Alpha Late"))


def test_a_second_save_waits_for_the_first(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 1)
    puts = sent(page, "PUT")
    release = held(page, "**/api/config/models/beta")
    with page.expect_request("**/api/config/models/beta"):
        button(page, "Save").click()
    expect(button(page, "Save")).to_be_disabled()
    button(page, "Save").click(force=True)  # what a quick second click does
    release()
    expect(page.locator(ROW)).to_have_count(3)
    assert len(puts) == 1


def test_a_slow_config_shows_a_placeholder_then_the_list(page: Any, url: str) -> None:
    release = held(page, "**/api/config")
    load(page, url)
    open_settings(page)
    expect(pane(page).locator(".lv-cfg-hint")).to_have_text("…")
    expect(page.locator(ROW)).to_have_count(0)
    release()
    expect(page.locator(ROW)).to_have_count(3)
    expect(pane(page).locator(".lv-model-row-name")).to_have_text(
        names("Alpha", "Beta", "gamma-1")
    )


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


# ---- keyboard and names ------------------------------------------------------------


def test_the_form_names_every_field_and_button(page: Any, url: str) -> None:
    load(page, url)
    open_models(page)
    open_form(page, 0)
    open_advanced(page)
    for name in (
        "Base URL",
        "Model ID",
        "Display name",
        "Note for the assistant",
        "Context window",
        "Max output tokens",
    ):
        field = labelled(page, name)
        expect(field).to_have_count(1)
        pane(page).locator(
            "label.lv-cfg-label", has_text=re.compile(f"^{name}$")
        ).click()
        expect(field).to_be_focused()  # a click on the label goes to its field
    for group in ("API format", "Vision capability", "System proxy"):
        expect(radios(page, group)).to_have_count(1)
    for name in ("Back", "Replace", "Clear", "Test connection", "Cancel", "Save"):
        expect(button(page, name)).to_have_count(1)
    expect(pane(page).locator(".lv-cfg-advanced summary")).to_contain_text("Advanced")
