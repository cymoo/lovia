"""The ``ask_human`` question card (``chat/chat.js``): drawn live when the
agent asks, as a free answer or a pick of its choices; answered over
``POST /api/chat/answer`` with the run going on; found again after a
reload; paused when nobody answers in time, and answering then resumes the
run; kept for a retry when the answer does not get through.

The model is a stub in this process (``_approvals_site.py``) whose turns a
test scripts: an ``ask_human`` call, then a reply held until the test lets
it go. One server waits a minute before it suspends an unanswered
question, the other a second. Skipped without ``playwright``.
"""

from __future__ import annotations

import json
import threading
from typing import Any, Iterator

import pytest

from ._approvals_site import (
    Model,
    Turn,
    fresh_model,  # noqa: F401  (a fixture)
    model,  # noqa: F401  (a fixture)
    serving_site,
)
from ._chat_widgets_site import (
    Site,
    chat,
    config,
    idle,
    open_app,
    send,
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)

pytestmark = pytest.mark.browser
WAITING = "The agent needs your answer"
PAUSED = "Paused · answer to continue"
ANSWERED = "✓ Answered"
EXPIRED = "The question expired — the agent continues without an answer"
SEND_FAILED = "Sending the answer failed — try again"
CARD = "#transcript .lv-question"
COLORS = [
    {"label": "Red", "description": "warm"},
    {"label": "Blue", "description": ""},
    {"label": "Green", "description": "calm"},
]


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    root = tmp_path_factory.mktemp("question")
    with serving_site(root, config(model.url), suspend_after=60) as s:
        yield s


