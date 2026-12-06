"""A deployer's page may keep the context ring and leave out its details
popover (a template override, docs/en/web-customizing.md): the ring still shows
how full the context is. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
    new_page,
    serving,
)

pytestmark = pytest.mark.browser
APP = Path(__file__).with_name("ring_only_app.py")


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    root = tmp_path_factory.mktemp("ring-only")
    assets = root / "assets"
    assets.mkdir()
    db = str(root / "chat.db")
    with serving(lambda port: [str(APP), str(port), db, str(assets)], root) as u:
        yield u


def test_the_ring_shows_the_usage_without_its_popover(browser: Any, url: str) -> None:  # noqa: F811
    with new_page(browser) as page:
        load(page, url)
        expect(page.locator("#context-popover")).to_have_count(0)
        ring = page.locator("#context-ring")
        expect(ring).to_have_class(re.compile(r"\blv-hidden\b"))
        page.fill("#prompt", "hello")
        page.keyboard.press("Enter")
        expect(page.locator("#transcript")).to_contain_text("Done.")
        expect(ring).not_to_have_class(re.compile(r"\blv-hidden\b"))
        expect(ring).to_have_attribute("aria-label", re.compile(r"1\.2k"))
