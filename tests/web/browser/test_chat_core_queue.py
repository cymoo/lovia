"""Messages sent while a run goes on (``chat/chat.js``): a steer (Enter, or
Send) joins the run, a queued message (⌥/Alt+Enter) runs after it in order,
a run the user stopped holds the queue, a steer whose answer was lost is
never sent again on its own, a message steered just as the run ended
still runs, even when the refusal comes after the page saw the run end,
and a steer a stopped or failed run never read goes back to the queue.

The model is a stub in this process (``_chat_core_site.py``) that holds its
replies while a test sends. Skipped without ``playwright``.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator

import pytest

from ._chat_core_site import (
    HeldStream,
    Model,
    Step,
    busy,
    fresh_model,  # noqa: F401  (a fixture)
    hold,
    model,  # noqa: F401  (a fixture)
    nothing_spins,
    pause,
    replies,
    run_status,
    stop_button,
    users,
    wrap_streams,
)
from ._chat_widgets_site import (
    Site,
    config,
    idle,
    open_app,
    send,
    serving_site,
    settle,
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
QUEUED = re.compile(r"\blv-queued\b")
STRIP = "#send-queue"
ITEMS = "#send-queue .lv-send-queue-item .lv-send-queue-text"
NOTE = "#send-queue .lv-send-queue-note"
PAUSED = "The run didn’t complete — not sent yet"
SEND = "Send"
WITHDRAW = "Withdraw this steer"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    with serving_site(tmp_path_factory.mktemp("queue"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def steer(page: Any, text: str) -> None:
    """Mid-run the send key steers."""
    page.fill("#prompt", text)
    page.keyboard.press("Enter")


def queue(page: Any, text: str) -> None:
    """⌥/Alt+Enter mid-run sends once the run is done."""
    page.fill("#prompt", text)
    page.keyboard.press("Alt+Enter")


def texts(page: Any) -> list:
    """The transcript's turns as (role, text), in order."""
    return page.evaluate(
        """() => [...document.querySelectorAll('#transcript > .lv-turn')].map((t) => [
            t.classList.contains('lv-user') ? 'user' : 'assistant',
            [...t.querySelectorAll(':scope .lv-bubble > .lv-body')]
                .map((b) => b.textContent.trim()).join(' '),
        ])"""
    )


def asked(model: Model, key: str, text: str) -> int:  # noqa: F811  (shadows the imported fixture)
    """How many user messages of ``key``'s last call say ``text``."""
    last = model.calls(key)[-1]["messages"]
    return sum(
        1 for m in last if m.get("role") == "user" and text in json.dumps(m["content"])
    )


def running(page: Any, site: Site, model: Model, key: str, *later: Step) -> Any:  # noqa: F811  (shadows the imported fixture)
    """A chat whose run is on screen, its reply's first piece shown and the
    rest held; the Event that lets it go."""
    more = hold()
    model.script(key, Step(parts=["Working ", more, "done."]), *later)
    open_app(page, site.url)
    send(page, f"{key}: begin")
    expect(replies(page).first.locator(".lv-body")).to_have_text("Working")
    wait_for_session(page)
    return more


