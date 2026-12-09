"""The Files viewer in a real browser: what its header shows for the file on
screen, and that an answer arriving late is not drawn over what took its place.

These drive a real ``lovia web`` (no model is ever called) with Chromium, and
assert only what a user sees, so they hold across a rewrite of the viewer's
code. Skipped without ``playwright`` (``_harness.py`` says what runs where).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator

# 32 hex, as the page mints them: any other id keeps no versions.
CHAT, OTHER, REPO_CHAT = "a" * 32, "b" * 32, "c" * 32
OLD, NEW = "# Notes\n\nold line\n", "# Notes\n\nnew line\n"


def seed(home: str, ws: str, repo: str) -> None:
    """Two chats on ``ws`` (one with a version of ``notes.md``) and one on the
    git repository ``repo``. Runs under the server's interpreter."""
    import asyncio

    from lovia.transcript import AssistantTextEntry, InputEntry
    from lovia.web.originals import Originals, Version, originals_root
    from lovia.web.store import ChatStore

    async def write() -> None:
        store = ChatStore.sqlite(str(Path(home) / "lovia.db"))
        for sid, root in ((CHAT, ws), (OTHER, ws), (REPO_CHAT, repo)):
            entries = [
                InputEntry(role="user", content=f"Edit the notes ({sid})"),
                AssistantTextEntry(content="Done."),
            ]
            await store.session.append(sid, entries, run_id=f"run-{sid}")
            await store.upsert(sid, agent="lovia", title=sid, workspace_root=root)
        root = originals_root(store)
        assert root is not None
        added = await Originals(root).add(
            CHAT,
            Path(ws).resolve().as_posix(),
            "notes.md",
            Version(turn=f"run-{CHAT}:0", label="Edit the notes"),
            OLD.encode(),
        )
        assert added is not None

    asyncio.run(write())


if __name__ == "__main__":  # the seeding half, under the server's interpreter
    seed(*sys.argv[2:5])
    sys.exit(0)


import pytest  # noqa: E402  (not needed by the seeding half)

from ._harness import (  # noqa: E402
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
    more_action,
    new_page,
    server_python,
    serving,
)

pytestmark = pytest.mark.browser


def _git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(repo), *ident, *args], check=True)


class Site:
    def __init__(self, url: str, ws: Path, repo: Path) -> None:
        self.url, self.ws, self.repo = url, ws, repo


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    root = tmp_path_factory.mktemp("files-viewer")
    home, ws, repo = root / "home", root / "ws", root / "repo"
    for d in (home, ws, repo):
        d.mkdir()
    (ws / "notes.md").write_text(NEW)
    (ws / "plain.txt").write_text("plain text\n")
    (ws / "table.csv").write_text("a,b\n1,2\n")
    (ws / "shape.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>'
    )
    (ws / "page.html").write_text("<!doctype html><p>a page</p>")
    (repo / "app.py").write_text("x = 1\n")
    (repo / "gone.txt").write_text("was here\n")
    (repo / "other.txt").write_text("the other file\n")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "first")
    (repo / "app.py").write_text("x = 2\n")
    (repo / "gone.txt").unlink()
    # The model is never called: no test sends a message.
    model = {
        "id": "stub",
        "name": "stub",
        "model": "stub",
        "flavor": "openai",
        "base_url": "http://127.0.0.1:9/v1",
        "api_key": "x",
        "context_window": 128000,
        "vision": "off",
    }
    config = {
        "version": 3,
        "models": [model],
        "roles": {"chat": "stub", "aux": "stub"},
        "skills": {"dirs": []},
    }
    (home / "config.json").write_text(json.dumps(config))
    subprocess.run(
        [server_python(), __file__, "--seed", str(home), str(ws), str(repo)],
        check=True,
    )

    def command(port: int) -> list[str]:
        return ["-m", "lovia.web", "--port", str(port), "--home", str(home), str(ws)]

    with serving(command, root) as url:
        yield Site(url, ws, repo)


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    """A fresh page per test, with ``notes.md`` back to its edited content."""
    (site.ws / "notes.md").write_text(NEW)
    with new_page(browser) as fresh:
        yield fresh


def open_chat(page: Any, site: Site, chat: str) -> None:
    load(page, f"{site.url}?session={chat}")
    if page.get_attribute("#files-btn", "aria-expanded") != "true":
        page.click("#files-btn")  # the panel stays open across loads
    page.click("#files-tab-browse")


def open_file(page: Any, name: str) -> None:
    if page.locator("#files-viewer-back").is_visible():
        page.click("#files-viewer-back")  # the open file covers the list
    page.click(f'#files-list .lv-file-row[data-path="{name}"]')
    expect(page.locator("#files-viewer-name")).to_have_text(name)


