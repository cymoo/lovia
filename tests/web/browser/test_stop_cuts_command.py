"""Stop ends a tool call that is still running (design:
docs/design/stop-cuts-running-tools.md): the run does not wait for the
command, its record says cancelled, and the call's card says Stopped.

The assistant (a stub model) starts a command that waits for the test
(``_background_site.py``); the page reconnects to the run while it waits.
Skipped without ``playwright``.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Iterator

import pytest

from ._background_site import (
    Site,
    Step,
    new_chat,
    open_chat,
    serving_site,
    token,
    wait_for,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
CARD = "#transcript .lv-tool[data-tool='shell']"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def _running(site: Site, chat: str) -> None:
    """Wait until ``chat``'s run is listed (setup, not a check)."""
    deadline = time.monotonic() + 10
    while not any(r.get("session_id") == chat for r in site.get("api/runs")):
        assert time.monotonic() < deadline, "the run never started"
        time.sleep(0.05)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_stop_cuts_the_running_command_and_settles_its_card(
    page: Any, site: Site
) -> None:
    chat, gate, word = new_chat(), token(), f"cut-{token()}"
    pid_file = site.ws / f".pid-{gate}"
    command = f"echo $$ > .pid-{gate}; {wait_for(gate)}; touch .ran-{gate}"
    site.model.scripts[word] = [
        Step(call=("shell", {"command": command, "timeout": 120})),
        Step(text="Never asked."),
    ]
    # site.send waits for the run's end: in a thread, ended once the stop
    # lets it go — never by the command, which nothing releases.
    sent: list[Any] = []
    thread = threading.Thread(
        target=lambda: sent.append(site.send(chat, f"Run it ({word})")), daemon=True
    )
    thread.start()
    _running(site, chat)
    deadline = time.monotonic() + 10
    while not pid_file.exists() or not pid_file.read_text().strip():
        assert time.monotonic() < deadline, "the command never started"
        time.sleep(0.05)  # setup: the command is up before the stop
    pid = int(pid_file.read_text())
    open_chat(page, site, chat)
    card = page.locator(CARD)
    expect(card).to_have_attribute("data-status", "running")
    with page.expect_response("**/api/chat/cancel*") as cancelled:
        page.locator("#stop").click()
    assert cancelled.value.ok
    expect(card).to_have_attribute("data-status", "error")
    expect(card).to_contain_text("Stopped")
    thread.join(10)
    assert not thread.is_alive(), "the run waited for the command"
    (last, *_) = site.get(f"api/runs/history?session_id={chat}")
    assert last["status"] == "cancelled"
    # The command itself is gone, not only the run's wait for it.
    deadline = time.monotonic() + 5
    while _alive(pid):
        assert time.monotonic() < deadline, "the command outlived the stop"
        time.sleep(0.05)
    assert not (site.ws / f".ran-{gate}").exists()
