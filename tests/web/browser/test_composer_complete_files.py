"""The composer's ``@`` menu (``chat/file-menu.js`` on
``chat/composer-complete.js``) as a user meets it: where it opens, how it
matches, what a pick leaves in the text, the note under a cut list, and when
the workspace's paths are fetched — and what a late answer does.

``lovia web`` on a model stub in this process, in a folder holding a few
files (``_composer_complete_site.py``). Skipped without ``playwright``.
"""

from __future__ import annotations

import json
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import (
    Model,
    Site,
    chat,
    fresh_model,  # noqa: F401  (a fixture)
    idle,
    model,  # noqa: F401  (a fixture)
    open_app,
    settle,
)
from ._composer_complete_site import (
    PROMPT,
    asked,
    caret,
    chat_row,
    file_menu,
    focused,
    labels,
    no_menu,
    options,
    serving_complete,
    type_in,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)

pytestmark = pytest.mark.browser
PATHS = "/api/workspace/paths"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_complete(tmp_path_factory.mktemp("files"), model.url) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def paths_of(chat: bool) -> Any:
    """A route predicate: the path lists asked for an open chat (``session``
    named), or for a draft (not)."""
    return lambda url: PATHS in url and ("session=" in url) == chat


def test_an_at_opening_the_message_lists_the_workspace_files(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    type_in(page, "@")
    menu = file_menu(page)
    expect(menu).to_be_visible()
    expect(menu).to_have_attribute("id", "lv-file-menu")
    expect(menu.locator(".lv-popup-menu-heading")).to_have_text(["Files"])
    # Shortest path first; the name, then the folder it is in.
    expect(labels(menu)).to_have_text(
        ["README.md", "app.py", "guide.md", "my file.txt", "helpers.py"]
    )
    expect(menu.locator(".lv-complete-menu-desc")).to_have_text(
        ["", "src", "docs", "notes", "src/util"]
    )
    expect(menu.locator(".lv-complete-menu-note")).to_have_count(0)  # not cut
    assert focused(page) == "prompt"
    expect(prompt).to_have_attribute("aria-expanded", "true")
    expect(prompt).to_have_attribute("aria-controls", "lv-file-menu")
    expect(prompt).to_have_attribute("aria-activedescendant", "lv-file-menu-0")
    expect(options(menu).first).to_have_attribute("aria-selected", "true")
    page.keyboard.press("ArrowUp")  # wraps, as the `/` menu's do
    expect(prompt).to_have_attribute("aria-activedescendant", "lv-file-menu-4")
    expect(options(menu).nth(4)).to_have_attribute("aria-selected", "true")


def test_an_at_after_whitespace_opens_it_after_a_letter_not(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    loads = asked(page, PATHS)
    type_in(page, "mail me@READ")
    settle(page)
    no_menu(page)
    assert loads == []  # not even asked for
    page.locator(PROMPT).fill("")
    type_in(page, "see ")
    page.keyboard.press("Shift+Enter")
    type_in(page, "the @READ")
    expect(labels(file_menu(page))).to_have_text(["README.md"])


def test_typing_matches_names_then_paths_then_letters_in_order(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    loads = asked(page, PATHS)
    type_in(page, "@md")
    menu = file_menu(page)
    expect(labels(menu)).to_have_text(["README.md", "guide.md"])  # names holding it
    page.keyboard.press("Backspace")
    page.keyboard.press("Backspace")
    page.keyboard.type("src")  # a folder: paths holding it
    expect(labels(menu)).to_have_text(["app.py", "helpers.py"])
    for _ in range(3):
        page.keyboard.press("Backspace")
    page.keyboard.type("HLP")  # only its letters, in order
    expect(labels(menu)).to_have_text(["helpers.py"])
    page.keyboard.type("q")
    no_menu(page)
    assert len(loads) == 1


def test_enter_picks_a_file_leaving_its_path_and_a_space(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    type_in(page, "look at @hlp")
    expect(labels(file_menu(page))).to_have_text(["helpers.py"])
    page.keyboard.press("Enter")
    expect(prompt).to_have_value("look at @src/util/helpers.py ")
    assert caret(page) == [29, 29]
    assert focused(page) == "prompt"
    no_menu(page)
    settle(page)
    expect(page.locator('[data-part="turn"]')).to_have_count(0)  # not sent


def test_a_path_with_a_space_goes_in_quotes(page: Any, site: Site) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    type_in(page, "@my")
    expect(labels(file_menu(page))).to_have_text(["my file.txt"])
    page.keyboard.press("Tab")
    expect(prompt).to_have_value('@"notes/my file.txt" ')
    assert caret(page) == [21, 21]
    # A quoted path being typed matches across its space.
    prompt.fill("")
    type_in(page, '@"notes/my f')
    expect(labels(file_menu(page))).to_have_text(["my file.txt"])
    page.keyboard.press("Enter")
    expect(prompt).to_have_value('@"notes/my file.txt" ')


def test_a_pick_mid_text_replaces_the_whole_token(page: Any, site: Site) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    type_in(page, "open @helpXX now")
    no_menu(page)
    # The caret moved back into the token, after `@help`: open.
    for _ in range(6):
        page.keyboard.press("ArrowLeft")
    expect(labels(file_menu(page))).to_have_text(["helpers.py"])
    page.keyboard.press("Enter")
    expect(prompt).to_have_value("open @src/util/helpers.py now")
    assert caret(page) == [26, 26]


def test_a_click_on_a_file_picks_it_and_keeps_the_focus(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    type_in(page, "@")
    options(file_menu(page)).filter(has_text="guide.md").click()
    expect(page.locator(PROMPT)).to_have_value("@docs/guide.md ")
    assert focused(page) == "prompt"
    no_menu(page)


def test_escape_closes_it_until_the_caret_leaves_the_token(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    type_in(page, "see @ap")
    expect(labels(file_menu(page))).to_have_text(["app.py"])
    page.keyboard.press("Escape")
    no_menu(page)
    expect(prompt).to_have_value("see @ap")
    page.keyboard.type("p")
    settle(page)
    no_menu(page)
    page.keyboard.type(" ")  # out of the token
    page.keyboard.press("Backspace")  # and back in
    expect(labels(file_menu(page))).to_have_text(["app.py"])


def test_a_cut_list_says_so_and_shows_fifty(page: Any, site: Site) -> None:
    paths = [f"data/f{i:02}.txt" for i in range(60)] + ['bad"quote.txt']
    body = json.dumps({"paths": paths, "truncated": True})
    page.route(
        f"**{PATHS}?*",
        lambda route: route.fulfill(content_type="application/json", body=body),
    )
    open_app(page, site.url)
    type_in(page, "@")
    menu = file_menu(page)
    expect(options(menu)).to_have_count(50)
    expect(labels(menu).first).to_have_text("f00.txt")
    expect(labels(menu).last).to_have_text("f49.txt")
    # The count is of the paths a mention can name: not the one with a quote.
    expect(menu.locator(".lv-complete-menu-note")).to_have_text(
        "Only 60 files are listed — type the path for any other"
    )
    page.keyboard.type("f55")
    expect(labels(menu)).to_have_text(["f55.txt"])
    page.locator(PROMPT).fill("")
    type_in(page, "@bad")
    no_menu(page)


def test_a_late_list_answers_the_text_typed_meanwhile(page: Any, site: Site) -> None:
    open_app(page, site.url)
    loads = asked(page, PATHS)
    release = held(page, f"**{PATHS}?*")
    type_in(page, "@hlp")
    settle(page)
    no_menu(page)
    release()
    expect(labels(file_menu(page))).to_have_text(["helpers.py"])
    assert len(loads) == 1


def test_a_late_list_after_the_token_was_left_opens_nothing(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    loads = asked(page, PATHS)
    release = held(page, f"**{PATHS}?*")
    type_in(page, "@")
    page.keyboard.type(" ")  # out of the token before the answer
    release()
    no_menu(page)
    expect(page.locator(PROMPT)).to_have_value("@ ")
    # The answer is kept for the chat: back in the token, no new ask.
    page.keyboard.press("Backspace")
    expect(options(file_menu(page))).to_have_count(5)
    assert len(loads) == 1


def test_a_late_list_of_the_chat_left_is_dropped(page: Any, site: Site) -> None:
    ids = site.chats(chat("Elsewhere", root=site.other))
    open_app(page, site.url)
    old = held(page, paths_of(chat=False))
    with page.expect_request(lambda r: paths_of(chat=False)(r.url)):
        type_in(page, "@")  # the draft's folder's files, held
    chat_row(page, "Elsewhere").click()
    page.wait_for_function(
        "id => window.lovia.state.sessionId === id", arg=ids["Elsewhere"]
    )
    expect(page.locator("#transcript")).to_contain_text("Answer on Elsewhere.")
    no_menu(page)
    new = held(page, paths_of(chat=True))
    page.locator(PROMPT).fill("")
    with page.expect_request(lambda r: paths_of(chat=True)(r.url)):
        type_in(page, "@")  # the chat's folder's, held too
    new()
    expect(labels(file_menu(page))).to_have_text(["other-notes.md"])
    old()  # the draft's, last: not this opening's
    expect(labels(file_menu(page))).to_have_text(["other-notes.md"])


def test_the_list_is_kept_for_the_chat_until_a_run_ends(
    page: Any,
    site: Site,
) -> None:
    ids = site.chats(chat("Old talk"))
    open_app(page, site.url, ids["Old talk"])
    loads = asked(page, PATHS)
    type_in(page, "@")
    expect(options(file_menu(page))).to_have_count(5)
    page.keyboard.press("Backspace")
    no_menu(page)
    page.keyboard.type("@READ")  # a new opening: the list kept
    expect(labels(file_menu(page))).to_have_text(["README.md"])
    assert len(loads) == 1
    page.locator(PROMPT).fill("")
    type_in(page, "hello")
    page.keyboard.press("Enter")
    idle(page)
    expect(page.locator("#transcript .lv-turn.lv-user")).to_have_count(2)
    type_in(page, "@")  # a run ended: the agent may have added files
    expect(options(file_menu(page))).to_have_count(5)
    assert len(loads) == 2
