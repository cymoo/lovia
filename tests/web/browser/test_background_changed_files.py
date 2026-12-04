"""The "Files changed" card at the end of a reply (``files/changed-files.js``):
which paths it lists and in what order, how it grows while the reply works,
how a long list folds, what a path opens, and that a reload draws it again
from the history.

The reply's writes are the assistant's own (a stub model calls
``write_file`` and ``edit_file``), sent from the page's composer so the card
is drawn from the live stream. ``_background_site.py`` says how.
Skipped without ``playwright``.
"""

from __future__ import annotations

import re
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

CARD = "#transcript .lv-bubble > .lv-changed"
PATHS = f"{CARD} .lv-changed-path"
MORE = f"{CARD} .lv-changed-more"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with serving_site(tmp_path_factory) as served:
        yield served


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        yield fresh
    site.model.let_go()


def write(path: str, content: str = "x\n") -> Step:
    return Step(call=("write_file", {"path": path, "content": content}))


def edit(path: str, old: str, new: str) -> Step:
    return Step(call=("edit_file", {"path": path, "old": old, "new": new}))


def ask(page: Any, site: Site, *steps: Step) -> None:
    """Send a message from the composer of a new chat; the reply runs ``steps``."""
    word = f"write-{token()}"
    site.model.scripts[word] = [*steps, Step(text="Wrote them.")]
    load(page, site.url)
    page.fill("#prompt", f"Please write ({word})")
    page.click("#send")


def done(page: Any) -> None:
    expect(page.locator("#transcript")).to_contain_text("Wrote them.")
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "false")


def test_a_reply_lists_each_file_it_changed_once_in_first_touch_order(
    page: Any, site: Site
) -> None:
    d = token()
    (site.ws / d).mkdir()
    (site.ws / d / "kept.txt").write_text("same\n")
    gate = site.model.gate()
    last = write(f"{d}/b.txt")
    last.gate = gate
    ask(
        page,
        site,
        write(f"{d}/notes/a.md", "one\n"),
        edit(f"{d}/notes/a.md", "one", "two"),
        # Calls that return but change nothing.
        edit(f"{d}/kept.txt", "absent", "three"),
        edit(f"{d}/kept.txt", "same", "same"),
        last,
        write(f"{d}/notes/a.md", "again\n"),  # listed already
    )
    card = page.locator(CARD)
    # The card comes with the first write, while the reply still works.
    expect(card).to_have_attribute("aria-label", "Files changed: 1")
    expect(card).to_have_attribute("role", "group")
    expect(page.locator(f"{CARD} .lv-changed-title")).to_have_text("Files changed: 1")
    expect(page.locator(PATHS)).to_have_count(1)
    gate.set()
    done(page)
    expect(page.locator(f"{CARD} .lv-changed-title")).to_have_text("Files changed: 2")
    expect(page.locator(PATHS)).to_have_text([f"{d}/notes/a.md", f"{d}/b.txt"])
    first = page.locator(PATHS).first
    expect(first).to_have_attribute("title", f"{d}/notes/a.md")
    expect(first.locator(".lv-changed-dir")).to_have_text(f"{d}/notes/")
    expect(first.locator(".lv-changed-name")).to_have_text("a.md")
    # Below what the reply said.
    assert page.locator("#transcript .lv-bubble").last.evaluate(
        "b => b.querySelector(':scope > .lv-changed') !== null"
    )

    load(page, page.url)  # drawn again from the history
    expect(page.locator(PATHS)).to_have_text([f"{d}/notes/a.md", f"{d}/b.txt"])
    expect(page.locator(f"{CARD} .lv-changed-title")).to_have_text("Files changed: 2")


def test_past_six_paths_the_rest_fold_until_asked(page: Any, site: Site) -> None:
    d = token()
    names = [f"{d}/f{i}.txt" for i in range(7)]
    ask(page, site, *(write(n) for n in names))
    done(page)
    expect(page.locator(PATHS)).to_have_text(names[:5])
    expect(page.locator(MORE)).to_have_text("2 more")
    page.click(MORE)
    expect(page.locator(PATHS)).to_have_text(names)
    expect(page.locator(MORE)).to_have_count(0)
    # The first path it revealed takes the focus the button had.
    expect(page.locator(PATHS).nth(5)).to_be_focused()


def test_six_paths_all_show(page: Any, site: Site) -> None:
    d = token()
    names = [f"{d}/f{i}.txt" for i in range(6)]
    ask(page, site, *(write(n) for n in names))
    done(page)
    expect(page.locator(PATHS)).to_have_text(names)  # "1 more" would save nothing
    expect(page.locator(MORE)).to_have_count(0)


def test_a_path_opens_its_file_on_a_file_tab(page: Any, site: Site) -> None:
    d = token()
    ask(page, site, write(f"{d}/hello.md", "# Hello\n"))
    done(page)
    page.click("#files-btn")
    page.click("#files-tab-background")  # the file must not open beside the tasks
    page.locator(PATHS).click()
    expect(page.locator("#files-tab-background")).not_to_have_class(
        re.compile(r"\blv-active\b")
    )
    expect(page.locator(NAME)).to_have_text("hello.md")
    expect(page.locator("#files-viewer-body")).to_contain_text("Hello")
