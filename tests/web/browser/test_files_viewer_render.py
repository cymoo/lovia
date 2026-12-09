"""The Files viewer's renderers in a real browser, pinned before the viewer's
rewrite (#638): Markdown rich or as its source, with its links and images;
an image, an SVG, a PDF, a binary; CSV and TSV as a sortable table; code
highlighted; a long file in pages; line wrap; the reader; Copy, Attach and
Download in the header.

A real ``lovia web`` with Chromium; ``_files_viewer_site.py`` says what the
folders hold. Asserts only what a user sees. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._files_viewer_site import (
    BODY,
    CHAT,
    DOC,
    HIDDEN,
    LONG,
    NAME,
    NEW,
    OLD,
    OTHER,
    Site,
    expect_clipboard,
    fresh_page,
    header_action,
    open_chat,
    open_file,
    row,
    serving_site,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
)

pytestmark = pytest.mark.browser

RICH = f"{BODY} .lv-turn .lv-body"  # Markdown drawn as the chat draws it
LIGHTBOX = "dialog.lv-lightbox"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with fresh_page(browser, site) as fresh:
        yield fresh


# ---- Markdown ----------------------------------------------------------------------


def test_markdown_shows_rich_and_its_source_on_demand(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "doc.md")
    expect(page.locator(f"{RICH} h1")).to_have_text("Title")
    code = page.locator(f"{RICH} pre code")
    expect(code.locator(".hljs-keyword").first).to_have_text("def")  # highlighted
    expect(page.locator(f"{RICH} .lv-btn-copy-code")).to_be_visible()  # as in the chat
    expect(page.locator("#files-wrap-toggle")).to_have_class(re.compile(HIDDEN))
    header_action(page, "#files-md-toggle", "Show source")
    expect(page.locator(f"{BODY} h1")).to_have_count(0)
    expect(page.locator(f"{BODY} > pre > code")).to_have_text(DOC)
    expect(page.locator("#files-wrap-toggle")).not_to_have_class(re.compile(HIDDEN))
    header_action(page, "#files-md-toggle", "Show rendered")
    expect(page.locator(f"{RICH} h1")).to_have_text("Title")


def test_a_link_to_an_image_opens_it_in_the_viewer(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "doc.md")
    page.locator(RICH).get_by_role("link", name="the picture").click()
    expect(page.locator(NAME)).to_have_text("pic.png")
    expect(page.locator(f"{BODY} img.lv-files-img")).to_have_attribute("alt", "pic.png")


def test_a_relative_link_opens_its_file_in_the_viewer(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "doc.md")
    page.locator(RICH).get_by_role("link", name="the guide").click()
    expect(page.locator(NAME)).to_have_text("guide.md")
    expect(page.locator(f"{RICH} h1")).to_have_text("Guide")
    # Against the file's own folder: ../doc.md is the root's.
    page.locator(RICH).get_by_role("link", name="the doc").click()
    expect(page.locator(NAME)).to_have_text("doc.md")
    expect(page.locator(f"{RICH} h1")).to_have_text("Title")


def test_a_link_missing_beside_its_file_reads_from_the_root(
    page: Any, site: Site
) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "docs/link.md")
    page.locator(RICH).get_by_role("link", name="the readme").click()
    expect(page.locator(NAME)).to_have_text("README.md")
    expect(page.locator(RICH)).to_contain_text("root readme")
    expect(page.locator("#files-viewer-name")).to_have_attribute("title", "README.md")


def test_a_web_link_opens_a_tab_of_its_own_and_an_anchor_stays(
    page: Any, site: Site
) -> None:
    page.context.route(
        "https://example.com/**",
        lambda route: route.fulfill(body="elsewhere", content_type="text/plain"),
    )
    open_chat(page, site, OTHER)
    open_file(page, "doc.md")
    with page.context.expect_page() as opened:
        page.locator(RICH).get_by_role("link", name="the site").click()
    opened.value.wait_for_url("https://example.com/page")
    page.locator(RICH).get_by_role("link", name="a section").click()
    assert page.url.startswith(site.url) and "#" not in page.url
    expect(page.locator(NAME)).to_have_text("doc.md")
    expect(page.locator(f"{RICH} h1")).to_have_text("Title")


def test_a_closed_lightbox_gives_the_keyboard_back_to_its_image(
    page: Any, site: Site
) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "doc.md")
    image = page.locator(f"{RICH} img")
    image.click()
    expect(page.locator(LIGHTBOX)).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator(LIGHTBOX)).to_have_count(0)
    expect(image).to_be_focused()


ANCHORS = (
    "# Title\n\n[to the end](#the-end)\n\n"
    + "filler\n\n" * 120
    + "## The end\n\n[back up](#title)\n"
)


def test_an_anchor_scrolls_to_its_heading_in_the_viewer_and_the_reader(
    page: Any, site: Site
) -> None:
    (site.ws / "anchors.md").write_text(ANCHORS)
    try:
        open_chat(page, site, OTHER)
        open_file(page, "anchors.md")
        page.locator(RICH).get_by_role("link", name="to the end").click()
        expect(page.locator(f"{RICH} h2")).to_be_in_viewport()
        page.locator(RICH).get_by_role("link", name="back up").click()
        expect(page.locator(f"{RICH} h1")).to_be_in_viewport()  # #title: no id kept
        header_action(page, "#files-fullscreen", "Expand view")
        reader = page.locator("#file-modal-body")
        reader.get_by_role("link", name="to the end").click()
        expect(reader.locator("h2")).to_be_in_viewport()
        assert "#" not in page.url
    finally:
        (site.ws / "anchors.md").unlink()


def test_an_image_opens_large_and_escape_closes_only_that(
    page: Any, site: Site
) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "doc.md")
    page.locator(f"{RICH} img").click()  # one inside the document
    lightbox = page.locator(LIGHTBOX)
    expect(lightbox).to_be_visible()
    # An embedded image downloads itself.
    href = lightbox.locator("a[download]").get_attribute("href") or ""
    assert "pic.png" in href
    page.keyboard.press("Escape")
    expect(lightbox).to_have_count(0)
    expect(page.locator(NAME)).to_have_text("doc.md")  # the viewer stays
    open_file(page, "pic.png")  # the file itself
    img = page.locator(f"{BODY} img.lv-files-img")
    expect(img).to_have_attribute("alt", "pic.png")
    expect(page.locator("#files-copy")).to_have_class(re.compile(HIDDEN))
    img.click()
    expect(lightbox).to_be_visible()
    href = lightbox.locator("a[download]").get_attribute("href") or ""
    assert "path=pic.png" in href and "download=" in href  # the file's own download
    page.keyboard.press("Escape")
    expect(lightbox).to_have_count(0)
    expect(page.locator(NAME)).to_have_text("pic.png")


# ---- Other kinds ---------------------------------------------------------------------


def test_a_pdf_shows_in_the_browsers_own_viewer(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "doc.pdf")
    embed = page.locator(f"{BODY} embed.lv-files-frame")
    expect(embed).to_have_attribute("type", "application/pdf")
    expect(embed).to_have_attribute(
        "src", re.compile(r"/api/workspace/raw\?.*doc\.pdf")
    )
    expect(page.locator("#files-copy")).to_have_class(re.compile(HIDDEN))


def test_a_binary_file_offers_its_download_instead(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "blob.bin")
    note = page.locator(f"{BODY} .lv-files-note")
    expect(note).to_contain_text("Binary file — no preview.")
    link = note.get_by_role("link", name="Download")
    expect(link).to_have_attribute("href", re.compile(r"path=blob\.bin.*download="))
    for off in ("#files-copy", "#files-wrap-toggle", "#files-md-toggle"):
        expect(page.locator(off)).to_have_class(re.compile(HIDDEN))


def test_a_binary_files_download_link_downloads(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "blob.bin")
    with page.expect_download() as got:
        page.locator(f"{BODY} .lv-files-note").get_by_role("link").click()
    assert got.value.suggested_filename == "blob.bin"
    expect(page.locator(NAME)).to_have_text("blob.bin")


def test_code_is_highlighted_by_its_extension(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "code.py")
    code = page.locator(f"{BODY} > pre > code")
    expect(code).to_have_class(re.compile(r"\blanguage-py\b"))
    expect(code.locator(".hljs-keyword").first).to_have_text("def")
    expect(code).to_have_text("def f():\n    return 1\n")


# ---- Tables ------------------------------------------------------------------------


def column(page: Any, n: int) -> Any:
    return page.locator(f"{BODY} table.lv-files-csv tbody td:nth-child({n})")


def test_a_csv_is_a_table_whose_headers_sort_it(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "table.csv")
    heads = page.locator(f"{BODY} table.lv-files-csv th")
    expect(heads).to_have_text(["name", "n"])
    expect(column(page, 1)).to_have_text(["b", "a", "c"])  # the file's own order
    expect(heads.nth(1)).to_have_class(re.compile(r"\blv-num\b"))  # numbers: right
    expect(page.locator("#files-wrap-toggle")).to_have_class(re.compile(HIDDEN))
    sort_n = heads.nth(1).get_by_role("button")
    expect(sort_n).to_have_attribute("title", "Sort by n")
    sort_n.click()
    expect(column(page, 2)).to_have_text(["9", "10", "100"])  # by value, not text
    expect(heads.nth(1)).to_have_attribute("aria-sort", "ascending")
    sort_n.click()
    expect(column(page, 2)).to_have_text(["100", "10", "9"])
    expect(heads.nth(1)).to_have_attribute("aria-sort", "descending")
    sort_n.click()
    expect(column(page, 1)).to_have_text(["b", "a", "c"])
    expect(heads.nth(1)).not_to_have_attribute("aria-sort", re.compile(""))
    heads.nth(0).get_by_role("button").click()
    expect(column(page, 1)).to_have_text(["a", "b", "c"])
    expect(heads.nth(0)).to_have_attribute("aria-sort", "ascending")
    expect(heads.nth(1)).not_to_have_attribute("aria-sort", re.compile(""))


def test_a_tsv_is_a_table_and_a_csv_of_one_line_is_text(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "tabs.tsv")
    expect(page.locator(f"{BODY} table.lv-files-csv th")).to_have_text(["x", "y"])
    open_file(page, "one.csv")  # no rows under the header: not table-shaped
    expect(page.locator(f"{BODY} table")).to_have_count(0)
    expect(page.locator(f"{BODY} > pre > code")).to_have_text("only,a,header\n")
    expect(page.locator("#files-wrap-toggle")).not_to_have_class(re.compile(HIDDEN))


def test_a_csv_longer_than_a_page_shows_as_text(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "long.csv")
    expect(page.locator(f"{BODY} > pre > code")).to_contain_text("498\n")
    expect(page.locator(f"{BODY} table")).to_have_count(0)
    expect(page.get_by_role("button", name="Load more")).to_be_visible()


# ---- A long file -------------------------------------------------------------------


def test_a_long_file_shows_a_page_and_load_more_adds_the_rest(
    page: Any, site: Site
) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "long.txt")
    code = page.locator(f"{BODY} > pre > code")
    expect(code).to_contain_text("line 500\n")
    expect(code).not_to_contain_text("line 501")
    note = page.locator(f"{BODY} .lv-files-note")
    expect(note).to_contain_text("Showing lines 1–500 of 600.")
    note.get_by_role("button", name="Load more").click()
    expect(code).to_have_text(LONG)
    expect(note).to_have_count(0)


def test_a_failed_load_more_says_so_and_keeps_the_page(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "long.txt")
    expect(page.locator(f"{BODY} > pre > code")).to_contain_text("line 500\n")
    page.route(
        "**/api/workspace/file?*start=*",
        lambda route: route.fulfill(status=500, json={"detail": "disk gone"}),
    )
    page.get_by_role("button", name="Load more").click()
    expect(page.locator(".lv-toast")).to_contain_text("disk gone")
    expect(page.locator(f"{BODY} > pre > code")).not_to_contain_text("line 501")
    expect(page.get_by_role("button", name="Load more")).to_be_visible()


# ---- Line wrap -----------------------------------------------------------------------


def test_line_wrap_is_kept_for_every_file_and_across_a_reload(
    page: Any, site: Site
) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "plain.txt")
    body = page.locator(BODY)
    expect(body).not_to_have_class(re.compile(r"\blv-nowrap\b"))
    header_action(page, "#files-wrap-toggle", "Wrap long lines")
    expect(body).to_have_class(re.compile(r"\blv-nowrap\b"))
    open_file(page, "code.py")
    expect(body).to_have_class(re.compile(r"\blv-nowrap\b"))
    load(page, f"{site.url}?session={OTHER}")
    expect(page.locator(NAME)).to_have_text("code.py")  # the reload brings it back
    expect(page.locator(f"{BODY} > pre > code")).to_contain_text("return 1")
    expect(body).to_have_class(re.compile(r"\blv-nowrap\b"))
    header_action(page, "#files-wrap-toggle", "Wrap long lines")
    expect(body).not_to_have_class(re.compile(r"\blv-nowrap\b"))


# ---- The reader ----------------------------------------------------------------------

READER = "#file-modal-body"


def test_the_reader_sorts_the_table_and_the_panel_with_it(
    page: Any, site: Site
) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "table.csv")
    expect(column(page, 1)).to_have_text(["b", "a", "c"])
    header_action(page, "#files-fullscreen", "Expand view")
    expect(page.locator("#file-modal-name")).to_have_text("table.csv")
    in_reader = page.locator(f"{READER} table.lv-files-csv tbody td:nth-child(1)")
    expect(in_reader).to_have_text(["b", "a", "c"])
    page.locator(f"{READER} th").nth(0).get_by_role("button").click()
    expect(in_reader).to_have_text(["a", "b", "c"])
    page.keyboard.press("Escape")
    expect(page.locator("#file-modal")).not_to_have_attribute("open", "")
    expect(column(page, 1)).to_have_text(["a", "b", "c"])  # sorted under it too


def test_a_sort_in_the_reader_keeps_the_keyboard_on_its_header(
    page: Any, site: Site
) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "table.csv")
    header_action(page, "#files-fullscreen", "Expand view")
    in_reader = page.locator(f"{READER} table.lv-files-csv tbody td:nth-child(1)")
    page.locator(f"{READER} th").nth(0).get_by_role("button").focus()
    page.keyboard.press("Enter")
    expect(in_reader).to_have_text(["a", "b", "c"])
    expect(page.locator(f"{READER} th").nth(0).get_by_role("button")).to_be_focused()
    page.keyboard.press("Enter")  # and it sorts on
    expect(in_reader).to_have_text(["c", "b", "a"])


def test_the_reader_loads_more_and_follows_a_link(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "long.txt")
    expect(page.locator(f"{BODY} > pre > code")).to_contain_text("line 500\n")
    header_action(page, "#files-fullscreen", "Expand view")
    reader = page.locator(READER)
    expect(reader).to_contain_text("line 500")
    reader.get_by_role("button", name="Load more").click()
    expect(reader).to_contain_text("line 600")
    expect(page.locator(f"{BODY} > pre > code")).to_have_text(LONG)
    page.keyboard.press("Escape")
    open_file(page, "doc.md")
    header_action(page, "#files-fullscreen", "Expand view")
    reader.get_by_role("link", name="the guide").click()
    expect(reader.locator("h1")).to_have_text("Guide")  # the reader keeps reading
    expect(page.locator(NAME)).to_have_text("guide.md")


# ---- The header's actions ---------------------------------------------------------------


def test_copy_copies_what_is_on_screen(page: Any, site: Site) -> None:
    open_chat(page, site, CHAT, "changes")
    row(page, "notes.md").click()  # from Changes: its change
    expect(page.locator(f"{BODY} .lv-diff-line.lv-add")).to_contain_text("new line")
    header_action(page, "#files-copy", "Copy content")
    expect(page.locator(".lv-toast")).to_contain_text("Content copied")
    expect_clipboard_holding(
        page, ["@@ -1,3 +1,3 @@", "-old line\n+new line"]
    )  # the diff's text
    header_action(page, "#files-diff-toggle", "Show the whole file")
    expect(page.locator(f"{BODY} .lv-diff-line")).to_have_count(0)
    header_action(page, "#files-copy", "Copy content")
    expect_clipboard(page, NEW)
    page.click(".lv-files-history")
    page.locator(".lv-popup-menu").get_by_text("Original version").click()
    expect(page.locator(BODY)).to_contain_text("old line")
    header_action(page, "#files-copy", "Copy content")
    expect_clipboard(page, OLD)


def expect_clipboard_holding(page: Any, parts: list[str]) -> None:
    """The clipboard comes to hold every one of ``parts``."""
    poll = """parts => {
        navigator.clipboard.readText().then((t) => { window.__clip = t; });
        return typeof window.__clip === 'string' && parts.every((p) => window.__clip.includes(p));
    }"""
    try:
        page.wait_for_function(poll, arg=parts)
    except Exception:  # noqa: BLE001 — say what it holds instead
        held = page.evaluate("() => navigator.clipboard.readText()")
        assert all(p in held for p in parts), held
        raise


def test_attach_puts_the_open_file_on_the_message(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "plain.txt")
    header_action(page, "#files-attach", "Attach to chat")
    expect(page.locator("#attach-tray")).to_contain_text("plain.txt")


def test_download_is_the_file_on_screen(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "plain.txt")
    download = page.locator("#files-download")
    expect(download).to_have_attribute(
        "href", re.compile(r"path=plain\.txt.*download=")
    )
    open_file(page, "code.py")
    expect(download).to_have_attribute("href", re.compile(r"path=code\.py.*download="))
