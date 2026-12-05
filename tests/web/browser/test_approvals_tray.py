"""A subagent task's approvals, offered above the composer of the chat that
started it (``chat/approvals/chat-approvals.js``'s tray): whose each card is, deciding
there, opening the task instead, a failed decision, and a reload.

The model is a stub in this process (``_approvals_site.py``): the chat's
turns start tasks, and each task's turns (its lane, named in its prompt)
ask to run a command. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._approvals_site import (
    Model,
    Turn,
    card,
    coding,
    decisions,
    fresh_model,  # noqa: F401  (a fixture)
    listen,
    model,  # noqa: F401  (a fixture)
    said,
    serving_site,
    shell,
)
from ._chat_widgets_site import Site, open_app, send, wait_for_session
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    new_page,
)

pytestmark = pytest.mark.browser
TRAY = "#task-approvals"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    conf = coding(model.url, subagents=True)
    with serving_site(tmp_path_factory.mktemp("tray"), conf) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def started(page: Any, site: Site, model: Model, *tasks: str) -> str:  # noqa: F811
    """A new chat whose run started a task per name in ``tasks``, each asking
    to ``touch`` a file of its name; the chat's id."""
    spawns = [
        ("spawn_subagent", {"prompt": f"{name}: make the file"}) for name in tasks
    ]
    opener = model.fresh()
    model.script(Turn(calls=spawns), Turn(text="Started."))
    for name in tasks:
        model.script(shell(f"touch {name}"), Turn(text=f"{name} done."), lane=name)
    open_app(page, site.url)
    listen(page)
    send(page, opener)
    return wait_for_session(page)


def offer(page: Any, task: str) -> Any:
    """The tray's card for ``task``."""
    return page.locator(TRAY).get_by_role(
        "group", name=f"Subtask {task}: make the file: Run command?"
    )


def reports(page: Any) -> Any:
    return page.locator("#transcript .lv-turn.lv-user", has_text="Task report")


def test_a_tasks_approvals_wait_above_the_composer(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    started(page, site, model, "ALPHA", "BETA")
    tray = page.locator(TRAY)
    alpha, beta = offer(page, "ALPHA"), offer(page, "BETA")
    expect(alpha).to_be_visible()
    expect(beta).to_be_visible()
    expect(tray).to_have_attribute("aria-label", "Task approvals")
    # Whose it is leads the card.
    expect(alpha).to_contain_text("Subtask")
    expect(alpha.get_by_title("ALPHA: make the file")).to_have_text(
        "ALPHA: make the file"
    )
    expect(alpha.get_by_role("button", name="Open task")).to_be_visible()
    expect(alpha.locator("pre")).to_have_text("touch ALPHA")
    expect(beta.locator("pre")).to_have_text("touch BETA")
    # Said, not focused: the composer keeps the keyboard.
    page.wait_for_function(
        "() => window.__said.filter(s => s.startsWith('Background')).length === 2"
    )
    assert sorted(s for s in said(page) if s.startswith("Background")) == [
        f"Background task “{name}: make the file” needs approval: shell"
        for name in ("ALPHA", "BETA")
    ]
    expect(page.locator("#prompt")).to_be_focused()
    # Nothing of theirs in the chat itself.
    expect(card(page)).to_have_count(0)

    sent = decisions(page)
    alpha.get_by_role("button", name="Approve").click()
    expect(alpha).to_have_count(0)
    expect(page.locator("#prompt")).to_be_focused()
    expect(beta).to_be_visible()
    beta.get_by_role("textbox", name="Reason for denying (optional)").fill("skip it")
    beta.get_by_role("button", name="Deny").click()
    expect(tray).to_be_hidden()
    expect(reports(page)).to_have_count(2)
    assert sorted((d["decision"], d["reason"]) for d in sent) == [
        ("approve", ""),
        ("deny", "skip it"),
    ]
    beta_lane = [b for lane, b in model.bodies if lane == "BETA"]
    told = [m["content"] for m in beta_lane[-1]["messages"] if m["role"] == "tool"]
    assert told == ["Tool shell was not approved: skip it"]


def test_open_task_shows_the_tasks_own_card(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    chat_id = started(page, site, model, "GAMMA")
    gamma = offer(page, "GAMMA")
    gamma.get_by_role("button", name="Open task").click()
    expect(page).not_to_have_url(re.compile(chat_id))
    own = card(page)
    expect(own.locator("pre")).to_have_text("touch GAMMA")
    expect(page.locator(TRAY)).to_be_hidden()
    own.get_by_role("button", name="Approve").click()
    expect(page.locator("#transcript .lv-body").last).to_have_text("GAMMA done.")
    open_app(page, site.url, chat_id)
    expect(reports(page)).to_have_count(1)
    expect(page.locator(TRAY)).to_be_hidden()


def test_a_failed_decision_offers_the_tasks_card_again(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    started(page, site, model, "DELTA")
    delta = offer(page, "DELTA")
    page.route("**/api/chat/approve", lambda route: route.abort())
    delta.get_by_role("button", name="Approve").click()
    toast = "The decision did not reach the server — try again"
    expect(page.locator(".lv-toast", has_text=toast)).to_be_visible()
    expect(delta).to_be_visible()
    page.unroute("**/api/chat/approve")
    delta.get_by_role("button", name="Approve").click()
    expect(page.locator(TRAY)).to_be_hidden()
    expect(reports(page)).to_have_count(1)


def test_a_failed_decision_keeps_what_the_tasks_card_was_given(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    started(page, site, model, "ETA")
    eta = offer(page, "ETA")
    why = eta.get_by_role("textbox", name="Reason for denying (optional)")
    always = eta.get_by_role("checkbox", name="Always allow in this chat:")
    why.fill("not this one")
    always.check()
    page.route("**/api/chat/approve", lambda route: route.abort())
    eta.get_by_role("button", name="Approve").click()
    toast = "The decision did not reach the server — try again"
    expect(page.locator(".lv-toast", has_text=toast)).to_be_visible()
    expect(why).to_have_value("not this one")
    expect(always).to_be_checked()
    page.unroute("**/api/chat/approve")
    sent = decisions(page)
    eta.get_by_role("button", name="Approve").click()
    expect(page.locator(TRAY)).to_be_hidden()
    expect(reports(page)).to_have_count(1)
    assert [(d["remember"], d["scopes"]) for d in sent] == [(True, ["shell:touch"])]


def test_a_reload_offers_a_waiting_tasks_card_again(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    chat_id = started(page, site, model, "EPSILON")
    expect(offer(page, "EPSILON")).to_be_visible()
    open_app(page, site.url, chat_id)
    epsilon = offer(page, "EPSILON")
    expect(epsilon.locator("pre")).to_have_text("touch EPSILON")
    expect(epsilon).not_to_be_focused()
    epsilon.get_by_role("button", name="Approve").click()
    expect(page.locator(TRAY)).to_be_hidden()
    expect(reports(page)).to_have_count(1)


def test_answered_in_the_tasks_own_chat_leaves_the_tray(
    browser: Any,  # noqa: F811
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    chat_id = started(page, site, model, "ZETA")
    zeta = offer(page, "ZETA")
    expect(zeta).to_be_visible()
    [task] = site.api("GET", f"/api/sessions?parent={chat_id}")
    with new_page(browser) as other:
        open_app(other, site.url, task["id"])
        card(other).get_by_role("button", name="Deny").click()
        expect(card(other)).to_have_count(0)
    expect(zeta).to_have_count(0)
    expect(page.locator(TRAY)).to_be_hidden()
    expect(reports(page)).to_have_count(1)
