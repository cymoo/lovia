"""A workspace link in a reply (``[the report](docs/report.md)``) opens the
file in the Files panel; a modified click keeps the link's own href.

The reply is a stub model's, sent from the page's composer.
``_background_site.py`` says how. Skipped without ``playwright``.
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from ._background_site import NAME, Site, Step, serving_site, token
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
    new_page,
)

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        yield fresh
    site.model.let_go()


def test_a_reply_link_opens_its_file_in_the_panel(page: Any, site: Site) -> None:
    d = token()
    (site.ws / d).mkdir()
    (site.ws / d / "notes.md").write_text("# Notes\n\nkept here\n")
    word = f"link-{token()}"
    site.model.scripts[word] = [Step(text=f"See [the notes]({d}/notes.md).")]
    load(page, site.url)
    page.fill("#prompt", f"Where are they? ({word})")
    page.click("#send")
    link = page.locator("#transcript .lv-bubble a", has_text="the notes")
    expect(link).to_have_attribute("data-ws-file", f"{d}/notes.md")
    link.click()
    expect(page.locator(NAME)).to_have_text("notes.md")
    expect(page.locator("#files-viewer-body")).to_contain_text("kept here")
    # A modified click is the browser's: the panel's handler leaves it be
    # (seen from the document, after it, and stopped there).
    left_alone = link.evaluate(
        """a => {
          let seen = null;
          document.addEventListener('click', (e) => {
            seen = !e.defaultPrevented;
            e.preventDefault();
          }, { once: true });
          a.dispatchEvent(new MouseEvent('click', {
            bubbles: true, cancelable: true, ctrlKey: true, metaKey: true,
          }));
          return seen;
        }"""
    )
    assert left_alone is True
