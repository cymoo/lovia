"""The "Edited files" card at the end of a reply (``chat/changed-files.js``):
which paths it lists and in what order, how it grows while the reply works,
how a long list folds, each file's line counts and their sum, Undo, what a
path and "View changes" open, and that a reload draws it again from the
history.

The reply's writes are the assistant's own (a stub model calls
``write_file`` and ``edit_file``), sent from the page's composer so the card
is drawn from the live stream. ``_background_site.py`` says how.
Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from lovia.workspace.local import scratch_dir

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
NAMES = f"{PATHS} .lv-changed-name"
STATS = f"{PATHS} .lv-changed-stat"
ROW_STATS = ".lv-changed-path .lv-changed-stat"  # within one card
MORE = f"{CARD} .lv-changed-more"
VIEW = f"{CARD} .lv-changed-view"
UNDO = f"{CARD} .lv-changed-undo"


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
    expect(card).to_have_attribute("aria-label", "Edited 1 file")
    expect(card).to_have_attribute("role", "group")
    expect(page.locator(f"{CARD} .lv-changed-title")).to_have_text("Edited 1 file")
    expect(page.locator(PATHS)).to_have_count(1)
    gate.set()
    done(page)
    expect(page.locator(f"{CARD} .lv-changed-title")).to_have_text("Edited 2 files")
    # A row is the file's name; its whole path is its tooltip.
    expect(page.locator(NAMES)).to_have_text(["a.md", "b.txt"])
    first = page.locator(PATHS).first
    expect(first).to_have_attribute("title", f"{d}/notes/a.md")
    expect(page.locator(PATHS).nth(1)).to_have_attribute("title", f"{d}/b.txt")
    # Below what the reply said.
    assert page.locator("#transcript .lv-bubble").last.evaluate(
        "b => b.querySelector(':scope > .lv-changed') !== null"
    )

    load(page, page.url)  # drawn again from the history
    expect(page.locator(NAMES)).to_have_text(["a.md", "b.txt"])
    expect(page.locator(f"{CARD} .lv-changed-title")).to_have_text("Edited 2 files")


def test_a_file_outside_the_workspace_lists_and_opens_like_any_other(
    page: Any, site: Site
) -> None:
    # The chat's mode (coding) reads outside the root unasked, so the Files
    # panel does too: the card, the badge and the Changes tab agree on it.
    d = token()
    scratch = scratch_dir(site.ws.resolve())
    assert scratch is not None
    outside = f"{scratch.as_posix()}/{d}-check.mjs"
    ask(page, site, write(outside, "console.log(1)\n"), write(f"{d}/a.txt"))
    done(page)
    expect(page.locator(f"{CARD} .lv-changed-title")).to_have_text("Edited 2 files")
    expect(page.locator(NAMES)).to_have_text([f"{d}-check.mjs", "a.txt"])
    page.click("#files-btn")
    page.click("#files-tab-changes")
    rows = page.locator("#files-list .lv-file-row .lv-file-row-name")
    expect(rows).to_have_text(["a.txt", f"{d}-check.mjs"])  # newest first
    page.locator(PATHS).first.click()
    # An absolute path is named whole (its end in view), as the viewer does.
    expect(page.locator(NAME)).to_have_text(re.compile(rf"/{d}-check\.mjs$"))
    expect(page.locator("#files-viewer-body")).to_contain_text("console.log(1)")


def test_past_six_paths_the_rest_fold_until_asked(page: Any, site: Site) -> None:
    d = token()
    names = [f"f{i}.txt" for i in range(7)]
    ask(page, site, *(write(f"{d}/{n}") for n in names))
    done(page)
    expect(page.locator(NAMES)).to_have_text(names[:5])
    expect(page.locator(MORE)).to_have_text("2 more")
    page.click(MORE)
    expect(page.locator(NAMES)).to_have_text(names)
    expect(page.locator(MORE)).to_have_count(0)
    # The first path it revealed takes the focus the button had.
    expect(page.locator(PATHS).nth(5)).to_be_focused()


def test_six_paths_all_show(page: Any, site: Site) -> None:
    d = token()
    names = [f"f{i}.txt" for i in range(6)]
    ask(page, site, *(write(f"{d}/{n}") for n in names))
    done(page)
    expect(page.locator(NAMES)).to_have_text(names)  # "1 more" would save nothing
    expect(page.locator(MORE)).to_have_count(0)


def test_each_file_has_its_line_counts_and_the_footer_their_sum(
    page: Any, site: Site
) -> None:
    d = token()
    (site.ws / d).mkdir()
    (site.ws / d / "app.py").write_text("a\nb\nc\n")
    (site.ws / d / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0")
    ask(
        page,
        site,
        edit(f"{d}/app.py", "b\nc\n", "B\nC\nD\n"),  # +3 −2
        write(f"{d}/notes.md", "one\ntwo\n"),  # new: +2
        write(f"{d}/logo.png", "not text\0"),  # binary: no counts
    )
    done(page)
    expect(page.locator(NAMES)).to_have_text(["app.py", "notes.md", "logo.png"])
    rows = page.locator(PATHS)
    expect(rows.nth(0).locator(".lv-changed-stat")).to_have_text("+3−2")
    expect(rows.nth(1).locator(".lv-changed-stat")).to_have_text("+2")
    expect(rows.nth(2).locator(".lv-changed-stat")).to_have_count(0)
    expect(page.locator(VIEW)).to_have_text("View changes+5−2")
    page.click(VIEW)
    expect(page.locator("#files-tab-changes")).to_have_attribute(
        "aria-selected", "true"
    )
    rows.first.click()  # a row opens on its change
    expect(page.locator(NAME)).to_have_text("app.py")
    expect(page.locator("#files-viewer-body .lv-diff-line.lv-del")).to_have_text(
        [re.compile("b"), re.compile("c")]
    )

    load(page, page.url)  # the history's card is counted too
    expect(page.locator(STATS)).to_have_text(["+3−2", "+2"])


def test_undo_puts_the_files_back_and_redo_brings_the_edits_again(
    page: Any, site: Site
) -> None:
    d = token()
    (site.ws / d).mkdir()
    (site.ws / d / "a.txt").write_text("one\n")
    ask(
        page,
        site,
        edit(f"{d}/a.txt", "one", "uno"),
        write(f"{d}/new.txt", "made\n"),  # nothing to put back: left alone
    )
    done(page)
    expect(page.locator(STATS)).to_have_text(["+1−1", "+1"])
    page.click(UNDO)
    expect(page.locator(".lv-toast")).to_contain_text(
        "Undid this reply’s changes to a.txt"
    )
    assert (site.ws / d / "a.txt").read_text() == "one\n"
    assert (site.ws / d / "new.txt").exists()
    # Nothing of a.txt is left to undo: its counts and Undo go.
    expect(page.locator(STATS)).to_have_text(["+1"])
    expect(page.locator(UNDO)).to_have_count(0)
    page.locator(".lv-toast").get_by_role("button", name="Redo").click()
    expect(page.locator(STATS)).to_have_text(["+1−1", "+1"])
    assert (site.ws / d / "a.txt").read_text() == "uno\n"
    # The row opens this reply's change; put back from there, the card says
    # so too.
    page.locator(PATHS).first.click()
    bar = page.locator(".lv-files-version-bar")
    bar.get_by_role("button", name="Restore to before").click()
    expect(page.locator(STATS)).to_have_text(["+1"])
    assert (site.ws / d / "a.txt").read_text() == "one\n"


def test_files_of_one_name_show_the_folders_that_tell_them_apart(
    page: Any, site: Site
) -> None:
    d = token()
    ask(page, site, write(f"{d}/client/index.ts"), write(f"{d}/server/index.ts"))
    done(page)
    expect(page.locator(f"{PATHS} .lv-changed-label")).to_have_text(
        ["client/index.ts", "server/index.ts"]
    )
    expect(page.locator(PATHS).first).to_have_accessible_name("client/index.ts +1")


def test_each_card_counts_its_own_reply_and_the_latest_undoes_it(
    page: Any, site: Site
) -> None:
    d = token()
    (site.ws / d).mkdir()
    (site.ws / d / "a.txt").write_text("one\n")
    (site.ws / d / "b.txt").write_text("two\n")
    ask(page, site, edit(f"{d}/a.txt", "one", "uno"))
    done(page)
    cards = page.locator(CARD)
    expect(cards.locator(".lv-changed-undo")).to_have_count(1)
    # A later reply's card takes Undo from it.
    word = f"again-{token()}"
    site.model.scripts[word] = [
        edit(f"{d}/a.txt", "uno", "uno\ndos"),
        edit(f"{d}/b.txt", "two", "dos"),
        Step(text="Again."),
    ]
    page.fill("#prompt", f"Once more ({word})")
    page.click("#send")
    expect(page.locator("#transcript")).to_contain_text("Again.")
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "false")
    expect(cards).to_have_count(2)
    expect(cards.nth(1).locator(".lv-changed-undo")).to_have_count(1)
    expect(cards.nth(0).locator(".lv-changed-undo")).to_have_count(0)
    # Each card counts what its own reply did to a.txt.
    expect(cards.nth(0).locator(ROW_STATS)).to_have_text(["+1−1"])
    expect(cards.nth(1).locator(ROW_STATS)).to_have_text(["+1", "+1−1"])
    expect(cards.nth(1).locator(".lv-changed-view")).to_have_text("View changes+2−1")
    # Its row opens on that reply's change alone.
    cards.nth(1).locator(".lv-changed-path").first.click()
    expect(page.locator(NAME)).to_have_text("a.txt")
    expect(page.locator("#files-viewer-body .lv-diff-line.lv-add")).to_have_text(
        [re.compile("dos")]
    )
    expect(page.locator("#files-viewer-body .lv-diff-line.lv-del")).to_have_count(0)

    load(page, page.url)  # the same from the history
    expect(cards.nth(1).locator(".lv-changed-undo")).to_have_count(1)
    expect(cards.nth(0).locator(ROW_STATS)).to_have_text(["+1−1"])
    expect(cards.nth(1).locator(ROW_STATS)).to_have_text(["+1", "+1−1"])
    expect(cards.nth(0).locator(".lv-changed-undo")).to_have_count(0)
    # Undo takes back the latest reply's changes, not the first's.
    cards.nth(1).locator(".lv-changed-undo").click()
    expect(page.locator(".lv-toast")).to_contain_text(
        "Undid this reply’s changes to 2 files"
    )
    assert (site.ws / d / "a.txt").read_text() == "uno\n"
    assert (site.ws / d / "b.txt").read_text() == "two\n"
    expect(cards.nth(1).locator(ROW_STATS)).to_have_count(0)
    expect(cards.nth(1).locator(".lv-changed-undo")).to_have_count(0)
    expect(cards.nth(0).locator(ROW_STATS)).to_have_text(["+1−1"])


def test_a_later_edit_that_changed_nothing_leaves_the_card_its_undo(
    page: Any, site: Site
) -> None:
    d = token()
    (site.ws / d).mkdir()
    (site.ws / d / "a.txt").write_text("one\n")
    ask(page, site, edit(f"{d}/a.txt", "one", "uno"))
    done(page)
    # The next reply's edit finds no match: it keeps a version, draws no card.
    word = f"miss-{token()}"
    site.model.scripts[word] = [edit(f"{d}/a.txt", "absent", "x"), Step(text="Missed.")]
    page.fill("#prompt", f"Try again ({word})")
    page.click("#send")
    expect(page.locator("#transcript")).to_contain_text("Missed.")
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "false")
    expect(page.locator(CARD)).to_have_count(1)
    expect(page.locator(STATS)).to_have_text(["+1−1"])
    expect(page.locator(UNDO)).to_have_count(1)


EDIT = "Edit & resend"
UNDO_BOX = "#transcript .lv-edit-undo input"


def start_edit(page: Any) -> Any:
    """Open the edit box of the last message: its field."""
    turn = page.locator("#transcript .lv-turn.lv-user").last
    turn.locator(".lv-bubble").hover()
    turn.get_by_role("button", name=EDIT).click()
    return turn.get_by_role("textbox", name=EDIT)


def resend(page: Any, site: Site, field: Any, *steps: Step) -> None:
    """Send the edit; the new reply runs ``steps``, then says "Rewritten."."""
    word = f"edited-{token()}"
    site.model.scripts[word] = [*steps, Step(text="Rewritten.")]
    field.fill(f"Do it this way ({word})")
    field.press("Enter")
    expect(page.locator("#transcript")).to_contain_text("Rewritten.")
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "false")


def test_editing_the_last_message_can_undo_its_replys_files_first(
    page: Any, site: Site
) -> None:
    d = token()
    (site.ws / d).mkdir()
    (site.ws / d / "a.txt").write_text("one\n")
    ask(
        page,
        site,
        edit(f"{d}/a.txt", "one", "uno"),
        write(f"{d}/new.txt", "made\n"),  # made by the reply: nothing to put back
    )
    done(page)
    field = start_edit(page)
    box = page.get_by_role("checkbox", name="Also undo its changes to 1 file")
    expect(box).not_to_be_checked()
    box.check()
    # The new reply finds a.txt as the old one did: put back before it runs.
    resend(
        page,
        site,
        field,
        Step(call=("read_file", {"path": f"{d}/a.txt"})),
        edit(f"{d}/a.txt", "one", "eins"),
    )
    toast = page.locator(".lv-toast")
    expect(toast).to_contain_text("Undid this reply’s changes to a.txt")
    expect(toast.get_by_role("button", name="Redo")).to_be_visible()
    assert (site.ws / d / "a.txt").read_text() == "eins\n"
    assert (site.ws / d / "new.txt").exists()


def test_an_edit_leaves_the_files_unless_asked(page: Any, site: Site) -> None:
    d = token()
    (site.ws / d).mkdir()
    (site.ws / d / "a.txt").write_text("one\n")
    ask(page, site, edit(f"{d}/a.txt", "one", "uno"))
    done(page)
    field = start_edit(page)
    expect(page.locator(UNDO_BOX)).to_have_count(1)
    resend(page, site, field)
    assert (site.ws / d / "a.txt").read_text() == "uno\n"
    expect(page.locator(".lv-toast")).to_have_count(0)


def test_no_undo_is_offered_when_the_reply_changed_nothing_to_put_back(
    page: Any, site: Site
) -> None:
    d = token()
    ask(page, site, write(f"{d}/new.txt", "made\n"))
    done(page)
    expect(page.locator(STATS)).to_have_text(["+1"])  # the card's own count is in
    # The edit box asks for the chat's versions afresh: once they are in.
    with page.expect_response(
        lambda r: "/api/originals?" in r.url and r.request.method == "GET"
    ):
        start_edit(page)
    expect(page.locator(UNDO_BOX)).to_have_count(0)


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
