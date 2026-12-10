"""What a reply's code blocks and a sent image carry: each code block its
language and a Copy button that copies the code alone; a mermaid source
none; an attached image's thumbnail opens a lightbox that downloads the
original and closes on its button or the backdrop, leaving nothing behind.

What other files already pin is not repeated here: the Copy button in the
Files panel's Markdown preview, Esc closing the lightbox and its download
link there (``test_files_viewer_render.py``), the composer tray's thumbnail
opening it (``test_chat_widgets_attachments.py``).

``lovia web`` on a model stub in this process (``_chat_widgets_site.py``).
Skipped without ``playwright``.
"""

from __future__ import annotations

import base64
import re
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import (
    Model,
    Site,
    Step,
    config,
    fresh_model,  # noqa: F401  (a fixture)
    idle,
    model,  # noqa: F401  (a fixture)
    open_app,
    send,
    serving_site,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
REPLY = "#transcript .lv-turn.lv-assistant .lv-body"
LIGHTBOX = "dialog.lv-lightbox"
COPIED = re.compile(r"\blv-copied\b")
# A 1x1 PNG.
DOT = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
PICTURE = {"name": "dot.png", "mimeType": "image/png", "buffer": DOT}
CODE = "def hello():\n    return 'hi'"
# No language named, though highlight.js would guess one: stays plain.
GUESSED = "function add(a, b) {\n  return a + b;\n}"
ANSWER = (
    "Here:\n\n"
    f"```python\n{CODE}\n\n\n```\n\n"
    f"```\n{GUESSED}\n```\n\n"
    "```mermaid\nthis is not a diagram at all\n```\n"
)


@pytest.fixture(scope="module")
def site(
    tmp_path_factory: pytest.TempPathFactory,
    model: Model,  # noqa: F811  (the fixture)
) -> Iterator[Site]:
    with serving_site(tmp_path_factory.mktemp("ui-chrome"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.context.grant_permissions(["clipboard-read", "clipboard-write"])
        yield fresh
        fresh.request.delete(f"{site.url}api/sessions")


def clipboard(page: Any) -> str:
    return str(page.evaluate("() => navigator.clipboard.readText()"))


def test_a_code_block_names_its_language_and_copies_its_code(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (the fixture)
) -> None:
    model.steps = [Step(text=ANSWER)]
    open_app(page, site.url)
    page.evaluate("() => navigator.clipboard.writeText('before')")
    send(page, "Show me")
    idle(page)
    blocks = page.locator(f"{REPLY} pre")
    expect(blocks).to_have_count(3)
    python, plain, mermaid = blocks.nth(0), blocks.nth(1), blocks.nth(2)
    expect(python.locator(".lv-code-lang")).to_have_text("python")
    # An icon: its words are the tooltip and the name, never shown text.
    copy = python.get_by_role("button", name="Copy", exact=True)
    expect(copy).to_have_attribute("title", "Copy")
    expect(copy).to_have_text("")
    expect(plain.get_by_role("button", name="Copy")).to_have_count(1)
    # Named, it is highlighted; unnamed, it stays plain text, unlabelled —
    # highlight.js would guess a language for it (JavaScript), often wrongly.
    expect(python.locator(".hljs-keyword").first).to_have_text("def")
    expect(plain.locator("code")).not_to_have_class(re.compile(r"\b(hljs|language-)"))
    expect(plain.locator("code [class^='hljs-']")).to_have_count(0)
    expect(plain.locator(".lv-code-lang")).to_have_count(0)
    # With no label there is no header row: the code starts by the Copy icon,
    # beside it, never under it.
    gap = plain.evaluate(
        """pre => {
          const code = pre.querySelector('code').getBoundingClientRect();
          const icon = pre.querySelector('.lv-btn-copy-code').getBoundingClientRect();
          return { above: code.top - icon.top, clear: icon.left - code.right };
        }"""
    )
    assert gap["above"] < 8 and gap["clear"] >= 0, gap
    # A mermaid source is a diagram (here one that does not parse, so its
    # source stays on the page): no language, no Copy.
    expect(mermaid).to_contain_text("this is not a diagram at all")
    expect(mermaid.locator(".lv-code-lang")).to_have_count(0)
    expect(mermaid.get_by_role("button")).to_have_count(0)
    button = python.locator("button.lv-btn-copy-code")
    button.click()
    expect(button).to_have_class(COPIED)
    expect(button).to_have_attribute("aria-label", "Copied!")
    # The code alone, its trailing blank lines dropped; not the label.
    assert clipboard(page) == CODE
    # And back, a moment later.
    expect(button).not_to_have_class(COPIED)
    expect(button).to_have_attribute("aria-label", "Copy")
    plain.get_by_role("button", name="Copy").click()
    page.wait_for_function(
        "(want) => navigator.clipboard.readText().then((t) => t === want)",
        arg=GUESSED,
    )


def test_a_sent_images_thumbnail_opens_the_lightbox(page: Any, site: Site) -> None:
    open_app(page, site.url)
    with page.expect_file_chooser() as chooser:
        page.click("#attach")
    chooser.value.set_files([PICTURE])
    expect(page.locator("#attach-tray .lv-attach-chip")).not_to_have_class(
        re.compile(r"\blv-uploading\b")
    )
    send(page, "Look")
    idle(page)
    thumb = page.locator("#transcript .lv-turn.lv-user .lv-msg-attachments a:has(img)")
    expect(thumb).to_have_count(1)
    thumb.click()
    box = page.locator(f"{LIGHTBOX}[open]")
    expect(box).to_be_visible()
    image = box.locator("img")
    expect(image).to_have_attribute("src", re.compile(r"dot\.png"))
    expect(image).to_have_attribute("alt", "dot.png")
    download = box.get_by_role("link", name="Download original")
    expect(download).to_have_attribute("download", "")
    expect(download).to_have_attribute("href", re.compile(r"dot\.png"))
    box.get_by_role("button", name="Close").click()
    expect(page.locator(LIGHTBOX)).to_have_count(0)  # closed, and gone
    thumb.click()
    expect(box).to_be_visible()
    page.mouse.click(5, 5)  # the backdrop
    expect(page.locator(LIGHTBOX)).to_have_count(0)