UNDO, HISTORY, BAR = ".lv-files-undo", ".lv-files-history", ".lv-files-version-bar"
TOGGLE = "#files-diff-toggle"


def test_undo_and_history_show_only_for_a_file_with_versions(
    page: Any, site: Site
) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    expect(page.locator(UNDO)).to_be_visible()
    expect(page.locator(HISTORY)).to_be_visible()
    open_file(page, "plain.txt")
    expect(page.locator("#files-viewer-body")).to_contain_text("plain text")
    expect(page.locator(UNDO)).to_be_hidden()
    expect(page.locator(HISTORY)).to_be_hidden()


def test_undo_puts_the_file_back_and_leaves(page: Any, site: Site) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    page.click(UNDO)
    expect(page.locator("#files-viewer-body")).to_contain_text("old line")
    expect(page.locator(UNDO)).to_be_hidden()
    assert (site.ws / "notes.md").read_text() == OLD


def test_another_chat_has_no_history_of_this_one(page: Any, site: Site) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    expect(page.locator(HISTORY)).to_be_visible()
    page.evaluate("id => window.lovia.openChat(id)", OTHER)
    expect(page.locator(HISTORY)).to_be_hidden()
    expect(page.locator(UNDO)).to_be_hidden()


def test_a_late_version_list_does_not_fill_the_next_chat(page: Any, site: Site) -> None:
    open_chat(page, site, CHAT)
    release = held(page, f"**/api/originals?session_id={CHAT}*")
    with page.expect_request("**/api/originals?*"):  # the file's versions, held
        page.click('#files-list .lv-file-row[data-path="notes.md"]')
    page.evaluate("id => window.lovia.openChat(id)", OTHER)
    release()
    expect(page.locator("#files-viewer-body")).to_contain_text("new line")
    expect(page.locator(HISTORY)).to_be_hidden()
    expect(page.locator(UNDO)).to_be_hidden()


def test_picking_a_version_shows_it_under_a_bar(page: Any, site: Site) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    page.click(HISTORY)
    page.locator(".lv-popup-menu [role^=menuitem]").last.click()
    expect(page.locator(BAR)).to_be_visible()
    expect(page.locator("#files-viewer-body")).to_contain_text("old line")
    page.click(HISTORY)
    page.locator(".lv-popup-menu [role^=menuitem]").first.click()  # "Now"
    expect(page.locator(BAR)).to_be_hidden()
    expect(page.locator("#files-viewer-body")).to_contain_text("new line")
    assert (site.ws / "notes.md").read_text() == NEW  # looking changes nothing


def test_a_file_git_sees_changed_has_a_diff_toggle_and_others_none(
    page: Any, site: Site
) -> None:
    open_chat(page, site, REPO_CHAT)
    open_file(page, "app.py")  # from the tree: the file, its diff one press away
    expect(page.locator(TOGGLE)).to_have_count(1)  # the switch: in "⋯"
    expect(page.locator(TOGGLE)).to_be_hidden()
    expect(page.locator(".lv-files-viewer-base")).to_be_visible()
    expect(page.locator("#files-viewer-body")).to_contain_text("x = 2")
    expect(page.locator("#files-viewer-body")).not_to_contain_text("x = 1")
    more_action(page, "Show changes")
    expect(page.locator("#files-viewer-body")).to_contain_text("x = 1")  # removed
    expect(page.locator(TOGGLE)).to_have_attribute("aria-pressed", "true")
    expect(page.locator(UNDO)).to_be_hidden()  # git's file: no versions kept
    open_file(page, "other.txt")
    expect(page.locator("#files-viewer-body")).to_contain_text("the other file")
    expect(page.locator(TOGGLE)).to_have_count(0)


def test_a_late_diff_is_not_drawn_over_the_next_file(page: Any, site: Site) -> None:
    open_chat(page, site, REPO_CHAT)
    release = held(page, "**/api/workspace/diff*")
    open_file(page, "app.py")
    with page.expect_request("**/api/workspace/diff*"):  # asked, and now held
        more_action(page, "Show changes")
    open_file(page, "other.txt")
    expect(page.locator("#files-viewer-body")).to_contain_text("the other file")
    release()
    expect(page.locator("#files-viewer-name")).to_have_text("other.txt")
    expect(page.locator("#files-viewer-body")).to_contain_text("the other file")
    expect(page.locator("#files-viewer-body")).not_to_contain_text("x = 2")


