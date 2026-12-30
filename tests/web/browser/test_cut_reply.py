"""A reply cut at the model's output limit says so under it, the same live and
reloaded: after some text, while still reasoning, or with nothing kept at all.

``cut_reply_app.py``. Skipped without ``playwright``.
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
APP = Path(__file__).with_name("cut_reply_app.py")
REPLY = "#transcript .lv-turn.lv-assistant >> nth=-1"
NOTICE = ".lv-bubble > .lv-cut-notice"


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    root = tmp_path_factory.mktemp("cut-reply")
    with serving(lambda port: [str(APP), str(port), str(root / "chat.db")], root) as u:
        yield u


@pytest.fixture
def page(browser: Any, url: str) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        open_app(fresh, url)
        yield fresh


@pytest.mark.parametrize("prompt", ["partial", "thinking", "nothing"])
def test_a_cut_reply_says_so_live_and_reloaded(
    page: Any, url: str, prompt: str
) -> None:
    send(page, prompt)
    expect(page.locator(NOTICE)).to_have_count(1)
    idle(page)

    def last_reply() -> None:
        expect(page.locator(NOTICE)).to_have_count(1)
        # Under everything else the reply holds; only its footer comes after.
        parts = page.locator(REPLY).evaluate(
            "el => [...el.querySelector('.lv-bubble').children]"
            ".filter(c => !c.matches('.lv-turn-footer')).map(c => c.className)"
        )
        assert parts[-1] == "lv-cut-notice", parts

    last_reply()
    open_app(page, url, wait_for_session(page))
    last_reply()


def test_a_whole_reply_has_no_notice(page: Any) -> None:
    send(page, "hello")
    expect(page.locator(REPLY)).to_contain_text("Whole.")
    idle(page)
    expect(page.locator(NOTICE)).to_have_count(0)
