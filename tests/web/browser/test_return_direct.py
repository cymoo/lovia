"""A ``return_direct`` tool's result drawn as the answer: Markdown in the
reply's body under the folded steps, with the reply's copy button and its
``#ask`` links, the same live and reloaded; a UI component's card is the
answer by itself.

``return_direct_app.py``. Skipped without ``playwright``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import idle, open_app, send, wait_for_session
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
    serving,
)

pytestmark = pytest.mark.browser
APP = Path(__file__).with_name("return_direct_app.py")
REPLY = "#transcript .lv-turn.lv-assistant >> nth=-1"
ANSWER = ".lv-bubble > .lv-body[data-direct]"

# The reply's bubble, part by part: what a reload must draw the same.
PARTS = """el => [...el.querySelector('.lv-bubble').children]
  .filter(c => !c.matches('.lv-turn-footer'))
  .map(c => c.matches('.lv-body')
    ? `body${c.hasAttribute('data-direct') ? '*' : ''}: ${c.innerHTML}`
    : `${c.className} open=${!!c.open}: ${c.querySelector('summary')?.textContent ?? ''}`)"""


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    root = tmp_path_factory.mktemp("return-direct")
    with serving(lambda port: [str(APP), str(port), str(root / "chat.db")], root) as u:
        yield u


@pytest.fixture
def page(browser: Any, url: str) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        open_app(fresh, url)
        yield fresh


def test_the_result_is_the_answer_live_and_reloaded(page: Any, url: str) -> None:
    send(page, "with filler")
    idle(page)
    reply = page.locator(REPLY)
    answer = reply.locator(ANSWER)
    expect(answer.locator("h2")).to_have_text("Clause 7")
    expect(answer.locator("strong")).to_have_text("exempt")
    expect(answer.locator("pre code.hljs")).to_contain_text("print('quokka')")
    # The filler stays above the steps, which stay folded; the answer is last.
    live = reply.evaluate(PARTS)
    assert [p.split(":")[0] for p in live] == [
        "body",
        "lv-activity open=false",
        "body*",
    ], live
    expect(reply.locator(".lv-turn-footer .lv-btn-copy")).to_have_count(1)

    open_app(page, url, wait_for_session(page))
    expect(page.locator(REPLY).locator(ANSWER)).to_have_count(1)
    assert page.locator(REPLY).evaluate(PARTS) == live


def test_with_no_filler_it_still_copies_and_asks(page: Any) -> None:
    send(page, "bare")
    idle(page)
    reply = page.locator(REPLY)
    expect(reply.locator(ANSWER)).to_have_count(1)
    expect(reply.locator(".lv-bubble > .lv-body")).to_have_count(1)
    expect(reply.locator(".lv-turn-footer .lv-btn-copy")).to_have_count(1)
    reply.locator(f'{ANSWER} a[href="#ask"]').click()
    user = page.locator("#transcript .lv-turn.lv-user").last
    expect(user).to_contain_text("Which animals are not?")
    idle(page)
    expect(page.locator(REPLY)).to_contain_text("Done.")


def test_a_component_result_is_its_own_answer(page: Any) -> None:
    send(page, "table")
    idle(page)
    reply = page.locator(REPLY)
    expect(reply.locator(".lv-tool--ui")).to_have_count(1)
    expect(reply.locator(".lv-tool--ui")).to_contain_text("quokka")
    expect(reply.locator(".lv-bubble > .lv-body")).to_have_count(0)
