"""A workspace link in a reply (``[the report](docs/report.md)``) opens the
file in the Files panel; a modified click keeps the link's own href. An image
is drawn as its file is now, whatever the page showed under that name before.

The reply is a stub model's, sent from the page's composer.
``_background_site.py`` says how. Skipped without ``playwright``.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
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


def _draw(path: Path, width: int) -> None:
    """A PNG ``width`` pixels wide: how a test tells two versions apart."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, 1, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\0" * (width + 1)))
        + chunk(b"IEND", b"")
    )


def test_an_image_drawn_again_under_its_name_shows_as_it_is_now(
    page: Any, site: Site
) -> None:
    name = f"chart-{token()}.png"
    asked: list[str] = []
    page.on("request", lambda r: asked.append(r.url) if name in r.url else None)
    load(page, site.url)
    images = page.locator("#transcript .lv-bubble img")
    for turn, width in enumerate((10, 20)):
        _draw(site.ws / name, width)
        word = f"draw-{token()}"
        site.model.scripts[word] = [Step(text=f"![chart]({name})\n\nsaid {word}")]
        page.fill("#prompt", f"Draw it ({word})")
        page.click("#send")
        expect(page.locator("#transcript")).to_contain_text(f"said {word}")
        expect(images.nth(turn)).to_have_js_property("naturalWidth", width)
        # The reply's last render, which has the footer, took the same image.
        expect(page.locator("#transcript .lv-assistant .lv-turn-footer")).to_have_count(
            turn + 1
        )
        assert len(asked) == turn + 1


def test_an_image_opened_again_in_the_panel_shows_as_it_is_now(
    page: Any, site: Site
) -> None:
    name = f"plot-{token()}.png"
    word = f"plot-{token()}"
    site.model.scripts[word] = [Step(text=f"See [the plot]({name}).")]
    load(page, site.url)
    page.fill("#prompt", f"Plot it ({word})")
    page.click("#send")
    link = page.locator("#transcript .lv-bubble a", has_text="the plot")
    for width in (10, 20):  # written by no file tool, as a script's output is
        _draw(site.ws / name, width)
        link.click()
        image = page.locator("#files-viewer-body img")
        expect(image).to_have_js_property("naturalWidth", width)
        page.click("#files-viewer-back")