@pytest.fixture(scope="module")
def quick(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    """A server that suspends an unanswered question after a second."""
    root = tmp_path_factory.mktemp("question-quick")
    with serving_site(root, config(model.url), suspend_after=1) as s:
        yield s


@pytest.fixture
def page(browser: Any) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def asks(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
    question: dict,
    *,
    ask_gate: Any = None,
) -> threading.Event:
    """A new chat whose agent asks ``question`` (``ask_human``'s arguments);
    the gate its reply after the answer waits on."""
    gate = threading.Event()
    opener = model.fresh()
    model.script(
        Turn(calls=[("ask_human", question)], gate=ask_gate),
        Turn(text="Made.", gate=gate),
    )
    open_app(page, site.url)
    send(page, opener)
    return gate


def card(page: Any) -> Any:
    return page.locator(CARD)


def answers(page: Any) -> list:
    """The bodies of the answers ``page`` sends from now on."""
    sent: list = []

    def heard(request: Any) -> None:
        if request.url.endswith("/api/chat/answer"):
            sent.append(json.loads(request.post_data))

    page.on("request", heard)
    return sent


def reply(page: Any) -> Any:
    return page.locator("#transcript .lv-turn.lv-assistant .lv-body").last


def focused_in_card(page: Any) -> str:
    """The class of the focused element when it is inside the card, else ''."""
    return str(
        page.evaluate(
            """(sel) => {
                const ae = document.activeElement;
                const card = document.querySelector(sel);
                return card && card.contains(ae) ? ae.className : '';
            }""",
            CARD,
        )
    )


def test_a_plain_question_is_answered_by_typing(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(page, site, model, {"question": "What is your name?"})
    ask = card(page)
    expect(ask).to_have_count(1)
    expect(ask.locator(".lv-question-head")).to_have_text(WAITING)
    expect(ask.locator(".lv-question-text")).to_have_text("What is your name?")
    expect(ask.locator(".lv-question-option")).to_have_count(0)
    box = ask.locator(".lv-question-input")
    expect(box).to_have_attribute("placeholder", "Type your answer…")
    expect(box).to_have_attribute("aria-label", "Your answer")
    expect(ask.locator(".lv-question-send")).to_have_text("Send")
    # In the reply, beside the call's row, which waits on the user.
    row = page.locator('#transcript .lv-tool[data-tool="ask_human"]')
    expect(row).to_have_attribute("data-status", "awaiting")
    expect(row.locator(".lv-tool-summary")).to_have_text("Question for you")
    expect(ask).to_be_in_viewport()
    # The composer was empty: the keyboard lands in the answer box.
    expect(box).to_be_focused()

    sent = answers(page)
    page.keyboard.type("Neo")
    page.keyboard.press("Enter")
    expect(ask).to_have_class("lv-question lv-resolved")
    expect(ask.locator(".lv-question-head")).to_have_text(ANSWERED)
    expect(ask.locator(".lv-question-answer")).to_have_text("Neo")
    expect(ask.locator(".lv-question-free")).to_have_count(0)
    session = wait_for_session(page)
    assert sent == [{"session_id": session, "answer": "Neo"}]
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    idle(page)
    assert model.results() == ["Neo"]
    expect(ask.locator(".lv-question-head")).to_have_text(ANSWERED)


def test_a_question_with_choices_offers_them_as_buttons(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(page, site, model, {"question": "Which color?", "options": COLORS})
    ask = card(page)
    options = ask.locator("button.lv-question-option")
    expect(options.locator(".lv-question-option-label")).to_have_text(
        ["Red", "Blue", "Green"]
    )
    expect(options.locator(".lv-question-option-desc")).to_have_text(["warm", "calm"])
    expect(options.nth(0)).to_have_attribute("aria-label", "Red — warm")
    expect(options.nth(1)).to_have_attribute("aria-label", "Blue")
    # A free answer stays possible beside them.
    expect(ask.locator(".lv-question-input")).to_have_attribute(
        "placeholder", "Or type your own answer…"
    )
    expect(ask.locator(".lv-question-pick")).to_have_count(0)
    # The keyboard lands on the first choice.
    expect(options.nth(0)).to_be_focused()

    sent = answers(page)
    options.nth(1).click()
    expect(ask.locator(".lv-question-head")).to_have_text(ANSWERED)
    expect(ask.locator(".lv-question-answer")).to_have_text("Blue")
    expect(ask.locator(".lv-question-options")).to_have_count(0)
    assert [b["answer"] for b in sent] == ["Blue"]
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    assert model.results() == ["Blue"]


def test_a_multi_select_question_sends_its_picks_on_one_line_each(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(
        page,
        site,
        model,
        {"question": "Which colors?", "options": COLORS, "multi_select": True},
    )
    ask = card(page)
    boxes = ask.locator("label.lv-question-option.lv-multi input[type=checkbox]")
    expect(boxes).to_have_count(3)
    pick = ask.get_by_role("button", name="Send selection")
    expect(pick).to_be_visible()
    # The keyboard lands on the first choice's box (its label passes focus on).
    expect(boxes.nth(0)).to_be_focused()
    sent = answers(page)
    pick.click()  # nothing picked: nothing sent
    expect(ask.locator(".lv-question-head")).to_have_text(WAITING)
    boxes.nth(0).check()
    boxes.nth(2).check()
    pick.click()
    expect(ask.locator(".lv-question-head")).to_have_text(ANSWERED)
    expect(ask.locator(".lv-question-answer")).to_have_text("Red\nGreen")
    assert [b["answer"] for b in sent] == ["Red\nGreen"]
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    assert model.results() == ["Red\nGreen"]


def test_a_draft_in_the_composer_keeps_the_keyboard(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    ask_gate = threading.Event()
    gate = asks(
        page,
        site,
        model,
        {"question": "Which color?", "options": COLORS},
        ask_gate=ask_gate,
    )
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
    page.locator("#prompt").fill("half a thought")
    ask_gate.set()
    expect(card(page)).to_have_count(1)
    expect(page.locator("#prompt")).to_be_focused()
    expect(page.locator("#prompt")).to_have_value("half a thought")
    assert focused_in_card(page) == ""
    gate.set()


def test_the_composer_answers_a_question_asked_live(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(page, site, model, {"question": "Which color?", "options": COLORS})
    ask = card(page)
    expect(ask).to_have_count(1)
    sent = answers(page)
    page.locator("#prompt").fill("Teal")
    page.locator("#prompt").press("Enter")
    # The question's answer, not a message queued behind it.
    expect(ask.locator(".lv-question-head")).to_have_text(ANSWERED)
    expect(ask.locator(".lv-question-answer")).to_have_text("Teal")
    expect(page.locator("#prompt")).to_have_value("")
    expect(page.locator("#send-queue")).to_be_hidden()
    expect(page.locator("#transcript .lv-turn.lv-user")).to_have_count(1)
    assert [b["answer"] for b in sent] == ["Teal"]
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    assert model.results() == ["Teal"]


def test_send_when_done_queues_instead_of_answering(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(page, site, model, {"question": "Which color?", "options": COLORS})
    ask = card(page)
    expect(ask.locator(".lv-question-head")).to_have_text(WAITING)
    sent = answers(page)
    page.locator("#prompt").fill("Then a poem")
    page.locator("#prompt").press("Alt+Enter")
    # Said to wait: behind the run, the question still open.
    expect(page.locator("#send-queue .lv-send-queue-text")).to_have_text(
        ["Then a poem"]
    )
    expect(ask.locator(".lv-question-head")).to_have_text(WAITING)
    assert sent == []

    page.locator("#send-queue").get_by_role("button", name="Withdraw").click()
    page.locator("#prompt").fill("Teal")
    page.locator("#prompt").press("Enter")
    expect(ask.locator(".lv-question-head")).to_have_text(ANSWERED)
    gate.set()
    expect(reply(page)).to_have_text("Made.")


def test_the_composer_answers_a_paused_question_and_resumes_the_run(
    page: Any,
    quick: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(page, quick, model, {"question": "What is your name?"})
    expect(card(page).locator(".lv-question-head")).to_have_text(PAUSED)
    idle(page)
    sent = answers(page)
    page.locator("#prompt").fill("Neo")
    page.locator("#prompt").press("Enter")
    resumes_with(page, model, gate, "Neo")
    assert [b["answer"] for b in sent] == ["Neo"]
    expect(page.locator("#transcript .lv-turn.lv-user")).to_have_count(1)


def test_a_reload_finds_the_question_once_and_it_still_answers(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(page, site, model, {"question": "Which color?", "options": COLORS})
    expect(card(page)).to_have_count(1)
    open_app(page, site.url, wait_for_session(page))
    ask = card(page)
    expect(ask).to_have_count(1)
    expect(ask.locator(".lv-question-head")).to_have_text(WAITING)
    expect(ask.locator(".lv-question-text")).to_have_text("Which color?")
    expect(ask.locator("button.lv-question-option")).to_have_count(3)
    row = page.locator('#transcript .lv-tool[data-tool="ask_human"]')
    expect(row).to_have_count(1)
    expect(row).to_have_attribute("data-status", "awaiting")
    # The run still waits live, and the page re-attached to it is asked
    # again: the keyboard lands on the first choice, as when it was asked
    # (unlike a paused question's card, drawn with the history: below).
    expect(ask.locator("button.lv-question-option").first).to_be_focused()

    sent = answers(page)
    ask.locator("button.lv-question-option").nth(2).click()
    expect(ask.locator(".lv-question-head")).to_have_text(ANSWERED)
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    idle(page)
    assert [b["answer"] for b in sent] == ["Green"]
    assert model.results() == ["Green"]
    expect(card(page)).to_have_count(1)


def test_a_failed_answer_keeps_the_card_for_a_retry(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(page, site, model, {"question": "Which color?", "options": COLORS})
    ask = card(page)
    expect(ask).to_have_count(1)
    page.route(
        "**/api/chat/answer",
        lambda route: route.fulfill(status=500, body='{"detail": "boom"}'),
    )
    ask.locator("button.lv-question-option").first.click()
    expect(page.locator(".lv-toast", has_text=SEND_FAILED)).to_be_visible()
    # Still asking: every choice and the free answer are there to try again.
    expect(ask).to_have_class("lv-question")
    expect(ask.locator(".lv-question-head")).to_have_text(WAITING)
    expect(ask.locator("button.lv-question-option")).to_have_count(3)
    expect(ask.locator(".lv-question-input")).to_be_visible()
    expect(ask.locator(".lv-question-answer")).to_have_count(0)

    page.unroute("**/api/chat/answer")
    ask.locator("button.lv-question-option").first.click()
    expect(ask.locator(".lv-question-head")).to_have_text(ANSWERED)
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    assert model.results() == ["Red"]


def test_an_answer_nobody_waits_for_any_more_expires_the_card(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(page, site, model, {"question": "Which color?", "options": COLORS})
    ask = card(page)
    expect(ask).to_have_count(1)
    # As the server answers when the question was answered elsewhere.
    page.route(
        "**/api/chat/answer",
        lambda route: route.fulfill(
            status=404,
            content_type="application/json",
            body='{"detail": "no pending question matches"}',
        ),
    )
    ask.locator("button.lv-question-option").first.click()
    expect(ask.locator(".lv-question-head")).to_have_text(EXPIRED)
    expect(ask).to_have_class("lv-question lv-resolved")
    expect(ask.locator(".lv-question-options")).to_have_count(0)
    expect(ask.locator(".lv-question-free")).to_have_count(0)
    expect(ask.locator(".lv-question-answer")).to_have_count(0)
    expect(page.locator(".lv-toast", has_text=SEND_FAILED)).to_have_count(0)
    gate.set()


def test_an_answer_held_in_flight_leaves_the_card_open_to_a_second_click(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(page, site, model, {"question": "Which color?", "options": COLORS})
    ask = card(page)
    expect(ask).to_have_count(1)
    sent = answers(page)
    release = held(page, "**/api/chat/answer")
    options = ask.locator("button.lv-question-option")
    options.nth(0).click()
    # While the answer is out the card still asks, and takes another click:
    # nothing marks it as sending. (Looks wrong: a second answer is sent.)
    expect(ask.locator(".lv-question-head")).to_have_text(WAITING)
    expect(options.nth(1)).to_be_enabled()
    with page.expect_request("**/api/chat/answer"):
        options.nth(1).click()
    release()
    # The first answer won; the second found nothing waiting (a 404) and,
    # the card already settled, changed nothing.
    expect(ask.locator(".lv-question-head")).to_have_text(ANSWERED)
    expect(ask.locator(".lv-question-answer")).to_have_text("Red")
    expect(page.locator(".lv-toast", has_text=SEND_FAILED)).to_have_count(0)
    assert [b["answer"] for b in sent] == ["Red", "Blue"]
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    assert model.results() == ["Red"]


def test_an_answer_landing_after_the_chat_was_left_still_counts(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    site.chats(chat("Elsewhere"))
    gate = asks(page, site, model, {"question": "Which color?", "options": COLORS})
    ask = card(page)
    expect(ask).to_have_count(1)
    mine = wait_for_session(page)
    release = held(page, "**/api/chat/answer")
    ask.locator("button.lv-question-option").nth(1).click()
    other = page.locator("#sessions-list .lv-session-item", has_text="Elsewhere")
    other.click()
    expect(page.locator("#chat-title")).to_have_text("Elsewhere")
    release()  # waits for the answer to land
    # The other chat shows nothing of it.
    expect(card(page)).to_have_count(0)
    expect(page.locator("#transcript")).not_to_have_attribute("aria-busy", "true")
    gate.set()
    # Back in the chat, the run took the answer and went on.
    page.locator(f'#sessions-list .lv-session-item[data-id="{mine}"]').click()
    expect(reply(page)).to_have_text("Made.")
    idle(page)
    assert model.results() == ["Blue"]
    # Its call has its result now: the history draws no card for it.
    expect(card(page)).to_have_count(0)


def test_an_unanswered_question_pauses_and_answering_resumes_the_run(
    page: Any,
    quick: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(page, quick, model, {"question": "Which color?", "options": COLORS})
    ask = card(page)
    expect(ask.locator(".lv-question-head")).to_have_text(PAUSED)
    idle(page)  # the run is no longer going
    expect(ask.locator("button.lv-question-option")).to_have_count(3)

    sent = answers(page)
    ask.locator("button.lv-question-option").nth(2).click()
    resumes_with(page, model, gate, "Green")
    assert [b["answer"] for b in sent] == ["Green"]


def resumes_with(
    page: Any,
    model: Model,  # noqa: F811  (shadows the imported fixture)
    gate: threading.Event,
    answer: str,
) -> None:
    """Expect the paused run to go on with ``answer`` once it is given.

    The resumed run is followed by a re-attach, whose snapshot redraws the
    reply: the card the answer settled goes with it, and what replaces it
    depends on whether the snapshot was taken before the call's result (a
    card asking again, settled at once by the result that follows) or after
    (no card). Either way no card is left asking."""
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    expect(page.locator("#transcript")).not_to_have_attribute("aria-busy", "true")
    expect(page.locator(f"{CARD}:not(.lv-resolved)")).to_have_count(0)
    row = page.locator('#transcript .lv-tool[data-tool="ask_human"]')
    expect(row.locator(".lv-tool-result")).to_have_text(answer)
    assert model.results() == [answer]


def test_a_reload_finds_the_paused_question_and_answering_resumes(
    page: Any,
    quick: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    gate = asks(page, quick, model, {"question": "What is your name?"})
    expect(card(page).locator(".lv-question-head")).to_have_text(PAUSED)
    open_app(page, quick.url, wait_for_session(page))
    ask = card(page)
    expect(ask).to_have_count(1)
    expect(ask.locator(".lv-question-head")).to_have_text(PAUSED)
    expect(ask.locator(".lv-question-input")).to_be_editable()
    expect(page.locator("#transcript")).not_to_have_attribute("aria-busy", "true")
    # Drawn with the history, not asked live: the keyboard is not moved.
    assert focused_in_card(page) == ""

    sent = answers(page)
    ask.locator(".lv-question-input").fill("Neo")
    ask.get_by_role("button", name="Send").click()
    resumes_with(page, model, gate, "Neo")
    assert [b["answer"] for b in sent] == ["Neo"]
