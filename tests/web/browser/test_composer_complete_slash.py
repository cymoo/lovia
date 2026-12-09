"""The composer's ``/`` menu (``chat/composer/skill-menu.js`` on
``chat/composer/composer-complete.js``) as a user meets it: where it opens, what it
lists and in what order, the keys and the mouse, what a pick leaves in the
composer or runs, when the list is loaded and what a late one does.

``lovia web`` on a model stub in this process, its folder holding project
skills (``_composer_complete_site.py``). Skipped without ``playwright``.
"""

from __future__ import annotations

import shutil
from pathlib import Path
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
    focused,
    labels,
    no_menu,
    options,
    serving_complete,
    slash_menu,
    type_in,
    write_skill,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)

pytestmark = pytest.mark.browser

ALL = [
    "/review",
    "/goal The goal, or clear",
    "/worktree The task",
    "/code-deploy",
    "/debug-log",
    "/deploy",
    "/summarize",
]
# `/de`: names starting with it, then the one only holding it.
DE = ["/debug-log", "/deploy", "/code-deploy"]


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_complete(tmp_path_factory.mktemp("slash"), model.url) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def sent(page: Any) -> Any:
    """The user's messages in the transcript."""
    return page.locator("#transcript .lv-turn.lv-user .lv-body")


def skills_of(chat: bool) -> Any:
    """A route predicate: the skill lists asked for an open chat (``session_id``
    named), or for a draft (not)."""
    return lambda url: "/api/skills" in url and ("session_id=" in url) == chat


