"""A selection in a running command's log (``background/log-view.js``) survives
the output that comes after it: copying a line from a busy command works.

The command is started by the assistant itself (a stub model calls ``shell``
with ``background: true``) and prints more once the test lets it go.
``_background_site.py`` says how. Skipped without ``playwright``.
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from ._background_site import (
    BODY,
    Site,
    held_command,
    new_chat,
    open_background,
    open_chat,
    open_item,
    serving_site,
    token,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    new_page,
)

pytestmark = pytest.mark.browser

BLOCK = f"{BODY} .lv-log > .lv-log-block"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        yield fresh


def test_a_selection_in_the_log_survives_more_output_in_its_block(
    page: Any, site: Site
) -> None:
    chat, gate = new_chat(), token()
    site.start_command(
        chat, held_command(gate, "first line\\n", "second line\\n"), "Talker"
    )
    open_chat(page, site, chat)
    open_background(page)
    open_item(page, "Talker")
    page.wait_for_function(
        f"() => document.querySelector('{BLOCK}')?.textContent === 'first line\\n'"
    )
    # The user selects the line, as a drag over it would.
    page.evaluate(
        f"""() => {{
            const text = document.querySelector('{BLOCK}').firstChild;
            const range = document.createRange();
            range.setStart(text, 0);
            range.setEnd(text, 'first line'.length);
            getSelection().removeAllRanges();
            getSelection().addRange(range);
        }}"""
    )
    assert page.evaluate("() => getSelection().toString()") == "first line"
    site.release(gate)  # "second line" goes into the same block
    page.wait_for_function(
        f"() => document.querySelector('{BLOCK}')?.textContent"
        " === 'first line\\nsecond line\\n'"
    )
    assert page.evaluate("() => getSelection().toString()") == "first line"
