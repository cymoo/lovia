"""The turns no one typed (``chat/chat-notices.js``): a background task's
report, a background command's exit and the runner's own words to the
model draw as notice cards — a head and a first line, opening to the rest —
while what a person typed stays their text, however it reads.

Chats seeded into ``lovia web``'s database (``_chat_widgets_site.py``); no
model is called. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import (
    Model,
    Site,
    chat,
    config,
    model,  # noqa: F401  (a fixture)
    open_app,
    serving_site,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
TURNS = "#transcript .lv-turn.lv-user"
REPORT = (
    "[subagent t1: done] agent=helper elapsed=75s\n"
    "## Findings\n"
    "The build is **green**.\n"
    "- one flaky test"
)
FAILED = "[subagent t2: failed] agent=helper elapsed=3s\nThe tool crashed."
SILENT = "[subagent t3: done] agent=helper elapsed=1s"
EXIT = (
    "[process bg-1: exited with code 1] Run the tests\n"
    "$ pytest -q\n"
    "Call read_process_output('bg-1') for its output."
)
TWO_EXITS = (
    "[process bg-2: exited with code 0] make build\n"
    "$ make build\n"
    "Call read_process_output('bg-2') for its output.\n\n"
    "[process bg-3: exited with code unknown] Serve\n"
    "$ python -m http.server\n"
    "Call read_process_output('bg-3') for its output."
)
SENT_BACK = "Your answer must cite a source.\nTry again with one."


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("notices"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def opened(page: Any, site: Site, *entries: dict) -> Any:
    """A chat of ``entries`` (each answered), open; its user turns."""
    run: list = []
    for e in entries:
        run += [e, {"assistant": "Noted."}]
    ids = site.chats(chat("Notices", run))
    open_app(page, site.url, ids["Notices"])
    expect(page.locator("#chat-title")).to_have_text("Notices")
    return page.locator(TURNS)


def card_of(turn: Any) -> Any:
    return turn.locator("details.lv-report-card")


def test_a_task_report_is_a_card_that_opens_to_its_body(page: Any, site: Site) -> None:
    turn = opened(page, site, {"user": REPORT, "origin": "subagent"}).first
    expect(turn).to_have_class(re.compile(r"\blv-report\b"))
    card = card_of(turn)
    expect(card.locator(".lv-context-title")).to_have_text("Task report")
    expect(card.locator(".lv-report-meta")).to_have_text("1:15")
    status = card.locator(".lv-context-trigger")
    expect(status).to_have_text("Done")
    expect(status).to_have_class(re.compile(r"lv-context-trigger--proactive"))
    # Its first line as words: no heading marks.
    expect(card.locator(".lv-report-preview")).to_have_text("Findings")
    expect(card.locator(".lv-report-chevron")).to_have_count(1)
    body = card.locator(".lv-report-body")
    expect(body).to_be_hidden()
    card.locator("summary").click()
    expect(card).to_have_attribute("open", "")
    expect(body.locator("h2")).to_have_text("Findings")  # rendered as Markdown
    expect(body.locator("strong")).to_have_text("green")
    expect(body.locator("li")).to_have_text("one flaky test")
    card.locator("summary").click()
    expect(body).to_be_hidden()


def test_a_failed_report_says_so(page: Any, site: Site) -> None:
    card = card_of(opened(page, site, {"user": FAILED, "origin": "subagent"}).first)
    status = card.locator(".lv-context-trigger")
    expect(status).to_have_text("Failed")
    expect(status).to_have_class(re.compile(r"lv-context-trigger--failed"))
    expect(card.locator(".lv-report-meta")).to_have_text("0:03")
    expect(card.locator(".lv-report-preview")).to_have_text("The tool crashed.")


def test_a_report_with_no_body_has_nothing_to_open(page: Any, site: Site) -> None:
    card = card_of(opened(page, site, {"user": SILENT, "origin": "subagent"}).first)
    expect(card).to_have_class(re.compile(r"\blv-report-empty\b"))
    expect(card.locator(".lv-report-preview")).to_have_count(0)
    card.locator("summary").click()
    expect(card).not_to_have_attribute("open", "")


def test_a_record_with_no_origin_reads_a_report_by_its_text(
    page: Any, site: Site
) -> None:
    turn = opened(page, site, {"user": FAILED}).first
    expect(card_of(turn).locator(".lv-context-title")).to_have_text("Task report")


def test_what_a_person_typed_stays_their_text(page: Any, site: Site) -> None:
    turns = opened(
        page,
        site,
        {"user": REPORT, "origin": "user"},
        {"user": EXIT, "origin": "user"},
    )
    for i, text in enumerate((REPORT, EXIT)):
        expect(turns.nth(i)).not_to_have_class(re.compile(r"\blv-report\b"))
        expect(card_of(turns.nth(i))).to_have_count(0)
        expect(turns.nth(i).locator(".lv-body")).to_have_text(text)


def test_a_command_exit_is_a_card_naming_its_code(page: Any, site: Site) -> None:
    turn = opened(page, site, {"user": EXIT, "origin": "process"}).first
    expect(turn).to_have_class(re.compile(r"\blv-report\b"))
    card = card_of(turn)
    expect(card).to_have_class(re.compile(r"\blv-process-card\b"))
    expect(card.locator(".lv-context-title")).to_have_text("Background command ended")
    status = card.locator(".lv-context-trigger")
    expect(status).to_have_text("Failed · exit code 1")
    expect(status).to_have_class(re.compile(r"lv-context-trigger--failed"))
    expect(card.locator(".lv-report-preview")).to_have_text("Run the tests")
    card.locator("summary").click()
    body = card.locator(".lv-report-body")
    expect(body).to_have_class(re.compile(r"\blv-report-plain\b"))
    expect(body).to_have_text("$ pytest -q")


def test_exits_told_together_are_a_card_each(page: Any, site: Site) -> None:
    cards = card_of(opened(page, site, {"user": TWO_EXITS, "origin": "process"}).first)
    expect(cards).to_have_count(2)
    expect(cards.nth(0).locator(".lv-context-trigger")).to_have_text("Done")
    expect(cards.nth(0).locator(".lv-context-trigger")).to_have_class(
        re.compile(r"lv-context-trigger--proactive")
    )
    # Its title is its command: the line under the head is the command,
    # all of it on show, nothing to open.
    expect(cards.nth(0).locator(".lv-report-preview")).to_have_text("$ make build")
    expect(cards.nth(0)).to_have_class(re.compile(r"\blv-report-whole\b"))
    cards.nth(0).locator("summary").click()
    expect(cards.nth(0)).not_to_have_attribute("open", "")
    # An unknown code names none.
    expect(cards.nth(1).locator(".lv-context-trigger")).to_have_count(0)
    expect(cards.nth(1).locator(".lv-report-preview")).to_have_text("Serve")


def test_the_runners_own_words_are_a_card_shown_as_written(
    page: Any, site: Site
) -> None:
    turn = opened(page, site, {"user": SENT_BACK, "origin": "runtime"}).first
    expect(turn).to_have_class(re.compile(r"\blv-runtime\b"))
    card = card_of(turn)
    expect(card.locator(".lv-context-title")).to_have_text("Sent back to the model")
    expect(card.locator(".lv-report-preview")).to_have_text(
        "Your answer must cite a source."
    )
    card.locator("summary").click()
    expect(card.locator(".lv-report-body")).to_have_text(SENT_BACK)


def test_a_card_turn_offers_no_message_actions(page: Any, site: Site) -> None:
    turns = opened(
        page,
        site,
        {"user": "Plain words", "origin": "user"},
        {"user": REPORT, "origin": "subagent"},
    )
    typed, report = turns.nth(0), turns.nth(1)
    expect(typed.locator("button")).not_to_have_count(0)
    expect(report.locator("button")).to_have_count(0)
