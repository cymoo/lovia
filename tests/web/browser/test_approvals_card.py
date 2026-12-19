"""Approval cards in the chat (``chat/approvals/chat-approvals.js``, placed by
``chat/chat.js``): what a card asking to run a call shows, deciding it by
mouse and keyboard, its "always allow" scopes and the grants they leave,
where focus goes, a decision that is slow, fails or loses to another tab,
a reload while a card waits, and how the decided call reads afterwards.

The model is a stub in this process (``_approvals_site.py``) whose turns
ask for the calls a test scripts; the chat is in the "coding" mode, where
commands ask. Skipped without ``playwright``.
"""

from __future__ import annotations

import re
import threading
from typing import Any, Iterator

import pytest

from ._approvals_site import (
    Model,
    Turn,
    badge,
    card,
    coding,
    decisions,
    fresh_model,  # noqa: F401  (a fixture)
    hears,
    listen,
    model,  # noqa: F401  (a fixture)
    rows,
    said,
    serving_site,
    shell,
)
from ._chat_widgets_site import Site, idle, open_app, send, wait_for_session
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)

pytestmark = pytest.mark.browser
REASON = "Reason for denying (optional)"
ALWAYS = "Always allow in this chat:"
NOT_SENT = "The decision did not reach the server — try again"


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("approvals"), coding(model.url)) as s:
        yield s


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    with new_page(browser) as fresh:
        yield fresh


def asked(page: Any, site: Site, model: Model, *turns: Turn) -> Any:  # noqa: F811
    """A new chat whose run asks the first of ``turns``; its card."""
    opener = model.fresh()
    model.script(*turns)
    open_app(page, site.url)
    listen(page)
    send(page, opener)
    first = page.locator("#transcript .lv-approval")
    expect(first).to_be_visible()
    return first


def reply(page: Any) -> Any:
    return page.locator("#transcript .lv-turn.lv-assistant .lv-body").last


