"""The composer's model picker in a real browser: which model the chip names
for the chat on screen, what a pick changes and for which chat, and that a
pick answered late is not taken for the chat opened meanwhile.

No message is ever sent, so no model is called. Skipped without
``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator

# 32 hex, as the page mints them.
CHAT, OTHER = "e" * 32, "f" * 32


def seed(home: str) -> None:
    """Two answered chats, neither with a model of its own. Runs under the
    server's interpreter."""
    import asyncio

    from lovia.transcript import AssistantTextEntry, InputEntry
    from lovia.web.store import ChatStore

    async def write() -> None:
        store = ChatStore.sqlite(str(Path(home) / "lovia.db"))
        for sid in (CHAT, OTHER):
            entries = [
                InputEntry(role="user", content=f"Hello ({sid[0]})"),
                AssistantTextEntry(content="Hi."),
            ]
            await store.session.append(sid, entries, run_id=f"run-{sid}")
            await store.upsert(sid, agent="lovia", title=f"chat {sid[0]}")

    asyncio.run(write())


if __name__ == "__main__":  # the seeding half, under the server's interpreter
    seed(sys.argv[2])
    sys.exit(0)


import pytest  # noqa: E402  (not needed by the seeding half)

from ._harness import (  # noqa: E402
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
    new_page,
    server_python,
    serving,
)

pytestmark = pytest.mark.browser
CHIP = "#model-chip .lv-model-chip-label"
MENU = ".lv-model-chip-menu"


def _model(name: str) -> dict[str, Any]:
    return {
        "id": name,
        "name": name.title(),
        "model": f"{name}-1",
        "flavor": "openai",
        "base_url": "http://127.0.0.1:9/v1",
        "api_key": "x",
        "context_window": 128000,
        "vision": "off",
    }


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    root = tmp_path_factory.mktemp("model-picker")
    home, ws = root / "home", root / "ws"
    home.mkdir()
    ws.mkdir()
    config = {
        "version": 3,
        "models": [_model("alpha"), _model("beta")],
        "roles": {"chat": "alpha", "aux": "alpha"},
        "skills": {"dirs": []},
    }
    (home / "config.json").write_text(json.dumps(config))
    subprocess.run([server_python(), __file__, "--seed", str(home)], check=True)

    def command(port: int) -> list[str]:
        return ["-m", "lovia.web", "--port", str(port), "--home", str(home), str(ws)]

    with serving(command, root) as served:
        yield served


@pytest.fixture
def page(browser: Any, url: str) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        # Each test leaves the server as it found it: no chat with a pick.
        yield fresh
        # Not through the page: a route a failed test left held would hold this.
        for chat in (CHAT, OTHER):
            fresh.request.patch(f"{url}api/sessions/{chat}", data={"model": None})


def pick(page: Any, name: str) -> None:
    page.click("#model-chip")
    page.locator(f"{MENU} .lv-model-chip-item-name", has_text=name).click()


def test_a_chat_that_picked_nothing_is_on_the_default(page: Any, url: str) -> None:
    load(page, f"{url}?session={CHAT}")
    expect(page.locator(CHIP)).to_have_text("Alpha")
    page.click("#model-chip")
    rows = page.locator(f"{MENU} [role=menuitemradio]")
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_have_attribute("aria-checked", "true")
    expect(rows.nth(0)).to_contain_text("Default")
    expect(rows.nth(1)).to_have_attribute("aria-checked", "false")
    page.click("#model-chip")  # the chip closes its own menu
    expect(page.locator(MENU)).to_have_count(0)


def test_a_pick_in_a_new_chat_asks_the_server_nothing(page: Any, url: str) -> None:
    load(page, url)
    asked: list[str] = []
    page.on(
        "request",
        lambda r: asked.append(r.url) if r.method == "PATCH" else None,
    )
    pick(page, "Beta")
    expect(page.locator(CHIP)).to_have_text("Beta")
    assert asked == []
    page.evaluate("id => window.lovia.openSession(id)", CHAT)  # a chat of its own
    expect(page.locator(CHIP)).to_have_text("Alpha")


def test_a_pick_in_an_open_chat_is_that_chats_and_is_kept(page: Any, url: str) -> None:
    load(page, f"{url}?session={CHAT}")
    pick(page, "Beta")
    expect(page.locator(".lv-toast")).to_contain_text("Beta")
    expect(page.locator(CHIP)).to_have_text("Beta")
    page.evaluate("id => window.lovia.openSession(id)", OTHER)
    expect(page.locator(CHIP)).to_have_text("Alpha")
    load(page, f"{url}?session={CHAT}")  # from the server, not from the page
    expect(page.locator(CHIP)).to_have_text("Beta")
    pick(page, "Alpha")  # the default's own row: follow the default again
    expect(page.locator(CHIP)).to_have_text("Alpha")


def test_a_pick_answered_late_is_not_taken_for_the_next_chat(
    page: Any, url: str
) -> None:
    load(page, f"{url}?session={CHAT}")
    release = held(page, f"**/api/sessions/{CHAT}")
    with page.expect_request(f"**/api/sessions/{CHAT}"):  # the pick, held
        pick(page, "Beta")
    page.evaluate("id => window.lovia.openSession(id)", OTHER)
    expect(page.locator(CHIP)).to_have_text("Alpha")
    release()
    expect(page.locator(CHIP)).to_have_text("Alpha")  # this chat picked nothing
    page.click("#model-chip")
    expect(page.locator(f"{MENU} [role=menuitemradio]").nth(0)).to_have_attribute(
        "aria-checked", "true"
    )
    page.click("#model-chip")
    page.evaluate("id => window.lovia.openSession(id)", CHAT)
    expect(page.locator(CHIP)).to_have_text("Beta")  # the pick was this chat's


def test_two_picks_in_one_chat_reach_the_server_in_the_order_made(
    page: Any, url: str
) -> None:
    load(page, f"{url}?session={CHAT}")
    sent: list[Any] = []
    page.on(
        "request",
        lambda r: sent.append(r.post_data_json) if r.method == "PATCH" else None,
    )
    release = held(page, f"**/api/sessions/{CHAT}")
    with page.expect_request(f"**/api/sessions/{CHAT}"):
        pick(page, "Beta")
    pick(page, "Alpha")  # back on the default while Beta's answer is still out
    assert len(sent) == 1  # the second waits its turn: the server keeps the last
    # The chip says Alpha all along, so wait for the second pick's own answer.
    with page.expect_response(
        lambda r: (
            r.request.method == "PATCH" and r.request.post_data_json == {"model": None}
        )
    ):
        release()
    expect(page.locator(CHIP)).to_have_text("Alpha")
    assert [body["model"] for body in sent] == ["beta", None]
    load(page, f"{url}?session={CHAT}")
    expect(page.locator(CHIP)).to_have_text("Alpha")


def test_a_chat_on_the_default_follows_a_change_of_default(page: Any, url: str) -> None:
    # The change is heard on the event stream: it must be open before the
    # change is made (the server replays nothing to a late listener).
    with page.expect_response(lambda r: "/api/events" in r.url):
        load(page, f"{url}?session={CHAT}")
    expect(page.locator(CHIP)).to_have_text("Alpha")
    roles = """(chat) => window.lovia.fetch('/api/config/roles', {
        method: 'PUT',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ chat }),
    })"""
    page.evaluate(roles, "beta")  # as Settings does; the page hears of it
    try:
        expect(page.locator(CHIP)).to_have_text("Beta")
    finally:
        page.evaluate(roles, "alpha")
    expect(page.locator(CHIP)).to_have_text("Alpha")