def test_a_slash_opening_the_message_lists_commands_then_skills(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    expect(prompt).to_have_attribute("aria-autocomplete", "list")
    type_in(page, "/")
    menu = slash_menu(page)
    expect(menu).to_be_visible()
    expect(menu).to_have_attribute("id", "lv-skill-menu")
    expect(menu.locator(".lv-popup-menu-heading")).to_have_text(["Commands", "Skills"])
    # The `review` skill is hidden by the command of that name.
    expect(labels(menu)).to_have_text(ALL)
    expect(menu.locator(".lv-complete-menu-desc")).to_have_text(
        [
            "Review uncommitted changes without editing files",
            "Set a goal the assistant works on until it is met",
            "Start a chat on a task in a new git worktree",
            "Deploy from a branch",
            "Read the server logs",
            "Ship the build",
            "Sum up a document",
        ]
    )
    # Focus stays in the composer; the list is its active descendant.
    assert focused(page) == "prompt"
    expect(prompt).to_have_attribute("aria-controls", "lv-skill-menu")
    expect(prompt).to_have_attribute("aria-activedescendant", "lv-skill-menu-0")
    first = options(menu).first
    expect(first).to_have_attribute("id", "lv-skill-menu-0")
    expect(first).to_have_attribute("aria-selected", "true")
    expect(options(menu).nth(1)).to_have_attribute("aria-selected", "false")


def test_a_slash_after_text_or_a_space_opens_nothing(page: Any, site: Site) -> None:
    open_app(page, site.url)
    loads = asked(page, "/api/skills")
    for text in ("hello /de", " /de", "a/"):
        page.locator(PROMPT).fill("")
        type_in(page, text)
        settle(page)
        no_menu(page)
    assert loads == []  # not even asked for
    # The same keys at the very start do open it.
    page.locator(PROMPT).fill("")
    type_in(page, "/de")
    expect(labels(slash_menu(page))).to_have_text(DE)


def test_typing_filters_names_starting_with_it_first(page: Any, site: Site) -> None:
    open_app(page, site.url)
    loads = asked(page, "/api/skills")
    type_in(page, "/DEP")
    menu = slash_menu(page)
    # Case-insensitive; a name starting with it before one only holding it,
    # whatever the catalog's order.
    expect(labels(menu)).to_have_text(["/deploy", "/code-deploy"])
    expect(menu.locator(".lv-popup-menu-heading")).to_have_text(["Skills"])
    for _ in range(3):
        page.keyboard.press("Backspace")
    page.keyboard.type("o")
    contain_o = [
        "/goal The goal, or clear",
        "/worktree The task",
        "/code-deploy",
        "/debug-log",
        "/deploy",
    ]
    expect(labels(menu)).to_have_text(contain_o)
    expect(menu.locator(".lv-popup-menu-heading")).to_have_text(["Commands", "Skills"])
    # Nothing matching: no menu; matching again: back, from the same list.
    page.keyboard.type("zz")
    no_menu(page)
    page.keyboard.press("Backspace")
    page.keyboard.press("Backspace")
    expect(labels(slash_menu(page))).to_have_text(contain_o)
    assert len(loads) == 1


def test_arrows_move_the_active_option_and_wrap(page: Any, site: Site) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    type_in(page, "/")
    menu = slash_menu(page)
    expect(options(menu)).to_have_count(len(ALL))
    page.keyboard.press("ArrowUp")  # from the first: the last
    expect(prompt).to_have_attribute("aria-activedescendant", "lv-skill-menu-6")
    expect(options(menu).nth(6)).to_have_attribute("aria-selected", "true")
    expect(options(menu).first).to_have_attribute("aria-selected", "false")
    page.keyboard.press("ArrowDown")  # from the last: the first
    expect(prompt).to_have_attribute("aria-activedescendant", "lv-skill-menu-0")
    page.keyboard.press("ArrowDown")
    expect(prompt).to_have_attribute("aria-activedescendant", "lv-skill-menu-1")
    expect(options(menu).nth(1)).to_have_attribute("aria-selected", "true")
    # The keys were the menu's: the text and the caret did not move.
    expect(prompt).to_have_value("/")
    assert caret(page) == [1, 1]
    # A narrower list starts over at its first option.
    page.keyboard.type("de")
    expect(labels(menu)).to_have_text(DE)
    expect(prompt).to_have_attribute("aria-activedescendant", "lv-skill-menu-0")


def test_enter_picks_a_skill_leaving_its_name_and_a_space(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    type_in(page, "/dep")
    expect(labels(slash_menu(page))).to_have_text(["/deploy", "/code-deploy"])
    page.keyboard.press("Enter")
    expect(prompt).to_have_value("/deploy ")
    assert caret(page) == [8, 8]
    no_menu(page)
    assert focused(page) == "prompt"
    # Enter was the menu's: nothing was sent.
    settle(page)
    expect(page.locator('[data-part="turn"]')).to_have_count(0)
    assert model.calls == []
    # The next Enter sends it, as typed.
    page.keyboard.type("now")
    page.keyboard.press("Enter")
    expect(sent(page)).to_have_text(["/deploy now"])
    idle(page)


def test_tab_picks_the_active_option(page: Any, site: Site) -> None:
    open_app(page, site.url)
    type_in(page, "/dep")
    expect(labels(slash_menu(page))).to_have_text(["/deploy", "/code-deploy"])
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Tab")
    expect(page.locator(PROMPT)).to_have_value("/code-deploy ")
    assert caret(page) == [13, 13]
    assert focused(page) == "prompt"
    no_menu(page)


def test_a_pick_mid_text_replaces_the_name_and_keeps_the_rest(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    type_in(page, "/dep fix the build")
    no_menu(page)  # the caret is past the name
    # Moving the caret back into the name, without typing, opens it.
    page.keyboard.press("Home")
    for _ in range(4):
        page.keyboard.press("ArrowRight")
    expect(labels(slash_menu(page))).to_have_text(["/deploy", "/code-deploy"])
    page.keyboard.press("Enter")
    expect(prompt).to_have_value("/deploy fix the build")
    assert caret(page) == [8, 8]
    no_menu(page)


def test_escape_closes_it_until_the_caret_leaves_the_name(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    loads = asked(page, "/api/skills")
    type_in(page, "/de")
    expect(slash_menu(page)).to_be_visible()
    page.keyboard.press("Escape")
    no_menu(page)
    expect(prompt).to_have_value("/de")
    # Still in the name: typing and moving keep it shut.
    page.keyboard.type("p")
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("End")
    settle(page)
    no_menu(page)
    assert len(loads) == 1
    # Out of it (the caret before the `/`) and back in: open again.
    page.keyboard.press("Home")
    page.keyboard.press("End")
    expect(labels(slash_menu(page))).to_have_text(["/deploy", "/code-deploy"])
    assert len(loads) == 2


def test_a_command_that_takes_nothing_runs_when_picked(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    type_in(page, "/rev")
    expect(labels(slash_menu(page))).to_have_text(["/review"])
    page.keyboard.press("Enter")
    expect(page.locator(PROMPT)).to_have_value("")
    no_menu(page)
    # /review sends its prompt; the `/review` typed is never sent.
    expect(sent(page)).to_have_count(1)
    expect(sent(page)).to_contain_text(
        "Review the current workspace's uncommitted code changes"
    )
    idle(page)


def test_a_command_taking_an_argument_leaves_its_name_to_finish(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    open_app(page, site.url)
    type_in(page, "/go")
    menu = slash_menu(page)
    expect(labels(menu)).to_have_text(["/goal The goal, or clear"])
    expect(menu.locator(".lv-complete-menu-arg")).to_have_text([" The goal, or clear"])
    page.keyboard.press("Tab")
    expect(page.locator(PROMPT)).to_have_value("/goal ")
    assert caret(page) == [6, 6]
    no_menu(page)
    settle(page)
    expect(page.locator('[data-part="turn"]')).to_have_count(0)
    assert model.calls == []


def test_a_click_on_an_option_picks_it_and_keeps_the_focus(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    type_in(page, "/")
    options(slash_menu(page)).filter(has_text="/summarize").click()
    expect(page.locator(PROMPT)).to_have_value("/summarize ")
    assert caret(page) == [11, 11]
    assert focused(page) == "prompt"
    no_menu(page)


def test_an_open_chat_offers_branch_and_asks_for_its_own_skills(
    page: Any,
    site: Site,
) -> None:
    ids = site.chats(chat("Old talk"))
    open_app(page, site.url, ids["Old talk"])
    loads = asked(page, "/api/skills")
    type_in(page, "/")
    expect(labels(slash_menu(page))).to_have_text(
        [
            "/review",
            "/branch",
            "/goal The goal, or clear",
            "/worktree The task",
            "/code-deploy",
            "/debug-log",
            "/deploy",
            "/summarize",
        ]
    )
    assert len(loads) == 1 and f"session_id={ids['Old talk']}" in loads[0]


def test_commands_are_offered_when_the_skills_cannot_be_listed(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    page.route("**/api/skills?*", lambda route: route.fulfill(status=500, body="{}"))
    type_in(page, "/")
    menu = slash_menu(page)
    expect(labels(menu)).to_have_text(
        ["/review", "/goal The goal, or clear", "/worktree The task"]
    )
    expect(menu.locator(".lv-popup-menu-heading")).to_have_text(["Commands"])


def test_each_opening_loads_the_list_once_and_afresh(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    loads = asked(page, "/api/skills")
    type_in(page, "/sum")
    expect(labels(slash_menu(page))).to_have_text(["/summarize"])
    assert len(loads) == 1  # four keys, one load
    added = write_skill(Path(site.ws), "summon", "Call someone in")
    try:
        # The same opening keeps its list.
        page.keyboard.press("Backspace")
        expect(labels(slash_menu(page))).to_have_text(["/summarize"])
        # A new opening asks again, and sees the skill added on disk.
        for _ in range(3):
            page.keyboard.press("Backspace")
        no_menu(page)
        page.keyboard.type("/su")
        expect(labels(slash_menu(page))).to_have_text(["/summarize", "/summon"])
        assert len(loads) == 2
    finally:
        shutil.rmtree(added)


def test_a_late_list_answers_the_text_typed_meanwhile(page: Any, site: Site) -> None:
    open_app(page, site.url)
    loads = asked(page, "/api/skills")
    release = held(page, "**/api/skills?*")
    type_in(page, "/dep")
    settle(page)
    no_menu(page)  # nothing to show yet
    release()
    expect(labels(slash_menu(page))).to_have_text(["/deploy", "/code-deploy"])
    assert len(loads) == 1  # the keys typed meanwhile asked for no other


def test_a_late_list_for_a_slash_since_deleted_opens_nothing(
    page: Any,
    site: Site,
) -> None:
    open_app(page, site.url)
    release = held(page, "**/api/skills?*")
    type_in(page, "/")
    page.keyboard.press("Backspace")
    release()
    no_menu(page)
    expect(page.locator(PROMPT)).to_have_value("")


def test_a_late_list_of_the_chat_left_is_dropped(page: Any, site: Site) -> None:
    # A chat in the other folder, which has no skills of its own.
    ids = site.chats(chat("Elsewhere", root=site.other))
    open_app(page, site.url)
    old = held(page, skills_of(chat=False))
    with page.expect_request(lambda r: skills_of(chat=False)(r.url)):
        type_in(page, "/")  # the draft's skills, held
    chat_row(page, "Elsewhere").click()
    page.wait_for_function(
        "id => window.lovia.state.sessionId === id", arg=ids["Elsewhere"]
    )
    expect(page.locator("#transcript")).to_contain_text("Answer on Elsewhere.")
    no_menu(page)
    new = held(page, skills_of(chat=True))
    page.locator(PROMPT).fill("")
    with page.expect_request(lambda r: skills_of(chat=True)(r.url)):
        type_in(page, "/")  # the open chat's, held too
    new()
    commands = ["/review", "/branch", "/goal The goal, or clear", "/worktree The task"]
    expect(labels(slash_menu(page))).to_have_text(commands)
    old()  # the draft's, last: not this opening's
    expect(labels(slash_menu(page))).to_have_text(commands)


def test_leaving_the_composer_closes_it(page: Any, site: Site) -> None:
    open_app(page, site.url)
    prompt = page.locator(PROMPT)
    type_in(page, "/de")
    expect(slash_menu(page)).to_be_visible()
    page.keyboard.press("Shift+Tab")  # not the menu's: focus moves on
    no_menu(page)
    # A click back into the name opens it again.
    prompt.click()
    expect(labels(slash_menu(page))).to_have_text(DE)


def test_sending_closes_it(page: Any, site: Site) -> None:
    # An open chat: the first send of a new one switches chats, which closes
    # it on its own.
    ids = site.chats(chat("Old talk"))
    # With Enter for a new line, ⌘/Ctrl+Enter sends — a key the menu leaves.
    page.add_init_script("localStorage.setItem('lovia-enter-send', '0')")
    open_app(page, site.url, ids["Old talk"])
    type_in(page, "/de")
    expect(slash_menu(page)).to_be_visible()
    page.keyboard.press("Control+Enter")
    expect(sent(page)).to_have_text(["About Old talk", "/de"])
    no_menu(page)
    expect(page.locator(PROMPT)).to_have_value("")
    idle(page)


def test_starting_a_new_chat_closes_it(page: Any, site: Site) -> None:
    ids = site.chats(chat("Old talk"))
    open_app(page, site.url, ids["Old talk"])
    type_in(page, "/de")
    expect(slash_menu(page)).to_be_visible()
    page.keyboard.press("Control+Shift+O")  # focus stays in the composer
    expect(page.locator("#transcript")).not_to_contain_text("Answer on Old talk.")
    assert focused(page) == "prompt"
    no_menu(page)
