"""A running shell call: after its first two seconds a timer and the last
five lines of its output on the folded step line, all of the output in the
opened card kept at its end, the timer carried across a reload, and all of it
gone with the result.

``shell_output_app.py``. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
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
APP = Path(__file__).with_name("shell_output_app.py")
CARD = '#transcript .lv-tool[data-tool="shell"]'

# The card's timer and tail the moment it is drawn, and its timer's text.
FIRST = """() => new Promise((done) => {
  const look = () => {
    const card = document.querySelector('#transcript .lv-tool[data-tool="shell"]');
    if (!card) return setTimeout(look, 10);
    done({
      timer: card.querySelector('.lv-tool-timer')?.textContent ?? null,
      tail: !!card.querySelector('.lv-tool-tail'),
    });
  };
  look();
})"""

AT_END = """(el) => el.scrollHeight > el.clientHeight
  && el.scrollHeight - el.scrollTop - el.clientHeight < 8"""


@pytest.fixture(scope="module")
def root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("shell-output")


@pytest.fixture(scope="module")
def url(root: Path) -> Iterator[str]:
    with serving(
        lambda port: [str(APP), str(port), str(root / "chat.db"), str(root)], root
    ) as u:
        yield u
        (root / "release").touch()  # never leave the tool waiting at shutdown


@pytest.fixture
def page(browser: Any, url: str) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        open_app(fresh, url)
        yield fresh


def seconds(text: str) -> int:
    match = re.fullmatch(r"(\d+)s", text)
    assert match, text
    return int(match.group(1))


def test_a_running_command_shows_its_time_and_output(
    page: Any, url: str, root: Path
) -> None:
    send(page, "run the tests")
    # A quick command never flickers: nothing but the card at first.
    assert page.evaluate(FIRST) == {"timer": None, "tail": False}

    line = page.locator("#transcript .lv-activity > summary")
    timer = line.locator(".lv-activity-timer")
    expect(timer).to_be_visible()
    expect(timer).to_have_text(re.compile(r"^\d+s$"))
    rows = line.locator(".lv-activity-tail > span")
    expect(rows).to_have_count(5)
    expect(rows.last).to_have_text(re.compile(r"^tests/test_\d+\.py PASSED$"))
    # Output, not a status: no progress line beside it.
    expect(line.locator(".lv-activity-progress")).to_have_text("")

    # Opened, the card holds all of it, followed at its end.
    line.click()
    card = page.locator(CARD)
    card.evaluate("el => { el.open = false; }")
    card.locator("summary").click()
    expect(card).to_have_js_property("open", True)
    expect(line.locator(".lv-activity-tail")).to_be_hidden()
    expect(card.locator(".lv-tool-tail")).to_be_hidden()
    out = card.locator(".lv-tool-result")
    expect(out).to_have_attribute("data-live", "")
    expect(out).to_contain_text("collecting")
    assert "\x1b" not in out.inner_text()
    page.wait_for_function(AT_END, arg=out.element_handle())
    grown = len(out.inner_text())
    page.wait_for_function(
        f"(el) => el.textContent.length > {grown} && ({AT_END})(el)",
        arg=out.element_handle(),
    )

    # A reload picks the clock up where it was, not from zero.
    expect(card.locator(".lv-tool-timer")).to_have_text(re.compile(r"^([4-9]|\d\d+)s$"))
    before = seconds(card.locator(".lv-tool-timer").text_content() or "")
    open_app(page, url, wait_for_session(page))
    page.wait_for_selector(f"{CARD} .lv-tool-timer", state="attached")
    # Folded again, so its text, not what is drawn.
    after = seconds(page.locator(f"{CARD} .lv-tool-timer").text_content() or "")
    assert after >= before

    # A reader scrolled up in the output keeps their place when it ends.
    card = page.locator(CARD)
    # The line opens its lone card, and the card's toggle, dispatched later,
    # scrolls the box to its end: wait for it, or it can land after the
    # scroll below. The box being at its end proves nothing — folded, it
    # already is.
    card.evaluate(
        """el => { el._toggled = new Promise((done) =>
          el.addEventListener('toggle', () => done(), { once: true })); }"""
    )
    page.locator("#transcript .lv-activity > summary").click()
    card.evaluate("el => el._toggled")
    out = card.locator(".lv-tool-result")
    page.wait_for_function(AT_END, arg=out.element_handle())
    place = out.evaluate(
        "el => (el.scrollTop = Math.floor((el.scrollHeight - el.clientHeight) / 2))"
    )
    assert place > 0
    # Held while they read: past its cap the output is a sliding window.
    held = out.text_content()
    page.wait_for_timeout(700)
    assert out.text_content() == held
    (root / "release").touch()
    idle(page)
    expect(card).to_have_attribute("data-status", "done")
    assert out.evaluate("el => el.scrollTop") == place
    expect(card.locator(".lv-tool-timer")).to_have_count(0)
    expect(card.locator(".lv-tool-tail")).to_have_count(0)
    expect(page.locator("#transcript .lv-activity-timer:not(:empty)")).to_have_count(0)
    expect(page.locator("#transcript .lv-activity-tail:not(:empty)")).to_have_count(0)
    result = card.locator(".lv-tool-result")
    expect(result).not_to_have_attribute("data-live", "")
    expect(result).to_contain_text(re.compile(r"=== \d+ passed ==="))
