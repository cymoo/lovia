"""A running call's progress: on the folded step line and as one muted row
under its card's summary, replaced by each report, kept across a reload, and
gone with the result; a registered card gets the whole of it.

``tool_progress_app.py``. Skipped without ``playwright``.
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
APP = Path(__file__).with_name("tool_progress_app.py")
CARD = '#transcript .lv-tool[data-tool="build"]'

# A card that draws every line of the progress, and says when there is none.
REGISTER = """() => lovia.registerToolCard('build', {
  render(el, tool) {
    el.dataset.progress = tool.progress ? tool.progress.message : 'none';
  },
})"""


@pytest.fixture(scope="module")
def root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("tool-progress")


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


def test_the_card_shows_the_latest_progress_until_the_result(
    page: Any, url: str, root: Path
) -> None:
    send(page, "build it")
    # The folded step line, all a running turn shows, carries it.
    line = page.locator("#transcript .lv-activity > summary .lv-activity-progress")
    expect(line).to_have_text("resolving · 25%")
    expect(line).to_be_visible()
    # Replaced, not appended: the last line of the newest report.
    expect(line).to_have_text("linking app · 75%")
    page.locator("#transcript .lv-activity > summary").click()  # its steps
    expect(line).to_be_hidden()  # the card's own row says it now
    card = page.locator(CARD)
    row = card.locator("summary .lv-tool-progress")
    expect(row).to_be_visible()
    expect(row).to_have_text("linking app · 75%")
    # A registered card draws again with each report, and gets all of it.
    page.evaluate(REGISTER)
    ui = card.locator(".lv-tool-ui")
    expect(ui).to_have_attribute("data-progress", "compiling 12 files\nlinking app")
    # Folded by the user, it stays folded through the reports that follow.
    card.evaluate("el => { el.open = false; }")
    page.wait_for_timeout(800)
    assert card.evaluate("el => el.open") is False

    # A reload re-attaches: the snapshot brings the latest progress back.
    open_app(page, url, wait_for_session(page))
    page.evaluate(REGISTER)
    expect(page.locator(CARD).locator("summary .lv-tool-progress")).to_have_text(
        "linking app · 75%"
    )

    (root / "release").touch()
    idle(page)
    card = page.locator(CARD)
    expect(card.locator(".lv-tool-progress")).to_have_count(0)
    expect(page.locator("#transcript .lv-activity-progress:not(:empty)")).to_have_count(
        0
    )
    expect(card).to_have_attribute("data-status", "done")
    expect(card.locator(".lv-tool-ui")).to_have_attribute("data-progress", "none")
