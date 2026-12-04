"""Editing the last message and regenerating (``chat/chat.js``): the edit
happens in the message's own bubble (#548), and sending it rewinds the chat
to before that message and runs it again from there (#598); Escape leaves
everything as it was; a run in progress offers neither.

Chats are seeded into ``lovia web``'s database; the model is a stub in this
process (``_chat_core_site.py``). Skipped without ``playwright``.
"""

from __future__ import annotations

import json
from typing import Any, Iterator

import pytest

from ._chat_core_site import (
    Model,
    Step,
    busy,
    fresh_model,  # noqa: F401  (a fixture)
    hold,
    model,  # noqa: F401  (a fixture)
    nothing_spins,
    replies,
    users,
)
from ._chat_widgets_site import (
    Site,
    chat,
    config,
    idle,
    open_app,
    serving_site,
)
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
EDIT = "Edit & resend"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811  (shadows the imported fixture)
    with serving_site(tmp_path_factory.mktemp("edit"), config(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (shadows the imported fixture)
    with new_page(browser) as fresh:
        yield fresh


def two_exchanges(page: Any, site: Site, key: str) -> None:
    """A chat of two answered messages, open."""
    ids = site.chats(
        chat(
            "Edits",
            [{"user": f"{key}: first"}, {"assistant": "First reply."}],
            [{"user": "second"}, {"assistant": "Second reply."}],
        )
    )
    open_app(page, site.url, ids["Edits"])
    expect(replies(page)).to_have_count(2)


def texts(page: Any) -> list:
    return page.evaluate(
        """() => [...document.querySelectorAll('#transcript > .lv-turn')].map(
            (t) => t.querySelector(':scope .lv-bubble > .lv-body')?.textContent.trim()
        )"""
    )


def start_edit(turn: Any) -> Any:
    """Hover the message, press its edit: the field it opens."""
    turn.locator(".lv-bubble").hover()
    turn.get_by_role("button", name=EDIT).click()
    return turn.get_by_role("textbox", name=EDIT)


def user_messages(model: Model, key: str) -> list:  # noqa: F811  (shadows the imported fixture)
    last = model.calls(key)[-1]["messages"]
    return [json.dumps(m["content"]) for m in last if m.get("role") == "user"]


def test_only_the_last_message_offers_an_edit(page: Any, site: Site) -> None:
    two_exchanges(page, site, "edit-1")
    expect(users(page).nth(0).get_by_role("button", name=EDIT)).to_have_count(0)
    expect(users(page).nth(1).get_by_role("button", name=EDIT)).to_have_count(1)
    expect(
        replies(page).nth(0).get_by_role("button", name="Regenerate response")
    ).to_have_count(0)
    expect(
        replies(page).nth(1).get_by_role("button", name="Regenerate response")
    ).to_have_count(1)


def test_an_edit_reruns_the_chat_from_the_edited_message(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    more = hold()
    model.script("edit-2", Step(parts=["Edited ", more, "reply."]))
    two_exchanges(page, site, "edit-2")
    last = users(page).nth(1)
    # The bubble itself is the field, its text ready to change.
    field = start_edit(last)
    expect(field).to_be_focused()
    expect(field).to_have_value("second")
    expect(last.locator(".lv-body")).to_be_hidden()
    expect(last.get_by_text("Sending replaces the reply below")).to_be_visible()
    expect(page.locator("#transcript textarea")).to_have_count(1)

    field.fill("second, edited")
    field.press("Enter")
    # Rewound to before it, and run again from there.
    expect(replies(page).nth(1).locator(".lv-body")).to_have_text("Edited")
    busy(page)
    expect(page.locator("#transcript textarea")).to_have_count(0)
    expect(page.get_by_role("button", name=EDIT)).to_have_count(0)  # not mid-run
    more.set()
    idle(page)
    assert texts(page) == [
        "edit-2: first",
        "First reply.",
        "second, edited",
        "Edited reply.",
    ]
    nothing_spins(page)
    expect(users(page).nth(1).get_by_role("button", name=EDIT)).to_have_count(1)
    said = user_messages(model, "edit-2")
    assert len(said) == 2 and "second, edited" in said[1], said

    # The rewind is the chat's: a reload shows the same.
    open_app(page, site.url, str(page.evaluate("() => window.lovia.state.sessionId")))
    expect(replies(page)).to_have_count(2)
    assert texts(page) == [
        "edit-2: first",
        "First reply.",
        "second, edited",
        "Edited reply.",
    ]


def test_escape_leaves_the_message_as_it_was(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    two_exchanges(page, site, "edit-3")
    last = users(page).nth(1)
    field = start_edit(last)
    field.fill("never sent")
    field.press("Escape")
    expect(page.locator("#transcript textarea")).to_have_count(0)
    expect(last.locator(".lv-body")).to_have_text("second")
    expect(last.locator(".lv-body")).to_be_visible()
    assert texts(page) == ["edit-3: first", "First reply.", "second", "Second reply."]
    assert model.calls("edit-3") == []


def test_regenerate_reruns_the_last_message(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811  (shadows the imported fixture)
) -> None:
    model.script("edit-4", Step(text="Another take."))
    two_exchanges(page, site, "edit-4")
    replies(page).nth(1).get_by_role("button", name="Regenerate response").click()
    expect(replies(page).nth(1).locator(".lv-body")).to_have_text("Another take.")
    idle(page)
    assert texts(page) == ["edit-4: first", "First reply.", "second", "Another take."]
    said = user_messages(model, "edit-4")
    assert len(said) == 2 and "second" in said[1], said
