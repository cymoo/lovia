"""Fixes to the compaction card and the project MCP note (#638), each with
a test that failed before it:

* a reloaded chat draws each of a run's compaction cards where the live run
  drew it: above what the model call that followed the compaction said;
* the MCP note is asked again when another chat of the same project opens;
* the note says "1 MCP server" and "2 MCP servers".

``lovia web`` on the model stub of ``_toast_pmcp_site.py``. Skipped without
``playwright``.
"""

from __future__ import annotations

import threading
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import (
    Site,
    chat,
    config,
    idle,
    open_app,
    send,
    serving_site,
    settle,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)
from ._toast_pmcp_site import (
    OVERFLOW,
    Model,
    Step,
    fresh_model,  # noqa: F401  (a fixture)
    mcp_file,
    model,  # noqa: F401  (a fixture)
)

pytestmark = pytest.mark.browser
CARD = "#transcript .lv-context-notice"
REPLIES = "#transcript .lv-turn.lv-assistant"
NOTE = "#mcp-pending"
NOTE_TEXT = "#mcp-pending .lv-composer-note-text"
LISTING = "**/api/config/project/mcp?*"
PENDING = {"alpha": {"command": "nope-alpha"}, "beta": {"command": "nope-beta"}}


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("fixes"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    for d in (site.ws, site.other):
        mcp_file(d, None)
    (site.home / "mcp-projects.json").unlink(missing_ok=True)
    with new_page(browser) as fresh:
        errors: list = []
        fresh.on("pageerror", lambda e: errors.append(str(e)))
        yield fresh
        assert errors == []


# ---- the compaction card keeps its place on reload ---------------------------


def long_chat(site: Site, runs: int) -> str:
    """The only chat: ``runs`` long exchanges, over the compaction mark; its id."""
    words = " ".join(f"word{i}" for i in range(300))
    history = [
        [{"user": f"Question {n}: {words}"}, {"assistant": f"Answer {n}: {words}"}]
        for n in range(runs)
    ]
    ids = site.chats({"title": "Long", "runs": [{"entries": r} for r in history]})
    return ids["Long"]


def layout(page: Any, reply: int = -1) -> list:
    """A reply (the last), top to bottom: its compaction cards, its steps
    (tool calls, plan updates) and its text."""
    bubble = page.locator(REPLIES).nth(reply).locator(".lv-bubble")
    return bubble.evaluate(
        """b => [...b.children].map(c =>
            c.matches('.lv-context-notice') ? 'card'
            : c.matches('.lv-body') ? 'text'
            : c.matches('.lv-activity, .lv-tool') ? 'steps'
            : null).filter(Boolean)"""
    )


def box(locator: Any) -> tuple:
    """Where ``locator`` sits across the page: its left edge and width."""
    b = locator.bounding_box()
    return (round(b["x"]), round(b["width"]))


def test_a_reloaded_card_sits_above_the_reply_as_it_did_live(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    chat_id = long_chat(site, runs=4)
    model.steps = [Step(text="The reply.")]
    open_app(page, site.url, chat_id)
    send(page, "One more")
    idle(page)
    assert model.summaries >= 1
    assert layout(page) == ["card", "text"]

    open_app(page, site.url, chat_id)
    expect(page.locator(CARD)).to_have_count(1)
    assert layout(page) == ["card", "text"]
    # The card opens the run's reply: no turn of its own, none in between.
    expect(page.locator(REPLIES)).to_have_count(5)
    expect(page.locator(REPLIES).last.locator(".lv-body")).to_have_text("The reply.")


def test_after_several_compactions_each_card_sits_where_it_did_live(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    # Over the mark from the start (a summary), a plan update, then a call
    # refused as over the window (a second compaction) and its retry.
    chat_id = long_chat(site, runs=4)
    model.steps = [
        Step(todos=[{"content": "Answer", "status": "in_progress"}]),
        Step(status=400, error=OVERFLOW, code="context_length_exceeded"),
        Step(text="Recovered."),
    ]
    open_app(page, site.url, chat_id)
    send(page, "One more")
    idle(page)
    assert len(model.calls) == 3
    live = layout(page)
    assert live == ["card", "steps", "card", "text"]
    titles = page.locator(CARD).evaluate_all("cs => cs.map(c => c.title)")

    open_app(page, site.url, chat_id)
    expect(page.locator(CARD)).to_have_count(2)
    assert layout(page) == live
    assert page.locator(CARD).evaluate_all("cs => cs.map(c => c.title)") == titles


def test_two_cards_before_the_first_answer_both_sit_in_the_reply(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    # Over the mark from the start (a summary), then the call refused as over
    # the window (a second compaction, at the same place) and its retry.
    chat_id = long_chat(site, runs=4)
    model.steps = [
        Step(status=400, error=OVERFLOW, code="context_length_exceeded"),
        Step(text="Recovered."),
    ]
    open_app(page, site.url, chat_id)
    send(page, "One more")
    idle(page)
    assert layout(page) == ["card", "card", "text"]

    open_app(page, site.url, chat_id)
    expect(page.locator(CARD)).to_have_count(2)
    assert layout(page) == ["card", "card", "text"]
    expect(page.locator(REPLIES)).to_have_count(5)


def test_a_stopped_run_keeps_its_card(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    chat_id = long_chat(site, runs=4)
    gate = threading.Event()
    model.steps = [Step(text="Never seen.", gate=gate)]
    open_app(page, site.url, chat_id)
    send(page, "One more")
    expect(page.locator(CARD)).to_have_count(1)  # compacted; the call is held
    page.locator("#stop").click()
    idle(page)
    gate.set()

    live = box(page.locator(CARD))

    open_app(page, site.url, chat_id)
    expect(page.locator(CARD)).to_have_count(1)
    # In a reply under the question it was for, as live, though no answer came.
    replies = page.locator(REPLIES)
    expect(replies).to_have_count(5)
    expect(page.locator("#transcript .lv-turn.lv-user").last).to_contain_text(
        "One more"
    )
    assert layout(page) == ["card"]
    # In the chat's column, as wide as it was live, like every other reply.
    assert box(replies.last) == box(replies.first)
    assert box(page.locator(CARD)) == live
    card, reply = box(page.locator(CARD)), box(replies.last)
    assert reply[0] <= card[0] and card[0] + card[1] <= reply[0] + reply[1]


def test_a_saved_run_s_card_sits_above_the_call_it_shaped(
    page: Any, site: Site
) -> None:
    notice = {
        "reason": "summary",
        "reactive": False,
        "summary": None,
        "tokens_before": 9000,
        "tokens_after": 3000,
        "detail": [],
        "position": 1,  # after the run's input
    }
    ids = site.chats(
        {
            "title": "Saved",
            "runs": [
                {"entries": [{"user": "First"}, {"assistant": "One."}]},
                {
                    "entries": [{"user": "Second"}, {"assistant": "Two."}],
                    "meta": {"context_notice": [notice]},
                },
                {"entries": [{"user": "Third"}, {"assistant": "Three."}]},
            ],
        }
    )
    open_app(page, site.url, ids["Saved"])
    replies = page.locator(REPLIES)
    expect(replies).to_have_count(3)
    expect(page.locator(CARD)).to_have_count(1)
    assert layout(page, 1) == ["card", "text"]
    expect(replies.nth(1).locator(".lv-body")).to_have_text("Two.")


# ---- the MCP note follows the chat -------------------------------------------


def two_chats_in_ws(site: Site) -> dict:
    return site.chats(chat("First", root=site.ws), chat("Second", root=site.ws))


def opened(page: Any, site: Site, chat_id: str) -> None:
    with page.expect_response(LISTING):
        open_app(page, site.url, chat_id)
    settle(page)


def says(n: int) -> str:
    servers = "1 MCP server" if n == 1 else f"{n} MCP servers"
    return f"This project’s .mcp.json names {servers} you haven’t turned on or off"


def test_the_note_is_asked_again_when_another_chat_of_the_project_opens(
    page: Any, site: Site
) -> None:
    ids = two_chats_in_ws(site)
    opened(page, site, ids["First"])
    expect(page.locator(NOTE)).to_be_hidden()
    mcp_file(site.ws, PENDING)
    with page.expect_response(LISTING):
        page.evaluate("id => window.lovia.openSession(id)", ids["Second"])
    expect(page.locator(NOTE_TEXT)).to_have_text(says(2))
    # And the other way: the file gone, the note goes on the next switch.
    mcp_file(site.ws, None)
    with page.expect_response(LISTING):
        page.evaluate("id => window.lovia.openSession(id)", ids["First"])
    expect(page.locator(NOTE)).to_be_hidden()


def test_a_switch_to_another_folder_asks_once(page: Any, site: Site) -> None:
    ids = site.chats(chat("In ws", root=site.ws), chat("In other", root=site.other))
    mcp_file(site.other, PENDING)
    opened(page, site, ids["In ws"])
    asked: list = []
    page.on(
        "request",
        lambda r: (
            asked.append(r.url.split("?")[1]) if "/project/mcp?" in r.url else None
        ),
    )
    with page.expect_response(LISTING):
        page.evaluate("id => window.lovia.openSession(id)", ids["In other"])
    expect(page.locator(NOTE_TEXT)).to_have_text(says(2))
    settle(page)
    assert asked == [f"session_id={ids['In other']}"]


def test_a_new_chat_in_the_project_is_asked_again(page: Any, site: Site) -> None:
    ids = two_chats_in_ws(site)
    opened(page, site, ids["First"])
    expect(page.locator(NOTE)).to_be_hidden()
    mcp_file(site.ws, PENDING)
    with page.expect_response(LISTING):
        page.evaluate("() => window.lovia.newChat()")
    expect(page.locator(NOTE_TEXT)).to_have_text(says(2))


# ---- "1 MCP server", "2 MCP servers" -----------------------------------------


@pytest.mark.parametrize("n", [1, 2])
def test_the_note_counts_in_proper_plurals(page: Any, site: Site, n: int) -> None:
    ids = two_chats_in_ws(site)
    mcp_file(site.ws, dict(list(PENDING.items())[:n]))
    opened(page, site, ids["First"])
    expect(page.locator(NOTE_TEXT)).to_have_text(says(n))