@pytest.mark.parametrize(
    ("before", "name", "drawn", "markdown", "wrap"),
    [
        ("plain.txt", "notes.md", "text=new line", True, False),
        ("notes.md", "plain.txt", "text=plain text", False, True),
        ("notes.md", "shape.svg", "img.lv-files-img", False, False),
        ("plain.txt", "shape.svg", "img.lv-files-img", False, False),
    ],
)
def test_header_buttons_follow_the_kind_of_file(
    page: Any,
    site: Site,
    before: str,
    name: str,
    drawn: str,
    markdown: bool,
    wrap: bool,
) -> None:
    open_chat(page, site, OTHER)
    open_file(page, before)  # a file with the button the next one must not keep
    open_file(page, name)
    expect(page.locator("#files-viewer-body").locator(drawn)).to_be_visible()
    hidden = re.compile(r"\blv-hidden\b")
    for sel, shown in (("#files-md-toggle", markdown), ("#files-wrap-toggle", wrap)):
        button = expect(page.locator(sel))  # retried until the file has loaded
        button.not_to_have_class(hidden) if shown else button.to_have_class(hidden)


def test_the_toast_after_an_undo_brings_the_changes_back(page: Any, site: Site) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    page.click(UNDO)
    expect(page.locator("#files-viewer-body")).to_contain_text("old line")
    page.click(".lv-toast .lv-toast-action")
    expect(page.locator("#files-viewer-body")).to_contain_text("new line")
    assert (site.ws / "notes.md").read_text() == NEW


def test_restoring_a_picked_version_writes_it_and_leaves_the_bar(
    page: Any, site: Site
) -> None:
    open_chat(page, site, CHAT)
    open_file(page, "notes.md")
    page.click(HISTORY)
    page.locator(".lv-popup-menu").get_by_text("Original version").click()
    page.click(f"{BAR} button.lv-btn")
    expect(page.locator(BAR)).to_be_hidden()
    expect(page.locator("#files-viewer-body")).to_contain_text("old line")
    assert (site.ws / "notes.md").read_text() == OLD


def test_the_reader_shows_the_file_on_screen(page: Any, site: Site) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "plain.txt")
    expect(page.locator("#files-viewer-body")).to_contain_text("plain text")
    page.click("#files-fullscreen")
    expect(page.locator("#file-modal")).to_be_visible()
    expect(page.locator("#file-modal")).to_contain_text("plain text")
    page.keyboard.press("Escape")
    expect(page.locator("#file-modal")).to_be_hidden()
    expect(page.locator("#files-viewer-name")).to_have_text("plain.txt")


def test_an_html_file_previews_in_a_frame_and_can_show_its_source(
    page: Any, site: Site
) -> None:
    open_chat(page, site, OTHER)
    open_file(page, "page.html")
    expect(page.locator("#files-viewer-body iframe.lv-files-frame")).to_be_visible()
    # At this panel width the rendered / raw switch sits in the "⋯" menu.
    page.click("#files-more")
    page.locator(".lv-popup-menu").get_by_text("Show source").click()
    expect(page.locator("#files-viewer-body iframe")).to_have_count(0)
    expect(page.locator("#files-viewer-body")).to_contain_text("<p>a page</p>")
    open_file(page, "plain.txt")  # the frame's file leaves nothing behind
    expect(page.locator("#files-viewer-body")).to_contain_text("plain text")
    expect(page.locator("#files-md-toggle")).to_have_class(re.compile(r"\blv-hidden\b"))


def test_a_file_git_sees_deleted_has_only_its_diff(page: Any, site: Site) -> None:
    open_chat(page, site, REPO_CHAT)
    page.click("#files-tab-changes")
    page.click("#files-list .lv-files-group-toggle")  # other uncommitted changes
    page.click('#files-list .lv-file-row[data-path="gone.txt"]')
    expect(page.locator("#files-viewer-name")).to_have_text("gone.txt")
    expect(page.locator("#files-viewer-body")).to_contain_text("was here")
    expect(page.locator(TOGGLE)).to_have_count(0)  # only the change: no whole file
    expect(page.locator("#files-attach")).to_have_class(re.compile(r"\blv-hidden\b"))
    page.click("#files-viewer-back")
    page.click('#files-list .lv-file-row[data-path="app.py"]')
    # From Changes a changed file opens on its diff: both lines, the toggle pressed.
    body = page.locator("#files-viewer-body")
    expect(body).to_contain_text("x = 1")
    expect(body).to_contain_text("x = 2")
    expect(page.locator(TOGGLE)).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#files-attach")).not_to_have_class(
        re.compile(r"\blv-hidden\b")
    )
    more_action(page, "Show the whole file")
    expect(body).to_contain_text("x = 2")
    expect(body).not_to_contain_text("x = 1")
