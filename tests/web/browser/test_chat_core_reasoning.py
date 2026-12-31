"""A reply's reasoning (``chat/chat.js``): streamed into a fold (the lone
step of the reply's activity line) that is open while the model thinks and
closed, timed, once the answer begins (left open when the user opened its
line); drawn closed, untimed, when the chat is opened again from its history.
And the activity line it sits in, while the run calls tools between thoughts.

The model is a stub in this process (``_reasoning_site.py``) that streams
``reasoning_content`` before its answer. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Iterator

import pytest

from ._chat_core_site import replies
from ._chat_widgets_site import (
    Site,
    config,
    idle,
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
from ._reasoning_site import (
    Model,
    fresh_model,  # noqa: F401  (a fixture)
    model,  # noqa: F401  (a fixture)
)

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    with serving_site(tmp_path_factory.mktemp("reasoning"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def is_open(fold: Any) -> bool:
    return bool(fold.evaluate("(d) => d.open"))


def spins(line: Any) -> bool:
    """Whether the folded line's spinner shows."""
    return bool(
        line.locator(".lv-activity-now").evaluate(
            "(n) => getComputedStyle(n, '::before').content !== 'none'"
        )
    )


def test_the_step_line_names_the_latest_call_while_the_model_thinks_again(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    (site.root / "ws" / "a.txt").write_text("A")
    (site.root / "ws" / "b.txt").write_text("B")
    first, called, second, answer = (threading.Event() for _ in range(4))
    model.script(
        [("reasoning", "Look at a."), first, ("tool", "read_file", {"path": "a.txt"})],
        [
            called,
            ("reasoning", "Now b."),
            second,
            ("tool", "read_file", {"path": "b.txt"}),
        ],
        [answer, ("content", "Both read.")],
    )
    open_app(page, site.url)
    send(page, "Read both")
    reply = replies(page).first
    line = reply.locator("details.lv-activity")
    now = line.locator(":scope > summary .lv-activity-now")
    expect(now).to_have_text("Thinking…")
    height = line.bounding_box()["height"]
    assert spins(line)

    first.set()
    expect(now).to_contain_text("a.txt")
    # The model is called again: no dots under the line, which still spins
    # and keeps its place.
    expect(page.locator("#awaiting-model")).to_have_count(1)
    expect(page.locator("#awaiting-model")).to_be_hidden()
    assert spins(line)

    # Thinking again: the line still names the call, not "Thinking…".
    called.set()
    expect(line.locator(".lv-reasoning-content").nth(1)).to_have_text("Now b.")
    expect(now).to_contain_text("a.txt")
    assert spins(line)
    assert line.bounding_box()["height"] == height

    second.set()
    expect(now).to_contain_text("b.txt")
    assert line.bounding_box()["height"] == height

    # The answer begins: the digest takes the line's place.
    answer.set()
    expect(reply.locator(".lv-body")).to_have_text("Both read.")
    expect(now).to_be_hidden()
    expect(line.locator(":scope > summary .lv-activity-label")).to_contain_text(
        "Thought"
    )
    idle(page)


def test_thinking_the_user_opened_stays_open_once_it_is_done(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more, answer = threading.Event(), threading.Event()
    model.script(
        [
            ("reasoning", "Weighing "),
            more,
            ("reasoning", "it."),
            answer,
            ("content", "Blue."),
        ]
    )
    open_app(page, site.url)
    send(page, "Which color?")
    reply = replies(page).first
    fold = reply.locator("details.lv-reasoning")
    expect(fold.locator(".lv-reasoning-content")).to_have_text("Weighing")
    line = reply.locator("details.lv-activity")
    line.locator(":scope > summary").click()
    expect(fold.locator(".lv-reasoning-content")).to_be_visible()
    page.wait_for_timeout(1100)  # long enough to be timed
    more.set()
    expect(fold.locator(".lv-reasoning-content")).to_have_text("Weighing it.")

    answer.set()
    expect(reply.locator(".lv-body")).to_have_text("Blue.")
    expect(fold).to_have_class("lv-reasoning lv-done")
    expect(fold.locator(".lv-reasoning-label")).to_have_text(
        re.compile(r"^Thought for \d+\.\ds$")
    )
    # Left as the user had it: open, the thought in view.
    assert is_open(line)
    assert is_open(fold)
    expect(fold.locator(".lv-reasoning-content")).to_be_visible()
    idle(page)


def test_reasoning_folds_away_once_the_answer_begins_and_comes_back_folded(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more, answer = threading.Event(), threading.Event()
    model.script(
        [
            ("reasoning", "Weighing the options. "),
            more,
            ("reasoning", "Blue it is."),
            answer,
            ("content", "Blue."),
        ]
    )
    open_app(page, site.url)
    send(page, "Which color?")
    reply = replies(page).first
    fold = reply.locator("details.lv-reasoning")
    # Open while the model thinks, the thought growing in it — inside the
    # reply's activity line, which stays closed and says what goes on.
    expect(fold.locator(".lv-reasoning-content")).to_have_text("Weighing the options.")
    expect(fold.locator(".lv-reasoning-label")).to_have_text("Thinking…")
    assert is_open(fold)
    assert not is_open(reply.locator("details.lv-activity"))
    expect(fold).not_to_have_class("lv-reasoning lv-done")
    # Thinking that takes a second or more is timed (below): only time
    # passing makes it so.
    page.wait_for_timeout(1100)
    more.set()
    expect(fold.locator(".lv-reasoning-content")).to_have_text(
        "Weighing the options. Blue it is."
    )
    assert is_open(fold)

    # The answer's first words close it, saying how long the thinking took
    # (from its first piece to its last: held in between here, so a second
    # and more).
    answer.set()
    expect(reply.locator(".lv-body")).to_have_text("Blue.")
    expect(fold).to_have_class("lv-reasoning lv-done")
    expect(fold.locator(".lv-reasoning-label")).to_have_text(
        re.compile(r"^Thought for \d+\.\ds$")
    )
    assert not is_open(fold)
    # Above the answer, in the same bubble.
    assert reply.evaluate(
        """(turn) => {
            const fold = turn.querySelector('details.lv-reasoning');
            const body = turn.querySelector('.lv-body');
            return !!(fold.compareDocumentPosition(body) & Node.DOCUMENT_POSITION_FOLLOWING);
        }"""
    )
    # The reply's activity line holds it, closed, and names it.
    line = reply.locator("details.lv-activity")
    expect(line.locator("details.lv-reasoning")).to_have_count(1)
    expect(line.locator(":scope > summary .lv-activity-label")).to_have_text("Thought")
    assert not is_open(line)
    idle(page)

    # Opened again: drawn from the history, folded, with no duration (the
    # history keeps none).
    open_app(page, site.url, wait_for_session(page))
    fold = replies(page).first.locator("details.lv-reasoning")
    expect(fold).to_have_count(1)
    expect(fold).to_have_class("lv-reasoning lv-done")
    expect(fold.locator(".lv-reasoning-label")).to_have_text("Thought")
    expect(fold.locator(".lv-reasoning-content")).to_have_text(
        "Weighing the options. Blue it is."
    )
    assert not is_open(fold)
    expect(replies(page).first.locator(".lv-body")).to_have_text("Blue.")
    # It is the one step of the reply's activity line, which is closed too
    # and names it.
    line = replies(page).first.locator("details.lv-activity")
    expect(line.locator("details.lv-reasoning")).to_have_count(1)
    expect(line.locator(":scope > summary .lv-activity-label")).to_have_text("Thought")
    assert not is_open(line)
    # One click on the line opens it and its lone step, whose own row hides:
    # the line already names it.
    line.locator(":scope > summary").click()
    expect(fold.locator(".lv-reasoning-content")).to_be_visible()
    assert is_open(line)
    assert is_open(fold)
    expect(fold.locator(":scope > summary")).to_be_hidden()


# Several blocks' worth (REASONING_BLOCK_CHARS in chat.js), blank lines and all.
LONG_THOUGHT = "".join(f"{i}. Weigh option {i}.\n" + "\n" * (i % 3) for i in range(400))


def test_a_long_thought_grows_by_appending_and_reads_as_one_text(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more, answer = threading.Event(), threading.Event()
    model.script(
        [
            ("reasoning", LONG_THOUGHT),
            more,
            ("reasoning", LONG_THOUGHT),
            ("reasoning", "Blue it is."),
            answer,
            # Nothing between the thought's last piece and the answer's first.
            ("reasoning", " Sure."),
            ("content", "Blue."),
        ]
    )
    open_app(page, site.url)
    send(page, "Which color?")
    reply = replies(page).first
    reply.locator("details.lv-activity > summary").click()
    content = reply.locator(".lv-reasoning-content")

    def shows(text: str) -> None:
        page.wait_for_function(
            "(t) => document.querySelector('.lv-reasoning-content')?.textContent === t",
            arg=text,
        )

    shows(LONG_THOUGHT)
    # Something is selected in it when more comes.
    content.evaluate(
        """(el) => {
            window.firstNode = document.createTreeWalker(el, NodeFilter.SHOW_TEXT).nextNode();
            getSelection().setBaseAndExtent(window.firstNode, 3, window.firstNode, 18);
        }"""
    )
    assert page.evaluate("() => getSelection().toString()") == "Weigh option 0."
    more.set()
    whole = LONG_THOUGHT * 2 + "Blue it is."
    shows(whole)
    assert page.evaluate("() => getSelection().toString()") == "Weigh option 0."
    assert content.evaluate("(el) => el.contains(window.firstNode)")

    answer.set()
    expect(reply.locator(".lv-body")).to_have_text("Blue.")
    shows(whole + " Sure.")
    # Looks and copies as the same text in one piece (what a reload draws).
    drawn = content.evaluate(
        """(el) => {
            const read = () => {
                getSelection().selectAllChildren(el);
                return [el.scrollHeight, getSelection().toString()];
            };
            const blocks = read();
            el.textContent = el.textContent;
            return { blocks, one: read() };
        }"""
    )
    assert drawn["blocks"] == drawn["one"]
    idle(page)


def test_a_reload_while_the_model_thinks_draws_the_thought_in_a_few_writes(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    answer = threading.Event()
    pieces = [f"piece {i}\n" for i in range(3000)]
    model.script([*(("reasoning", p) for p in pieces), answer, ("content", "Blue.")])
    drawn = """(t) =>
        document.querySelector('.lv-reasoning-content')?.textContent === t"""
    page.add_init_script(
        """window.writes = 0;
        new MutationObserver((records) => {
            for (const r of records) {
                const el = r.target.nodeType === 1 ? r.target : r.target.parentElement;
                if (el?.closest('.lv-reasoning-content')) window.writes += 1;
            }
        }).observe(document, { childList: true, characterData: true, subtree: true });"""
    )
    open_app(page, site.url)
    send(page, "Which color?")
    page.wait_for_function(drawn, arg="".join(pieces))
    # The run's deltas are replayed one by one: not a write each.
    open_app(page, site.url, wait_for_session(page))
    page.wait_for_function(drawn, arg="".join(pieces))
    assert page.evaluate("() => window.writes") < len(pieces) / 5

    answer.set()
    expect(replies(page).first.locator(".lv-body")).to_have_text("Blue.")
    idle(page)


def test_a_folded_line_flags_a_failed_step_and_a_read_file_is_coloured_once_opened(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    (site.root / "ws" / "app.py").write_text("def main():\n    return 1\n")
    model.script(
        [("tool", "read_file", {"path": "app.py"})],
        [("tool", "read_file", {"path": "missing.py"})],
        [("content", "Read.")],
    )
    open_app(page, site.url)
    send(page, "Read the app")
    reply = replies(page).first
    expect(reply.locator(".lv-body")).to_have_text("Read.")
    line = reply.locator("details.lv-activity")
    cards = line.locator("details.lv-tool")
    expect(cards).to_have_count(2)
    # One step failed: the folded line says so.
    expect(line.locator(":scope > summary .lv-activity-icon")).to_be_visible()
    # Nobody has opened the card: the file is there as plain text, no span
    # per token (most of a long chat's page, once).
    code = cards.first.locator(".lv-tool-result code")
    expect(code).to_contain_text("def main")
    expect(code.locator("[class^='hljs-']")).to_have_count(0)

    line.locator(":scope > summary").click()
    cards.first.locator(":scope > summary").click()
    expect(code.locator(".hljs-keyword").first).to_have_text("def")
