"""A message's run as the chat draws it (``chat/chat.js``): the user's
bubble, the reply streaming into its own bubble, and once the run is done
the reply's footer, its ask links and the chat's row in the sidebar.

The model is a stub in this process (``_chat_core_site.py``) that streams
its reply in pieces and holds between them while a test looks. Skipped
without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._chat_core_site import (
    Model,
    Step,
    busy,
    fresh_model,  # noqa: F401  (a fixture)
    hold,
    model,  # noqa: F401  (a fixture)
    replies,
    stop_button,
    users,
)
from ._chat_widgets_site import (
    Site,
    config,
    idle,
    open_app,
    send,
    serving_site,
    wait_for_session,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    conf = config(model.url, followups=True)
    with serving_site(tmp_path_factory.mktemp("stream"), conf) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def row(page: Any, title: str) -> Any:
    name = page.locator(".lv-session-title", has_text=re.compile(f"^{title}$"))
    return page.locator("#sessions-list .lv-session-item").filter(has=name)


def test_a_reply_streams_into_its_own_bubble_and_settles(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = hold()
    model.script("stream-1", Step(parts=["Hello ", more, "world."]))
    open_app(page, site.url)
    send(page, "stream-1: say hello")

    expect(users(page)).to_have_count(1)
    expect(users(page).first.locator(".lv-body")).to_have_text("stream-1: say hello")
    expect(replies(page)).to_have_count(1)
    reply = replies(page).first
    # The first piece is on screen while the rest is held.
    expect(reply.locator(".lv-body")).to_have_text("Hello")
    busy(page)
    expect(stop_button(page)).to_be_visible()
    expect(page.locator("#prompt")).to_have_attribute("placeholder", "Steer…")
    expect(reply.locator(".lv-btn-copy")).to_have_count(0)

    more.set()
    expect(reply.locator(".lv-body")).to_have_text("Hello world.")
    idle(page)
    expect(stop_button(page)).to_be_hidden()
    expect(page.locator("#prompt")).to_have_attribute("placeholder", "Send a message…")
    expect(replies(page)).to_have_count(1)  # one bubble, start to end
    expect(reply).not_to_have_class(re.compile(r"\blv-streaming\b"))
    # Its footer: when, the tokens it took, a copy of the reply.
    footer = reply.locator(".lv-turn-footer")
    expect(footer.locator(".lv-timestamp")).not_to_be_empty()
    expect(footer.locator(".lv-usage")).to_have_text("1.2k tok")
    expect(footer.get_by_role("button", name="Copy message")).to_have_count(1)
    # The user's own message can be edited, the reply regenerated.
    expect(users(page).first.get_by_role("button", name="Edit & resend")).to_have_count(
        1
    )
    expect(reply.get_by_role("button", name="Regenerate response")).to_have_count(1)


def test_a_replys_ask_links_are_chips_that_send(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    asks = ("What comes next?", "Show me an example")
    answer = "First answer.\n\n" + "".join(f"- [{q}](#ask)\n" for q in asks)
    model.script("stream-2", Step(text=answer), Step(text="Second answer."))
    open_app(page, site.url)
    send(page, "stream-2: begin")
    idle(page)
    # Settings → Assistant's switch is on: the model was told about them.
    system = model.calls("stream-2")[0]["messages"][0]
    assert system["role"] == "system" and "(#ask)" in system["content"]
    links = replies(page).first.locator('.lv-body a[href="#ask"]')
    expect(links).to_have_text(list(asks))
    # A row of pills, not a bulleted list.
    expect(links.first).to_have_css("border-top-left-radius", "999px")
    expect(links.first.locator("xpath=../..")).to_have_css("list-style-type", "none")

    links.first.click()
    expect(users(page)).to_have_count(2)
    expect(users(page).nth(1).locator(".lv-body")).to_have_text(asks[0])
    expect(replies(page).nth(1).locator(".lv-body")).to_have_text("Second answer.")
    idle(page)
    assert "#" not in page.url  # the click sent; it didn't jump


@pytest.mark.parametrize("gap", ["\n", "\n\n"], ids=["tight", "loose"])
def test_the_recommended_ask_link_is_outlined_and_only_the_first(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
    gap: str,
) -> None:
    # A loose list (blank lines between items) puts each link in a <p>.
    items = ["- [Run the tests](#ask!)", "- [Explain it](#ask)", "- [Ship it](#ask!)"]
    answer = "Done.\n\n" + gap.join(items) + "\n"
    word = f"stream-rec-{len(gap)}"
    model.script(word, Step(text=answer), Step(text="Tests pass."))
    open_app(page, site.url)
    send(page, f"{word}: begin")
    idle(page)
    system = model.calls(word)[0]["messages"][0]
    assert "`#ask!`" in system["content"]  # the model was told how to mark one
    links = replies(page).first.locator(".lv-body li a")
    expect(links).to_have_text(["Run the tests", "Explain it", "Ship it"])
    outline = page.evaluate(
        "() => { const s = document.createElement('span');"
        " s.style.color = 'var(--lv-muted-2)'; document.body.append(s);"
        " const c = getComputedStyle(s).color; s.remove(); return c; }"
    )
    edge = links.evaluate_all("as => as.map(a => getComputedStyle(a).borderTopColor)")
    bg = links.evaluate_all("as => as.map(a => getComputedStyle(a).backgroundColor)")
    assert edge[0] == outline  # a darker outline
    assert bg[0] == bg[1]  # not a filled button
    arrow = links.evaluate_all(
        "as => as.map(a => getComputedStyle(a, '::before').content)"
    )
    assert arrow == ['"→"', "none", "none"]  # a leading arrow, the first alone
    # A second mark is drawn as the rest.
    assert edge[1] != outline and edge[2] == edge[1]
    # Tight or loose, a row of chips with no bullets.
    expect(links.first.locator("xpath=ancestor::ul")).to_have_css("display", "flex")

    links.first.click()
    expect(users(page).nth(1).locator(".lv-body")).to_have_text("Run the tests")
    expect(replies(page).nth(1).locator(".lv-body")).to_have_text("Tests pass.")
    idle(page)
    assert "#" not in page.url


@pytest.mark.parametrize("gap", ["\n", "\n\n"], ids=["tight", "loose"])
def test_an_ask_link_among_other_items_is_a_chip_under_them(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
    gap: str,
) -> None:
    items = [
        "- Say so and I'll try again",
        "- Or run it yourself",
        "- [Try again](#ask)",
    ]
    answer = "It was not approved. You can:\n\n" + gap.join(items) + "\n"
    word = f"stream-mixed-{len(gap)}"
    model.script(word, Step(text=answer))
    open_app(page, site.url)
    send(page, f"{word}: begin")
    idle(page)
    entries = replies(page).first.locator(".lv-body li")
    expect(entries).to_have_count(3)
    styles = entries.evaluate_all(
        "ls => ls.map(l => getComputedStyle(l).listStyleType)"
    )
    assert styles == ["disc", "disc", "none"]  # the others keep their bullets
    expect(entries.first.locator("xpath=..")).to_have_css("display", "block")
    expect(entries.nth(2).locator("a")).to_have_css("font-size", "13px")


def test_a_new_chat_takes_its_row_in_the_sidebar(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    site.chats()
    held_reply = hold()
    model.script("stream-3", Step(gate=held_reply))
    open_app(page, site.url)
    expect(page.locator("#sessions-list .lv-session-item")).to_have_count(0)
    send(page, "stream-3: a new chat")
    chat_id = wait_for_session(page)
    # On the list while its first run is still going, marked as running.
    expect(page.locator("#sessions-list .lv-session-item")).to_have_count(1)
    first = page.locator("#sessions-list .lv-session-item").first
    expect(first).to_have_class(re.compile(r"\blv-active\b"))
    expect(first).to_have_class(re.compile(r"\blv-running\b"))
    assert page.url.endswith(f"session={chat_id}")

    held_reply.set()
    idle(page)
    expect(row(page, "A title")).to_have_count(1)
    expect(row(page, "A title")).not_to_have_class(re.compile(r"\blv-running\b"))
    expect(page.locator("#chat-title")).to_have_text("A title")