def test_a_command_card_asks_with_the_command_and_its_scopes(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = threading.Event()
    asked(
        page,
        site,
        model,
        shell("touch a.txt && mkdir -p b", description="Make the files"),
        Turn(text="Made.", gate=gate),
    )
    ask = card(page)
    expect(ask).to_be_visible()
    expect(ask.locator(".lv-approval-head")).to_have_text("Run command?")
    # The model's own words, marked as such, apart from what runs.
    note = ask.get_by_text("Make the files")
    expect(note).to_have_attribute(
        "title", "The model's note, not checked — the command below is what runs"
    )
    expect(ask.locator("pre")).to_have_text("touch a.txt && mkdir -p b")
    always = ask.get_by_role("group", name=ALWAYS)
    expect(always.get_by_role("checkbox", name=ALWAYS)).not_to_be_checked()
    chips = always.get_by_role("button")
    expect(chips).to_have_text(["touch *", "mkdir *"])
    for chip in (chips.nth(0), chips.nth(1)):
        expect(chip).to_have_attribute("aria-pressed", "false")
    expect(chips.nth(0)).to_have_attribute(
        "title", re.compile(r"^shell:touch: click to include or leave out\n")
    )
    expect(always).to_contain_text("Click one to leave it out")
    expect(ask.get_by_role("textbox", name=REASON)).to_be_empty()
    expect(ask.get_by_role("button", name="Deny")).to_be_visible()
    expect(ask.get_by_role("button", name="Approve")).to_be_visible()
    # The run waits on the user: said out loud, and the keyboard is on the
    # card (the composer was empty), not on a button a stray Enter presses.
    expect(page.locator("#sr-alert")).to_have_text("Approval needed: shell")
    expect(ask).to_be_focused()
    gate.set()


def test_a_long_command_folds_and_says_how_much_is_hidden(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    command = "\n".join(f"touch f{i}" for i in range(25))
    asked(page, site, model, shell(command, cwd="sub", timeout=30))
    ask = card(page)
    shown = "\n".join(f"touch f{i}" for i in range(15))
    expect(ask.locator("pre")).to_have_text(shown)
    expect(ask).to_contain_text("in sub · timeout 30s")
    more = ask.get_by_role("button", name="10 more lines")
    more.click()
    expect(ask.locator("pre")).to_have_text(command)
    expect(more).to_have_count(0)
    expect(ask.locator("pre")).to_be_focused()  # not the page: the card
    ask.get_by_role("button", name="Deny").click()
    idle(page)


def test_a_file_card_names_the_tool_its_arguments_and_why_it_asks(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, Turn(calls=[("read_file", {"path": ".env"})]))
    ask = card(page, "Read file?")
    expect(ask.locator(".lv-approval-head")).to_have_text("Read file?")
    expect(ask).to_contain_text("Environment files usually hold secrets.")
    expect(ask.locator("code").first).to_have_text("read_file")
    expect(ask.locator(".lv-param-key")).to_have_text(["path"])
    expect(ask.locator(".lv-param-val")).to_have_text([".env"])
    always = ask.get_by_role("group", name=ALWAYS)
    expect(always.get_by_role("button")).to_have_text(["read .env*"])
    # Leaving one out means nothing with one scope: no hint.
    expect(always).not_to_contain_text("Click one to leave it out")
    ask.get_by_role("button", name="Deny").click()
    idle(page)


def test_approving_by_mouse_runs_the_call_and_leaves_a_badge(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = threading.Event()
    asked(page, site, model, shell("touch m.txt"), Turn(text="Made.", gate=gate))
    sent = decisions(page)
    card(page).get_by_role("button", name="Approve").click()
    expect(card(page)).to_have_count(0)
    expect(page.locator("#prompt")).to_be_focused()
    hears(page, "✓ Approved")
    assert sent[0]["decision"] == "approve"
    assert (sent[0]["remember"], sent[0]["scopes"], sent[0]["reason"]) == (
        False,
        [],
        "",
    )
    row = rows(page).first
    expect(badge(row)).to_have_text("Approved")
    expect(badge(row)).not_to_have_attribute("title", re.compile("."))
    gate.set()
    expect(reply(page)).to_have_text("Made.")
    expect(row.locator(".lv-tool-result")).to_have_text("exit code: 0\n(no output)")
    assert len(sent) == 1
    # A reload draws the same badge, from what the server kept.
    open_app(page, site.url, wait_for_session(page))
    again = rows(page).first
    expect(badge(again)).to_have_text("Approved")
    expect(badge(again)).not_to_have_attribute("title", re.compile("."))


@pytest.mark.parametrize(
    "why, title, result",
    [
        ("use git instead", "Reason: use git instead", ": use git instead"),
        ("", "✕ Denied", "."),
    ],
)
def test_denying_tells_the_model_and_the_row_why(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
    why: str,
    title: str,
    result: str,
) -> None:
    asked(page, site, model, shell("touch d.txt"), Turn(text="Fine."))
    sent = decisions(page)
    ask = card(page)
    ask.get_by_role("textbox", name=REASON).fill(f"  {why}  ")
    ask.get_by_role("button", name="Deny").click()
    expect(card(page)).to_have_count(0)
    expect(reply(page)).to_have_text("Fine.")
    assert sent == [
        {
            "session_id": sent[0]["session_id"],
            "call_id": sent[0]["call_id"],
            "decision": "deny",
            "remember": False,
            "scopes": [],
            "reason": why,
        }
    ]
    denial = f"Tool shell was not approved{result}"
    assert model.results() == [denial]
    row = rows(page).first
    expect(badge(row)).to_have_text("Denied")
    expect(badge(row)).to_have_attribute("title", title)
    expect(row.locator(".lv-tool-result")).to_have_text(denial)
    # A reload reads the call from the history: refused, and why.
    open_app(page, site.url, wait_for_session(page))
    row = rows(page).first
    expect(row.locator(".lv-tool-result")).to_have_text(denial)
    expect(badge(row)).to_have_text("Denied")
    expect(badge(row)).to_have_attribute("title", title)
    expect(card(page)).to_have_count(0)


def test_the_keyboard_decides_from_the_card(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch k1 && mkdir -p k2"), Turn(text="Made."))
    sent = decisions(page)
    ask = card(page)
    expect(ask).to_be_focused()
    # A stray Enter or Space on the card decides nothing.
    page.keyboard.press("Enter")
    page.keyboard.press("Space")
    expect(ask).to_be_visible()
    expect(page.locator("#prompt")).to_have_value("")
    # One Tab reaches the controls, in reading order.
    always = ask.get_by_role("group", name=ALWAYS)
    order = [
        always.get_by_role("checkbox"),
        always.get_by_role("button", name="touch *"),
        always.get_by_role("button", name="mkdir *"),
        ask.get_by_role("textbox", name=REASON),
        ask.get_by_role("button", name="Deny"),
        ask.get_by_role("button", name="Approve"),
    ]
    for control in order:
        page.keyboard.press("Tab")
        expect(control).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(order[-2]).to_be_focused()
    page.keyboard.press("Tab")
    assert sent == []
    page.keyboard.press("Enter")
    expect(ask).to_have_count(0)
    # A keyboard user who decided lands back in the composer.
    expect(page.locator("#prompt")).to_be_focused()
    expect(reply(page)).to_have_text("Made.")
    assert [(d["decision"], d["remember"]) for d in sent] == [("approve", False)]


def test_space_on_the_checkbox_and_a_chip_pick_scopes(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch s1 && mkdir -p s2"), Turn(text="Made."))
    sent = decisions(page)
    ask = card(page)
    always = ask.get_by_role("group", name=ALWAYS)
    box = always.get_by_role("checkbox")
    page.keyboard.press("Tab")
    expect(box).to_be_focused()
    page.keyboard.press("Space")
    expect(box).to_be_checked()
    page.keyboard.press("Tab")
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")  # mkdir * left out
    expect(always.get_by_role("button", name="mkdir *")).to_have_attribute(
        "aria-pressed", "false"
    )
    ask.get_by_role("button", name="Approve").focus()
    page.keyboard.press("Enter")
    expect(reply(page)).to_have_text("Made.")
    assert [(d["remember"], d["scopes"]) for d in sent] == [(True, ["shell:touch"])]


def test_ctrl_enter_in_the_reason_denies_with_it(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch c.txt"), Turn(text="Fine."))
    sent = decisions(page)
    why = card(page).get_by_role("textbox", name=REASON)
    expect(why).to_have_attribute("aria-keyshortcuts", "Meta+Enter Control+Enter")
    why.fill("first line")
    why.press("Enter")  # a plain Enter is a new line
    why.press_sequentially("second line")
    expect(why).to_have_value("first line\nsecond line")
    assert sent == []
    why.press("Control+Enter")
    expect(card(page)).to_have_count(0)
    expect(page.locator("#prompt")).to_be_focused()
    expect(reply(page)).to_have_text("Fine.")
    assert [(d["decision"], d["reason"]) for d in sent] == [
        ("deny", "first line\nsecond line")
    ]


def test_a_draft_in_the_composer_keeps_the_keyboard(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = threading.Event()
    opener = model.fresh()
    model.script(Turn(calls=[("shell", {"command": "touch dr"})], gate=gate))
    open_app(page, site.url)
    send(page, opener)
    expect(page.locator("#transcript")).to_have_attribute("aria-busy", "true")
    prompt = page.locator("#prompt")
    prompt.fill("half a thought")
    gate.set()
    expect(card(page)).to_be_visible()
    expect(page.locator("#sr-alert")).to_have_text("Approval needed: shell")
    expect(prompt).to_be_focused()
    expect(prompt).to_have_value("half a thought")
    card(page).get_by_role("button", name="Deny").click()
    expect(prompt).to_be_focused()
    expect(prompt).to_have_value("half a thought")
    idle(page)


def test_always_allow_picks_scopes_and_a_later_call_needs_no_card(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(
        page,
        site,
        model,
        shell("touch g1 && mkdir -p g2"),
        shell("touch g3"),
        Turn(text="Made."),
    )
    sent = decisions(page)
    always = card(page).get_by_role("group", name=ALWAYS)
    box = always.get_by_role("checkbox")
    touch = always.get_by_role("button", name="touch *")
    mkdir = always.get_by_role("button", name="mkdir *")
    # A chip clicked first picks just itself.
    mkdir.click()
    expect(mkdir).to_have_attribute("aria-pressed", "true")
    expect(touch).to_have_attribute("aria-pressed", "false")
    expect(box).to_be_checked(indeterminate=True)
    mkdir.click()
    expect(box).not_to_be_checked()
    # The box takes them all; a chip then leaves one out.
    box.check()
    expect(touch).to_have_attribute("aria-pressed", "true")
    expect(mkdir).to_have_attribute("aria-pressed", "true")
    mkdir.click()
    expect(mkdir).to_have_attribute("aria-pressed", "false")
    expect(box).to_be_checked(indeterminate=True)
    card(page).get_by_role("button", name="Approve").click()
    expect(reply(page)).to_have_text("Made.")
    assert [(d["remember"], d["scopes"]) for d in sent] == [(True, ["shell:touch"])]
    first, second = rows(page).nth(0), rows(page).nth(1)
    expect(badge(first)).to_have_text("Approved")
    expect(badge(first)).to_have_attribute("title", "Remembering touch")
    # The second touch was covered: it never asked.
    assert len(sent) == 1
    auto = badge(second)
    expect(auto).to_have_text("Auto-approved")
    expect(auto).to_have_attribute(
        "title", "touch is allowed for this chat — click to manage"
    )
    expect(second.locator(".lv-tool-result")).to_have_text("exit code: 0\n(no output)")
    # After a reload: both still say how they were allowed.
    open_app(page, site.url, wait_for_session(page))
    expect(badge(rows(page).nth(0))).to_have_text("Approved")
    auto = badge(rows(page).nth(1))
    expect(auto).to_have_text("Auto-approved")
    expect(auto).to_have_attribute(
        "title", "touch is allowed for this chat — click to manage"
    )


def test_the_grants_dialog_lists_and_revokes_what_is_remembered(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch r1 && mkdir -p r2"), shell("touch r3"))
    card(page).get_by_role("group", name=ALWAYS).get_by_role("checkbox").check()
    card(page).get_by_role("button", name="Approve").click()
    idle(page)
    chat_id = wait_for_session(page)
    expect(badge(rows(page).first)).to_have_attribute(
        "title", "Remembering touch and mkdir"
    )
    page.locator("#transcript details.lv-activity > summary").click()
    auto = page.get_by_role("button", name="Auto-approved")
    auto.click()
    dialog = page.locator("dialog[open]")
    expect(dialog.get_by_role("heading")).to_have_text("Allowed in this chat")
    grants = dialog.get_by_role("listitem")
    expect(grants).to_have_count(2)
    # Saved in the same instant: in either order.
    assert sorted(grants.locator("code").all_text_contents()) == ["mkdir *", "touch *"]
    expect(
        dialog.get_by_text("Nothing is remembered for this chat yet.")
    ).to_be_hidden()
    grants.filter(has_text="mkdir *").get_by_role("button", name="Revoke").click()
    expect(grants.locator("code")).to_have_text(["touch *"])
    scopes = [g["scope"] for g in site.api("GET", f"/api/sessions/{chat_id}/grants")]
    assert scopes == ["shell:touch"]
    grants.get_by_role("button", name="Revoke").click()
    expect(grants).to_have_count(0)
    expect(
        dialog.get_by_text("Nothing is remembered for this chat yet.")
    ).to_be_visible()
    assert site.api("GET", f"/api/sessions/{chat_id}/grants") == []
    dialog.get_by_role("button", name="Close").click()
    expect(dialog).to_have_count(0)
    expect(auto).to_be_focused()


def test_a_slow_decision_takes_the_card_at_once_and_remembers_once_saved(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch w1 && mkdir -p w2"), Turn(text="Made."))
    release = held(page, "**/api/chat/approve")
    card(page).get_by_role("group", name=ALWAYS).get_by_role("checkbox").check()
    card(page).get_by_role("button", name="Approve").click()
    expect(card(page)).to_have_count(0)
    expect(page.locator("#prompt")).to_be_focused()
    expect(page.locator("#transcript")).not_to_contain_text("Remembering")
    release()
    expect(reply(page)).to_have_text("Made.")
    expect(badge(rows(page).first)).to_have_attribute(
        "title", "Remembering touch and mkdir"
    )


def test_a_failed_decision_offers_the_card_again(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch x.txt"), Turn(text="Made."))
    sent = decisions(page)
    page.route("**/api/chat/approve", lambda route: route.abort())
    card(page).get_by_role("button", name="Approve").click()
    expect(page.locator(".lv-toast", has_text=NOT_SENT)).to_have_attribute(
        "role", "alert"
    )
    again = card(page)
    expect(again).to_be_visible()
    expect(again).to_be_focused()
    expect(page.locator("#transcript .lv-tool-approval")).to_have_count(0)
    page.unroute("**/api/chat/approve")
    again.get_by_role("button", name="Approve").click()
    expect(reply(page)).to_have_text("Made.")
    expect(badge(rows(page).first)).to_have_text("Approved")
    assert [d["decision"] for d in sent] == ["approve", "approve"]


def test_a_grant_the_server_could_not_save_is_not_claimed(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch n.txt"), Turn(text="Made."))

    def unsaved(route: Any) -> None:
        answer = route.fetch()
        route.fulfill(response=answer, json={**answer.json(), "remembered": False})

    page.route("**/api/chat/approve", unsaved)
    card(page).get_by_role("group", name=ALWAYS).get_by_role("checkbox").check()
    card(page).get_by_role("button", name="Approve").click()
    expect(
        page.locator(".lv-toast", has_text="Approved, but the grant could not be saved")
    ).to_be_visible()
    expect(reply(page)).to_have_text("Made.")
    expect(badge(rows(page).first)).to_have_text("Approved")
    expect(page.locator("#transcript")).not_to_contain_text("Remembering")


def test_a_decision_the_server_no_longer_waits_on_stays_taken(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch nf.txt"))
    gone = {"detail": {"code": "approval_not_found", "message": "no pending approval"}}
    page.route(
        "**/api/chat/approve", lambda route: route.fulfill(status=404, json=gone)
    )
    with page.expect_response("**/api/chat/approve"):
        card(page).get_by_role("button", name="Approve").click()
    expect(card(page)).to_have_count(0)
    expect(page.locator(".lv-toast", has_text=NOT_SENT)).to_have_count(0)
    page.unroute("**/api/chat/approve")
    page.click("#stop")
    idle(page)


def test_a_reload_while_a_card_waits_asks_again(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch rl.txt"), Turn(text="Made."))
    chat_id = wait_for_session(page)
    open_app(page, site.url, chat_id)
    ask = card(page)
    expect(ask).to_be_visible()
    expect(ask).to_have_count(1)
    expect(ask.locator("pre")).to_have_text("touch rl.txt")
    expect(ask).to_be_focused()
    sent = decisions(page)
    ask.get_by_role("button", name="Approve").click()
    expect(reply(page)).to_have_text("Made.")
    expect(badge(rows(page).first)).to_have_text("Approved")
    assert [d["decision"] for d in sent] == ["approve"]


@pytest.mark.parametrize(
    "button, spoken, word",
    [("Approve", "✓ Approved", "Approved"), ("Deny", "✕ Denied", "Denied")],
)
def test_another_tab_deciding_takes_the_card_here(
    browser: Any,  # noqa: F811
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
    button: str,
    spoken: str,
    word: str,
) -> None:
    gate = threading.Event()
    asked(page, site, model, shell("touch ot.txt"), Turn(text="Made.", gate=gate))
    expect(card(page)).to_be_focused()
    with new_page(browser) as other:
        open_app(other, site.url, wait_for_session(page))
        card(other).get_by_role("button", name=button).click()
        expect(card(other)).to_have_count(0)
    expect(card(page)).to_have_count(0)
    expect(page.locator("#prompt")).to_be_focused()
    hears(page, spoken)
    row = rows(page).first
    expect(badge(row)).to_have_text(word)
    if button == "Deny":
        expect(row.locator(".lv-tool-result")).to_have_text(
            "Tool shell was not approved."
        )
    gate.set()
    expect(reply(page)).to_have_text("Made.")


def test_calls_of_one_turn_ask_one_after_the_other(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    both = [("shell", {"command": "touch one"}), ("shell", {"command": "touch two"})]
    asked(page, site, model, Turn(calls=both), Turn(text="Made."))
    expect(card(page)).to_have_count(1)
    expect(card(page).locator("pre")).to_have_text("touch one")
    card(page).get_by_role("button", name="Approve").click()
    expect(card(page).locator("pre")).to_have_text("touch two")
    expect(card(page)).to_be_focused()  # the composer it went to was empty
    card(page).get_by_role("button", name="Deny").click()
    expect(reply(page)).to_have_text("Made.")
    expect(rows(page)).to_have_count(2)
    expect(badge(rows(page).nth(0))).to_have_text("Approved")
    expect(badge(rows(page).nth(1))).to_have_text("Denied")
    expect(rows(page).nth(1).locator(".lv-tool-result")).to_have_text(
        "Tool shell was not approved."
    )


def test_a_mode_switch_decides_a_waiting_card(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch md.txt"), Turn(text="Made."))
    page.click("#mode-chip")
    menu = page.locator(".lv-mode-menu", has_text="Permission mode")
    menu.get_by_role("menuitemradio", name="Full access").click()
    expect(card(page)).to_have_count(0)
    expect(reply(page)).to_have_text("Made.")
    expect(badge(rows(page).first)).to_have_text("Approved")
    expect(badge(rows(page).first)).to_have_attribute(
        "title", "Decided by the permission mode the chat was switched to"
    )


def test_a_stop_takes_the_waiting_card(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch st.txt"))
    page.click("#stop")
    idle(page)
    expect(card(page)).to_have_count(0)


def test_a_stop_leaves_the_waiting_calls_row_as_stopped(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch sr.txt"))
    page.click("#stop")
    idle(page)
    expect(card(page)).to_have_count(0)
    expect(rows(page)).to_have_count(1)
    expect(rows(page).first).to_have_attribute("data-status", "error")
    expect(badge(rows(page).first)).to_have_text("Stopped")
    expect(rows(page).first.locator(".lv-tool-result")).to_have_text(
        "The run was stopped"
    )


def test_send_now_leaves_the_waiting_call_not_run_not_stopped(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    # The reply to the steer is held, so the announcement is still the card's
    # when it is read.
    gate = threading.Event()
    asked(page, site, model, shell("touch sn.txt"), Turn(text="Read it.", gate=gate))
    page.fill("#prompt", "wait, not that")
    page.keyboard.press("Enter")
    page.locator("#transcript .lv-send-now").click()
    expect(card(page)).to_have_count(0)
    hears(page, "Not run: a new message came first")
    expect(rows(page)).to_have_count(1)
    expect(badge(rows(page).first)).to_have_text("Not run")
    gate.set()
    expect(reply(page)).to_have_text("Read it.")
    idle(page)
    assert "The run was stopped" not in said(page)
    expect(rows(page).first).to_contain_text("a new message arrived")
    # A reload draws the same badge, from what the server kept.
    open_app(page, site.url, wait_for_session(page))
    expect(badge(rows(page).first)).to_have_text("Not run")
    expect(badge(rows(page).first)).to_have_attribute(
        "title", "Not run: a new message came first"
    )


def test_a_failed_decision_keeps_what_the_card_was_given(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    asked(page, site, model, shell("touch kp1 && mkdir -p kp2"), Turn(text="Made."))
    sent = decisions(page)
    ask = card(page)
    always = ask.get_by_role("group", name=ALWAYS)
    ask.get_by_role("textbox", name=REASON).fill("only\nthe touch")
    always.get_by_role("button", name="mkdir *").click()
    page.route("**/api/chat/approve", lambda route: route.abort())

    def as_left() -> None:
        expect(ask.get_by_role("textbox", name=REASON)).to_have_value("only\nthe touch")
        expect(always.get_by_role("button", name="mkdir *")).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(always.get_by_role("button", name="touch *")).to_have_attribute(
            "aria-pressed", "false"
        )
        expect(always.get_by_role("checkbox")).to_be_checked(indeterminate=True)

    with page.expect_event("requestfailed"):
        ask.get_by_role("button", name="Approve").click()
    expect(page.locator(".lv-toast", has_text=NOT_SENT).first).to_be_visible()
    as_left()
    with page.expect_event("requestfailed"):
        ask.get_by_role("textbox", name=REASON).press("Control+Enter")
    as_left()
    page.unroute("**/api/chat/approve")
    ask.get_by_role("button", name="Approve").click()
    expect(reply(page)).to_have_text("Made.")
    assert [(d["decision"], d["scopes"]) for d in sent] == [
        ("approve", ["shell:mkdir"]),
        ("deny", []),
        ("approve", ["shell:mkdir"]),
    ]


def test_the_notice_of_a_card_goes_to_it_in_the_chat_left_scrolled_up(
    page: Any,
    site: Site,
    model: Model,  # noqa: F811
) -> None:
    gate = threading.Event()
    opener = model.fresh()
    model.script(
        Turn(text="".join(f"Line {i}.\n\n" for i in range(60))),
        Turn(calls=shell("touch late").calls, gate=gate),
        Turn(text="Made."),
    )
    open_app(page, site.url)
    send(page, opener)
    expect(reply(page)).to_contain_text("Line 59.")
    idle(page)
    send(page, "and now the command")
    # The reader goes back to the start, then to a view over the chat.
    page.locator("#transcript").hover()
    page.mouse.wheel(0, -5000)
    expect(page.get_by_text("Line 0.")).to_be_in_viewport()
    page.evaluate(
        """() => {
          lovia.registerView('v', { title: 'V', render: (el) => { el.textContent = 'V'; } });
          lovia.openView('v');
        }"""
    )
    gate.set()
    notice = page.locator(".lv-toast", has_text="Needs your approval")
    notice.get_by_role("button", name="Open").click()
    expect(page.locator('[data-part="view"]')).to_be_hidden()
    expect(card(page).get_by_role("button", name="Approve")).to_be_in_viewport()
    card(page).get_by_role("button", name="Approve").click()
    expect(reply(page)).to_have_text("Made.")
