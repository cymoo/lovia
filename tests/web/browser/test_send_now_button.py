"""Send now (design: docs/design/web-steer-and-send-now.md, tests 21–23):
the button sits under the last steer still waiting, and clicking it has the
run read its steers at once — the command it was waiting on is cut, its card
says so, and the steers become ordinary turns. A queued message is not a
steer: it still waits for the run's end.

The assistant (a stub model) starts a command that waits for the test
(``_background_site.py``); the page reconnects to the run while it waits.
Skipped without ``playwright``.
"""

from __future__ import annotations

import re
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
USERS = "#transcript .lv-turn.lv-user"
REPLIES = "#transcript .lv-turn.lv-assistant"
SEND_NOW = "#transcript .lv-send-now"
QUEUED = re.compile(r"\blv-queued\b")
ITEMS = "#send-queue .lv-send-queue-item .lv-send-queue-text"
WITHDRAW = "Withdraw this steer"
CUT = "a new message arrived before this tool returned"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def _held_run(site: Site, chat: str, gate: str) -> threading.Thread:
    """Start ``chat``'s run on a command that waits for ``gate``; the thread
    ends with the run (setup, not a check)."""
    word = f"run-{token()}"
    command = f"{wait_for(gate)}; touch .ran-{gate}"
    site.model.scripts[word] = [Step(call=("shell", {"command": command}))]
    thread = threading.Thread(
        target=lambda: site.send(chat, f"Run it ({word})"), daemon=True
    )
    thread.start()
    deadline = time.monotonic() + 10
    while not any(r.get("session_id") == chat for r in site.get("api/runs")):
        assert time.monotonic() < deadline, "the run never started"
        time.sleep(0.05)
    return thread


def _steer(page: Any, text: str) -> None:
    """Mid-run the send key steers."""
    page.fill("#prompt", text)
    page.keyboard.press("Enter")


def test_send_now_sits_under_the_last_steer_and_cuts_the_command(
    page: Any, site: Site
) -> None:
    chat, gate, later = new_chat(), token(), f"later-{token()}"
    site.model.scripts[later] = [Step(text="Read it.")]
    thread = _held_run(site, chat, gate)
    open_chat(page, site, chat)
    card = page.locator(CARD)
    expect(card).to_have_attribute("data-status", "running")

    users = page.locator(USERS)
    _steer(page, f"Look here ({later})")
    expect(users.nth(1).get_by_role("button", name=WITHDRAW)).to_have_count(1)
    expect(users.nth(1).locator(".lv-send-now")).to_have_count(1)
    _steer(page, "and this too")
    expect(users.nth(2).get_by_role("button", name=WITHDRAW)).to_have_count(1)
    # One button, under the last steer.
    expect(page.locator(SEND_NOW)).to_have_count(1)
    expect(users.nth(2).locator(".lv-send-now")).to_have_count(1)
    # Withdrawn, the last takes its button with it to the one before.
    users.nth(2).get_by_role("button", name=WITHDRAW).click()
    expect(users).to_have_count(2)
    expect(page.locator(SEND_NOW)).to_have_count(1)
    expect(users.nth(1).locator(".lv-send-now")).to_have_count(1)

    with page.expect_response("**/api/chat/send_now") as sent:
        page.locator(SEND_NOW).click()
    assert sent.value.json() == {"accepted": True}
    # Cut, not waited for: the command's gate is never opened.
    expect(card).to_have_attribute("data-status", "error")
    expect(card).to_contain_text(CUT)
    expect(users.nth(1)).not_to_have_class(QUEUED)
    expect(page.locator(SEND_NOW)).to_have_count(0)
    expect(page.locator(REPLIES).last).to_contain_text("Read it.")
    thread.join(10)
    assert not thread.is_alive(), "the run waited for the command"
    (last, *_) = site.get(f"api/runs/history?session_id={chat}")
    assert last["status"] == "completed"
    assert not (site.ws / f".ran-{gate}").exists()

    # The chat reads the same from the server.
    open_chat(page, site, chat)
    expect(users).to_have_count(2)
    expect(users.nth(1)).to_contain_text("Look here")
    expect(users.nth(1)).not_to_have_class(QUEUED)
    expect(card).to_have_attribute("data-status", "error")
    expect(card).to_contain_text(CUT)
    expect(page.locator(REPLIES).last).to_contain_text("Read it.")


def test_a_queued_message_still_waits_for_the_run_after_send_now(
    page: Any, site: Site
) -> None:
    chat, gate = new_chat(), token()
    later, queued = f"later-{token()}", f"queued-{token()}"
    site.model.scripts[later] = [Step(text="Read it.")]
    site.model.scripts[queued] = [Step(text="Queued answer.")]
    thread = _held_run(site, chat, gate)
    open_chat(page, site, chat)
    card = page.locator(CARD)
    expect(card).to_have_attribute("data-status", "running")

    page.fill("#prompt", f"After it ({queued})")
    page.keyboard.press("Alt+Enter")
    expect(page.locator(ITEMS)).to_have_text([f"After it ({queued})"])
    _steer(page, f"Look here ({later})")
    expect(page.locator(SEND_NOW)).to_have_count(1)
    page.locator(SEND_NOW).click()
    expect(card).to_have_attribute("data-status", "error")
    # The queued message went with neither: it goes once the run is done.
    replies = page.locator(REPLIES)
    expect(replies.nth(1)).to_contain_text("Read it.")
    expect(replies.nth(2)).to_contain_text("Queued answer.")
    expect(page.locator(ITEMS)).to_have_count(0)
    expect(page.locator(USERS).nth(2)).to_contain_text(f"After it ({queued})")
    thread.join(10)
    assert not (site.ws / f".ran-{gate}").exists()
