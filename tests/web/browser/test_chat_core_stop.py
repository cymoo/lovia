"""Stopping a run (``chat/chat.js``): Stop while the server is still
admitting the run, and Stop mid-reply — the run ends, nothing is left
spinning, and the next message carries the chat on with no Retry.

The model is a stub in this process (``_chat_core_site.py``) that holds
its reply while a test stops it. Skipped without ``playwright``.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator

import pytest

from ._chat_core_site import (
    Model,
    Step,
    busy,
    fresh_model,  # noqa: F401  (a fixture)
    HeldStream,
    hold,
    model,  # noqa: F401  (a fixture)
    nothing_spins,
    replies,
    run_status,
    stop_button,
    users,
)
from ._chat_widgets_site import (
    Site,
    config,
    open_app,
    send,
    serving_site,
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
STREAMING = re.compile(r"\blv-streaming\b")


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    with serving_site(tmp_path_factory.mktemp("stop"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def test_a_stop_while_the_run_is_admitted_stops_it_once_admitted(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    answer = hold()
    model.script("stop-1", Step(gate=answer))
    open_app(page, site.url)
    held = HeldStream(page)
    send(page, "stop-1: begin")
    held.caught()
    busy(page)
    expect(stop_button(page)).to_be_visible()
    stop_button(page).click()
    # Nothing to stop yet: the run is not named. The stop waits for it.
    busy(page)
    with page.expect_response("**/api/chat/cancel*", timeout=15_000) as cancelled:
        held.release()
    assert cancelled.value.ok
    nothing_spins(page)
    chat_id = wait_for_session(page)
    # Stopped on the server, not only left: a reload finds no run to follow.
    # What the chat shows is not pinned: a stop that beats the input's
    # admission saves no turn (unadmitted input is never saved), and the
    # page may redraw from that.
    with page.expect_response(f"**/api/sessions/{chat_id}") as loaded:
        open_app(page, site.url, chat_id)
    assert loaded.value.json()["active_run_id"] is None
    nothing_spins(page)
    answer.set()
    assert run_status(page, chat_id) == "cancelled"


def test_a_stop_mid_reply_keeps_what_was_said(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = hold()
    model.script("stop-2", Step(parts=["Partial ", more, "rest."]))
    open_app(page, site.url)
    send(page, "stop-2: begin")
    reply = replies(page).first
    expect(reply.locator(".lv-body")).to_have_text("Partial")
    # Stopped on the server while the rest of the reply is still held.
    with page.expect_response("**/api/chat/cancel*") as cancelled:
        stop_button(page).click()
    assert cancelled.value.ok
    nothing_spins(page)
    expect(reply.locator(".lv-body")).to_have_text("Partial")
    expect(reply).not_to_have_class(STREAMING)
    # A stop is no failure: no notice, nothing to retry.
    expect(page.locator("#transcript .lv-error-notice")).to_have_count(0)
    expect(page.locator("#transcript .lv-retry-row")).to_have_count(0)
    expect(page.get_by_role("button", name=re.compile("retry", re.I))).to_have_count(0)
    expect(page.locator("#prompt")).to_have_value("")
    # The rest of the reply, should it still come, is not drawn.
    more.set()
    assert run_status(page, wait_for_session(page)) == "cancelled"
    expect(reply.locator(".lv-body")).to_have_text("Partial")
    nothing_spins(page)


def test_the_next_message_after_a_stop_carries_the_chat_on(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = hold()
    model.script(
        "stop-3",
        Step(parts=["Partial ", more, "rest."]),
        Step(text="Carried on."),
    )
    open_app(page, site.url)
    send(page, "stop-3: begin")
    expect(replies(page).first.locator(".lv-body")).to_have_text("Partial")
    stop_button(page).click()
    nothing_spins(page)

    send(page, "go on")
    expect(users(page)).to_have_count(2)
    expect(users(page).nth(1).locator(".lv-body")).to_have_text("go on")
    expect(replies(page)).to_have_count(2)
    expect(replies(page).nth(0).locator(".lv-body")).to_have_text("Partial")
    expect(replies(page).nth(1).locator(".lv-body")).to_have_text("Carried on.")
    nothing_spins(page)
    expect(page.locator("#transcript .lv-retry-row")).to_have_count(0)
    # The model was asked with what the stopped reply had said.
    last = model.calls("stop-3")[-1]["messages"]
    said = [json.dumps(m.get("content")) for m in last]
    assert any("Partial" in s for s in said), said
    assert "go on" in said[-1]