def test_a_steer_joins_the_run_at_its_next_step(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = running(page, site, model, "queue-1", Step(text="Steered answer."))
    # What a message does now, said before and after there is one.
    expect(page.locator("#prompt")).to_have_attribute("placeholder", "Steer…")
    page.fill("#prompt", "also this")
    expect(page.locator("#send")).to_have_attribute("aria-label", "Steer")
    expect(page.locator("#send")).to_have_attribute(
        "title", "Steer (Enter) · Send when done (⌥/Alt+Enter)"
    )
    page.keyboard.press("Enter")
    # Muted until the run reads it, and withdrawable meanwhile.
    turn = users(page).nth(1)
    expect(turn.locator(".lv-body")).to_have_text("also this")
    expect(turn).to_have_class(QUEUED)
    expect(turn.get_by_role("button", name=WITHDRAW)).to_have_count(1)
    expect(page.locator(STRIP)).to_be_hidden()  # a steer is not queued
    busy(page)

    more.set()
    expect(replies(page)).to_have_count(2)
    idle(page)
    expect(turn).not_to_have_class(QUEUED)
    expect(turn.get_by_role("button", name=WITHDRAW)).to_have_count(0)
    assert texts(page) == [
        ["user", "queue-1: begin"],
        ["assistant", "Working done."],
        ["user", "also this"],
        ["assistant", "Steered answer."],
    ]
    assert asked(model, "queue-1", "also this") == 1


def test_a_steer_stays_in_the_box_until_the_run_is_admitted(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = hold()
    model.script(
        "queue-10",
        Step(parts=["Working ", more, "done."]),
        Step(text="Steered answer."),
    )
    open_app(page, site.url)
    held = HeldStream(page)
    send(page, "queue-10: begin")
    held.caught()
    busy(page)
    # No run to steer yet: sent now, it would only be refused.
    steer(page, "also this")
    expect(page.locator("#prompt")).to_have_value("also this")
    expect(users(page)).to_have_count(1)

    held.release()
    expect(replies(page).first.locator(".lv-body")).to_have_text("Working")
    page.keyboard.press("Enter")
    expect(page.locator("#prompt")).to_have_value("")
    more.set()
    expect(replies(page)).to_have_count(2)
    idle(page)
    assert texts(page) == [
        ["user", "queue-10: begin"],
        ["assistant", "Working done."],
        ["user", "also this"],
        ["assistant", "Steered answer."],
    ]


def test_queued_messages_run_after_the_run_in_order(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = running(
        page,
        site,
        model,
        "queue-2",
        Step(text="First reply."),
        Step(text="Second reply."),
    )
    queue(page, "first queued")
    queue(page, "second queued")
    expect(page.locator(ITEMS)).to_have_text(["first queued", "second queued"])
    expect(users(page)).to_have_count(1)  # in the strip, not the transcript

    more.set()
    expect(replies(page)).to_have_count(3)
    idle(page)
    expect(page.locator(STRIP)).to_be_hidden()
    assert texts(page) == [
        ["user", "queue-2: begin"],
        ["assistant", "Working done."],
        ["user", "first queued"],
        ["assistant", "First reply."],
        ["user", "second queued"],
        ["assistant", "Second reply."],
    ]
    assert asked(model, "queue-2", "first queued") == 1
    assert asked(model, "queue-2", "second queued") == 1


def test_a_stopped_run_holds_the_queue_until_the_user_sends_it(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = running(page, site, model, "queue-3", Step(text="Sent by hand."))
    queue(page, "after the stop")
    expect(page.locator(ITEMS)).to_have_text(["after the stop"])
    stop_button(page).click()
    nothing_spins(page)
    # Paused once the stop lands, with the run still winding down.
    expect(page.locator(NOTE)).to_contain_text(PAUSED)
    expect(page.locator(ITEMS)).to_have_text(["after the stop"])
    # Nothing goes once it has, either.
    more.set()
    run_status(page, str(page.evaluate("() => window.lovia.state.sessionId")))
    expect(page.locator(NOTE)).to_contain_text(PAUSED)
    expect(page.locator(ITEMS)).to_have_text(["after the stop"])
    expect(users(page)).to_have_count(1)

    page.locator(NOTE).get_by_role("button", name=SEND).click()
    expect(users(page)).to_have_count(2)
    expect(replies(page).nth(1).locator(".lv-body")).to_have_text("Sent by hand.")
    idle(page)
    expect(page.locator(STRIP)).to_be_hidden()


# Notes the runs the page hears end on /api/events (the run_finished that
# wakes the send queue), and how many of its fetches are in flight.
WATCH = """(() => {
    window.__finished = [];
    const RealES = window.EventSource;
    window.EventSource = function (url, opts) {
        const es = new RealES(url, opts);
        es.addEventListener('run_finished', (e) => {
            window.__finished.push(JSON.parse(e.data).session_id);
        });
        return es;
    };
    window.EventSource.prototype = RealES.prototype;
    window.__inflight = 0;
    const real = window.fetch.bind(window);
    window.fetch = (...args) => {
        window.__inflight += 1;
        const res = real(...args);
        res.finally(() => { window.__inflight -= 1; }).catch(() => {});
        return res;
    };
})()"""


def woken_and_quiet(page: Any, chat_id: str) -> None:
    """Wait until the page has heard the chat's run end on /api/events, and
    every fetch that wake-up started (the queue's check, a send) is done."""
    page.wait_for_function("(id) => window.__finished.includes(id)", arg=chat_id)
    page.wait_for_function(
        """() => new Promise((done) => {
            // Quiet across a frame and a task: a chain of fetches would
            // have started its next one meanwhile.
            const idle = () => window.__inflight === 0;
            if (!idle()) return done(false);
            requestAnimationFrame(() => setTimeout(() => done(idle()), 50));
        })""",
        polling=100,
    )


def test_a_steer_whose_answer_was_lost_is_not_sent_again(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    page.add_init_script(WATCH)
    streams: list = []
    page.on(
        "request",
        lambda r: streams.append(r) if "/api/chat/stream" in r.url else None,
    )
    more = running(page, site, model, "queue-4", Step(text="Read it once."))
    chat_id = wait_for_session(page)

    # The server takes the steer; its answer never reaches the page.
    def lose_answer(route: Any) -> None:
        route.fetch()
        route.abort()

    page.route("**/api/chat/inject", lose_answer)
    steer(page, "maybe lost")
    expect(page.locator(NOTE)).to_contain_text(
        "Not sure it was sent — check the chat first"
    )
    expect(page.locator(ITEMS)).to_have_text(["maybe lost"])

    more.set()
    # The run's end wakes the queue: it sends nothing on its own.
    woken_and_quiet(page, chat_id)
    assert len(streams) == 1, [r.url for r in streams]
    expect(replies(page)).to_have_count(2)
    idle(page)
    # The run read it (drawn from what the server says), once; the queue
    # keeps it for the user to decide.
    assert texts(page) == [
        ["user", "queue-4: begin"],
        ["assistant", "Working done."],
        ["user", "maybe lost"],
        ["assistant", "Read it once."],
    ]
    expect(page.locator(NOTE)).to_be_visible()
    run_status(page, chat_id)
    expect(users(page)).to_have_count(2)
    assert asked(model, "queue-4", "maybe lost") == 1
    assert len(model.calls("queue-4")) == 2


def test_a_steer_that_raced_the_runs_end_runs_on_its_own(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    wrap_streams(page)
    more = running(page, site, model, "queue-5", Step(text="Raced reply."))
    chat_id = wait_for_session(page)
    # The run ends on the server while the page has yet to hear it.
    resume = pause(page)
    more.set()
    assert run_status(page, chat_id) == "completed"
    busy(page)
    # No run takes it any more: the server says so, the page still streams.
    with page.expect_response("**/api/chat/inject") as answer:
        steer(page, "just in time")
    assert answer.value.json() == {"accepted": False}
    settle(page)  # the page's handler hears it before the run's end
    expect(users(page).nth(1)).to_have_class(QUEUED)
    busy(page)

    resume()
    expect(replies(page)).to_have_count(2)
    idle(page)
    assert texts(page) == [
        ["user", "queue-5: begin"],
        ["assistant", "Working done."],
        ["user", "just in time"],
        ["assistant", "Raced reply."],
    ]
    expect(users(page).nth(1)).not_to_have_class(QUEUED)
    assert asked(model, "queue-5", "just in time") == 1


def test_a_steer_refused_after_the_page_saw_the_run_end_runs_on_its_own(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = running(page, site, model, "queue-6", Step(text="Late reply."))
    chat_id = wait_for_session(page)
    # The steer's request waits while the run ends and the page settles: its
    # refusal comes after the stream it raced is gone.
    held: list = []
    page.route("**/api/chat/inject", lambda route: held.append(route))
    steer(page, "late refusal")
    expect(users(page).nth(1)).to_have_class(QUEUED)
    for _ in range(100):  # a frame's round trip each, while the route takes it
        if held:
            break
        page.evaluate("() => new Promise(requestAnimationFrame)")
    more.set()
    assert run_status(page, chat_id) == "completed"
    idle(page)
    assert len(held) == 1
    with page.expect_response("**/api/chat/inject") as answer:
        held[0].continue_()
    assert answer.value.json() == {"accepted": False}

    expect(replies(page)).to_have_count(2)
    idle(page)
    assert texts(page) == [
        ["user", "queue-6: begin"],
        ["assistant", "Working done."],
        ["user", "late refusal"],
        ["assistant", "Late reply."],
    ]
    expect(users(page).nth(1)).not_to_have_class(QUEUED)
    assert asked(model, "queue-6", "late refusal") == 1


def test_a_steer_the_stopped_run_never_read_goes_back_to_the_queue(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = running(page, site, model, "queue-7", Step(text="Sent by hand."))
    chat_id = wait_for_session(page)
    steer(page, "too late")
    expect(users(page).nth(1).get_by_role("button", name=WITHDRAW)).to_have_count(1)
    stop_button(page).click()
    nothing_spins(page)
    # Out of the transcript, at the queue's head: the run never read it.
    expect(users(page)).to_have_count(1)
    expect(page.locator(ITEMS)).to_have_text(["too late"])
    expect(page.locator(NOTE)).to_contain_text(PAUSED)
    more.set()
    run_status(page, chat_id)
    expect(page.locator(NOTE)).to_contain_text(PAUSED)
    expect(users(page)).to_have_count(1)

    page.locator(NOTE).get_by_role("button", name=SEND).click()
    expect(users(page)).to_have_count(2)
    expect(replies(page).nth(1).locator(".lv-body")).to_have_text("Sent by hand.")
    idle(page)
    expect(page.locator(STRIP)).to_be_hidden()
    assert asked(model, "queue-7", "too late") == 1


def test_a_steer_the_failed_run_never_read_goes_back_to_the_queue(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    fails = hold()
    model.script("queue-8", Step(status=401, gate=fails), Step(text="Read it."))
    open_app(page, site.url)
    send(page, "queue-8: begin")
    chat_id = wait_for_session(page)
    for _ in range(200):  # the model is asked: the run is live and takes steers
        if model.calls("queue-8"):
            break
        page.evaluate("() => new Promise(requestAnimationFrame)")
    assert model.calls("queue-8")
    busy(page)
    steer(page, "while it fails")
    expect(users(page).nth(1).get_by_role("button", name=WITHDRAW)).to_have_count(1)
    fails.set()
    assert run_status(page, chat_id) == "failed"
    nothing_spins(page)
    expect(users(page)).to_have_count(1)
    expect(page.locator(ITEMS)).to_have_text(["while it fails"])
    expect(page.locator(NOTE)).to_contain_text(PAUSED)

    page.locator(NOTE).get_by_role("button", name=SEND).click()
    expect(users(page)).to_have_count(2)
    expect(replies(page).last.locator(".lv-body")).to_have_text("Read it.")
    idle(page)
    assert asked(model, "queue-8", "while it fails") == 1


def test_a_steer_answered_after_the_stop_settled_stays_in_the_queue(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = running(page, site, model, "queue-9", Step(text="Not sent."))
    chat_id = wait_for_session(page)
    # The steer's request waits until the stop has settled the page.
    held: list = []
    page.route("**/api/chat/inject", lambda route: held.append(route))
    steer(page, "slow answer")
    for _ in range(100):  # a frame's round trip each, while the route takes it
        if held:
            break
        page.evaluate("() => new Promise(requestAnimationFrame)")
    assert len(held) == 1
    stop_button(page).click()
    nothing_spins(page)
    expect(page.locator(ITEMS)).to_have_text(["slow answer"])
    with page.expect_response("**/api/chat/inject"):
        held[0].continue_()
    settle(page)
    more.set()
    run_status(page, chat_id)
    # Whatever the answer said, the queue holds it, once, and nothing sent it.
    expect(page.locator(NOTE)).to_contain_text(PAUSED)
    expect(page.locator(ITEMS)).to_have_text(["slow answer"])
    expect(users(page)).to_have_count(1)
    assert len(model.calls("queue-9")) == 1
    assert asked(model, "queue-9", "slow answer") == 0
