"""Fixes to the page's notices (``ui/toast.js``), each with a test that
failed before it: over a modal dialog a notice can be clicked and its action
used, and one shown before the dialog opened stays on top; an error shows
longer than other notices, and the pointer over a notice or focus in it holds
its timeout; notices sit under the top bar, clear of the composer, centred
on the chat column.

``lovia web`` on a model stub in this process (``_toast_pmcp_site.py``).
Skipped without ``playwright``.
"""

from __future__ import annotations

import re
from typing import Any, Iterator

import pytest

from ._chat_widgets_site import Site, config, serving_site
from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
    new_page,
)
from ._toast_pmcp_site import (
    Model,
    fresh_model,  # noqa: F401  (a fixture)
    model,  # noqa: F401  (a fixture)
    painted_on_top,
    toast,
    toasts,
)

pytestmark = pytest.mark.browser
SETTINGS = "dialog.lv-dialog-xl"
SHOWN = re.compile(r"\blv-show\b")
TIMEOUT = 3200  # ms, the default
ERROR_TIMEOUT = 8000  # ms, an error's default


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("toasts-fixes"), config(model.url)) as s:
        yield s


@pytest.fixture
def live(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811
    """The page loaded, its clock Playwright's but still running."""
    with new_page(browser) as fresh:
        errors: list = []
        fresh.on("pageerror", lambda e: errors.append(str(e)))
        fresh.clock.install()
        load(fresh, site.url)
        yield fresh
        assert errors == []


@pytest.fixture
def page(live: Any) -> Any:
    """The page loaded, its clock paused."""
    # A second ahead: the page's clock runs on until the pause lands, and
    # pausing in its past throws.
    live.clock.pause_at(live.evaluate("() => Date.now()") + 1000)
    return live


def tick(page: Any, ms: int) -> None:
    page.clock.run_for(ms)


def shown(page: Any, text: str) -> None:
    expect(toasts(page).filter(has_text=text)).to_have_class(SHOWN)


def timed_out(page: Any, text: str) -> None:
    expect(toasts(page).filter(has_text=text)).not_to_have_class(SHOWN)


def click_at(page: Any, target: Any) -> None:
    """Click the middle of where ``target`` is drawn, as a person would:
    whatever is on top there gets the click (a locator's own click would
    wait for ``target`` to be clickable)."""
    box = target.bounding_box()
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)


def open_settings(page: Any) -> Any:
    page.click("#settings-btn")
    dialog = page.locator(SETTINGS)
    expect(dialog).to_be_visible()
    return dialog


def ask(page: Any, question: str) -> None:
    """Open the page's own confirm (stacked on any open dialog); its answer
    goes to ``window.__answer``."""
    page.evaluate(
        """async (question) => {
            const main = document.querySelector('script[type=module][src*="js/main.js"]');
            const { confirmDialog } = await import(new URL('ui/dialog.js', main.src).href);
            confirmDialog(question).then((yes) => { window.__answer = yes; });
        }""",
        question,
    )


def holds_notices(dialog: Any) -> bool:
    """Whether the notices' container is in ``dialog``, in the top layer."""
    return dialog.evaluate(
        """(d) => {
            const c = document.getElementById('toast-container');
            return c.parentElement === d && c.matches(':popover-open');
        }"""
    )


def two_dialogs(page: Any) -> tuple:
    """Two modal dialogs of the page's own, ``first`` before ``second`` in
    the document but opened after it: ``first`` is on top."""
    page.evaluate(
        """() => {
            for (const name of ['first', 'second']) {
                const d = document.createElement('dialog');
                d.id = name;
                d.textContent = `The ${name} dialog`;
                document.body.append(d);
            }
            document.getElementById('second').showModal();
            document.getElementById('first').showModal();
        }"""
    )
    return page.locator("#first"), page.locator("#second")


# ---- over a modal dialog -------------------------------------------------------------


def test_a_click_on_a_notice_over_settings_dismisses_it_and_settings_stays(
    live: Any,
) -> None:
    dialog = open_settings(live)
    toast(live, "Saved", timeout=0)
    notice = toasts(live).filter(has_text="Saved")
    expect(notice).to_have_css("opacity", "1")
    click_at(live, notice)
    expect(notice).to_have_count(0)
    expect(dialog).to_be_visible()


def test_an_action_on_a_notice_over_settings_runs(live: Any) -> None:
    dialog = open_settings(live)
    toast(live, "The app was updated", timeout=0, action="Reload")
    notice = toasts(live).filter(has_text="The app was updated")
    expect(notice).to_have_css("opacity", "1")
    click_at(live, notice.get_by_role("button", name="Reload"))
    assert live.evaluate("() => window.__ran") == ["Reload"]
    expect(notice).to_have_count(0)
    expect(dialog).to_be_visible()


def test_notices_follow_the_topmost_dialog_and_come_back_when_it_closes(
    live: Any,
) -> None:
    settings = open_settings(live)
    ask(live, "Delete it?")
    confirm = live.locator("dialog.lv-custom-dialog", has_text="Delete it?")
    expect(confirm).to_be_visible()
    toast(live, "Over the confirm", timeout=0)
    assert holds_notices(confirm)
    notice = toasts(live).filter(has_text="Over the confirm")
    expect(notice).to_have_css("opacity", "1")
    painted_on_top(live, notice)
    click_at(live, notice)
    expect(notice).to_have_count(0)
    expect(confirm).to_be_visible()  # not answered by the click
    assert live.evaluate("() => window.__answer") is None
    # The confirm goes: back in Settings, still usable.
    toast(live, "Still here", timeout=0)
    live.keyboard.press("Escape")
    expect(confirm).to_have_count(0)
    expect(settings).to_be_visible()
    assert holds_notices(settings)
    still = toasts(live).filter(has_text="Still here")
    click_at(live, still)
    expect(still).to_have_count(0)
    expect(settings).to_be_visible()
    # Settings goes: back in the page.
    toast(live, "After", timeout=0)
    live.keyboard.press("Escape")
    expect(settings).to_have_count(0)
    assert live.evaluate(
        """() => {
            const c = document.getElementById('toast-container');
            return c.parentElement === document.body && c.matches(':popover-open');
        }"""
    )
    after = toasts(live).filter(has_text="After")
    click_at(live, after)
    expect(after).to_have_count(0)


def test_a_notice_shown_before_settings_opens_stays_on_top_and_usable(
    live: Any,
) -> None:
    toast(live, "Before", timeout=0, action="Undo")
    notice = toasts(live).filter(has_text="Before")
    expect(notice).to_have_css("opacity", "1")
    dialog = open_settings(live)
    painted_on_top(live, notice)
    click_at(live, notice.get_by_role("button", name="Undo"))
    assert live.evaluate("() => window.__ran") == ["Undo"]
    expect(notice).to_have_count(0)
    expect(dialog).to_be_visible()


def test_notices_go_in_the_dialog_opened_last_not_the_last_in_the_page(
    live: Any,
) -> None:
    first, second = two_dialogs(live)
    toast(live, "Saved", timeout=0)
    assert holds_notices(first)
    notice = toasts(live).filter(has_text="Saved")
    expect(notice).to_have_css("opacity", "1")
    click_at(live, notice)
    expect(notice).to_have_count(0)
    expect(first).to_be_visible()
    expect(second).to_be_visible()


def test_a_menu_goes_in_the_dialog_opened_last_not_the_last_in_the_page(
    live: Any,
) -> None:
    first, _ = two_dialogs(live)
    live.evaluate(
        """async () => {
            const main = document.querySelector('script[type=module][src*="js/main.js"]');
            const { openMenu } = await import(new URL('ui/menu.js', main.src).href);
            openMenu({ x: 40, y: 40 }, [
                { label: 'Rename', onSelect: () => { window.__picked = 'Rename'; } },
            ]);
        }"""
    )
    item = live.get_by_role("menuitem", name="Rename")
    expect(item).to_be_visible()
    assert item.evaluate("(i, d) => d.contains(i)", first.element_handle())
    click_at(live, item)
    assert live.evaluate("() => window.__picked") == "Rename"


def test_a_dialog_taken_out_while_open_leaves_its_notices_shown(live: Any) -> None:
    first, second = two_dialogs(live)
    toast(live, "The app was updated", timeout=0, action="Reload")
    notice = toasts(live).filter(has_text="The app was updated")
    expect(notice).to_have_css("opacity", "1")
    # Removed without close(), as a framework unmounting it would.
    first.evaluate("d => d.remove()")
    expect(notice).to_be_visible()
    assert holds_notices(second)
    second.evaluate("d => d.remove()")
    expect(notice).to_be_visible()
    assert live.evaluate(
        """() => {
            const c = document.getElementById('toast-container');
            return c.parentElement === document.body && c.matches(':popover-open');
        }"""
    )
    click_at(live, notice.get_by_role("button", name="Reload"))
    assert live.evaluate("() => window.__ran") == ["Reload"]
    expect(notice).to_have_count(0)


# ---- how long a notice shows ------------------------------------------------------------


def test_an_error_shows_longer_than_other_notices(page: Any) -> None:
    toast(page, "Broke", type="error")
    toast(page, "Saved")
    tick(page, TIMEOUT + 100)
    timed_out(page, "Saved")
    shown(page, "Broke")
    tick(page, ERROR_TIMEOUT - TIMEOUT - 200)
    shown(page, "Broke")
    tick(page, 200)
    timed_out(page, "Broke")
    # A timeout given still wins.
    toast(page, "Broke fast", type="error", timeout=1000)
    tick(page, 1100)
    timed_out(page, "Broke fast")


def test_the_pointer_over_a_notice_holds_its_timeout(page: Any) -> None:
    toast(page, "Saved")
    tick(page, 2000)
    toasts(page).first.hover()
    tick(page, 60_000)
    shown(page, "Saved")
    page.mouse.move(5, 5)  # away: the rest of its time runs out
    tick(page, TIMEOUT - 2000 - 100)
    shown(page, "Saved")
    tick(page, 200)
    timed_out(page, "Saved")


def test_focus_in_a_notice_holds_its_timeout(page: Any) -> None:
    toast(page, "Chat archived", action="Undo")
    tick(page, 20)
    notice = toasts(page).first
    notice.hover()
    notice.get_by_role("button", name="Undo").focus()
    page.mouse.move(5, 5)  # the pointer goes, focus stays
    tick(page, 60_000)
    shown(page, "Chat archived")
    page.evaluate("() => document.activeElement.blur()")
    tick(page, TIMEOUT - 20 - 100)
    shown(page, "Chat archived")
    tick(page, 200)
    timed_out(page, "Chat archived")


def test_a_notice_updated_under_the_pointer_stays_held(page: Any) -> None:
    toast(page, "Uploading 1 of 3", key="upload")
    tick(page, 20)
    toasts(page).first.hover()
    toast(page, "Uploading 2 of 3", key="upload")
    tick(page, 60_000)
    shown(page, "Uploading 2 of 3")
    page.mouse.move(5, 5)
    tick(page, TIMEOUT + 100)
    timed_out(page, "Uploading 2 of 3")


# ---- where notices show ----------------------------------------------------------------


def boxes_meet(a: dict, b: dict) -> bool:
    return not (
        a["x"] + a["width"] <= b["x"]
        or b["x"] + b["width"] <= a["x"]
        or a["y"] + a["height"] <= b["y"]
        or b["y"] + b["height"] <= a["y"]
    )


def test_on_a_phone_wide_window_notices_clear_the_composer(
    browser: Any,  # noqa: F811
    site: Site,
) -> None:
    context = browser.new_context(
        viewport={"width": 420, "height": 800}, locale="en-US"
    )
    context.set_default_timeout(5000)
    try:
        page = context.new_page()
        load(page, site.url)
        toast(page, "Chat exported", timeout=0)
        toast(
            page, "Couldn’t rename chat — the server said no", type="error", timeout=0
        )
        for n in (0, 1):
            expect(toasts(page).nth(n)).to_have_css("opacity", "1")
        composer = page.locator("#composer").bounding_box()
        topbar = page.locator(".lv-topbar").bounding_box()
        for n in (0, 1):
            box = toasts(page).nth(n).bounding_box()
            assert not boxes_meet(box, composer), (box, composer)
            assert box["y"] >= topbar["y"] + topbar["height"], (box, topbar)
    finally:
        context.close()


def test_on_a_wide_window_notices_sit_under_the_top_bar(live: Any) -> None:
    # At the bottom a long one covered the composer's chips, and the pointer
    # on its way to them held it there.
    toast(live, "Couldn’t change the mode of this chat: Not offered here", type="error")
    notice = toasts(live).first
    expect(notice).to_have_css("opacity", "1")
    box = notice.bounding_box()
    topbar = live.locator(".lv-topbar").bounding_box()
    assert 0 <= box["y"] - (topbar["y"] + topbar["height"]) <= 16, (box, topbar)


def centred_on_the_chat(page: Any) -> None:
    """Wait for the first notice's centre to sit on the chat column's (the
    sidebar and the Files panel slide)."""
    page.wait_for_function(
        """() => {
            const t = document.querySelector('#toast-container .lv-toast');
            const c = document.querySelector('.lv-chat-main');
            const mid = (el) => { const r = el.getBoundingClientRect(); return r.x + r.width / 2; };
            return t && Math.abs(mid(t) - mid(c)) <= 3;
        }"""
    )


def test_notices_centre_on_the_chat_column_not_the_window(
    browser: Any,  # noqa: F811
    site: Site,
) -> None:
    # They sat at the window's centre: at 1280 with the sidebar open, 640,
    # where the chat column's is 776.
    context = browser.new_context(
        viewport={"width": 1280, "height": 800}, locale="en-US"
    )
    context.set_default_timeout(5000)
    try:
        page = context.new_page()
        load(page, site.url)
        expect(page.locator("body")).not_to_have_class(
            re.compile(r"\blv-sidebar-collapsed\b")
        )
        toast(page, "Chat exported", timeout=0)
        expect(toasts(page).first).to_have_css("opacity", "1")
        # The open sidebar moves the chat's centre off the window's: the
        # check below can tell the two apart.
        chat = page.locator(".lv-chat-main").bounding_box()
        assert abs(chat["x"] + chat["width"] / 2 - 1280 / 2) > 50, chat
        centred_on_the_chat(page)
        page.click("#sidebar-collapse")
        expect(page.locator("body")).to_have_class(
            re.compile(r"\blv-sidebar-collapsed\b")
        )
        centred_on_the_chat(page)
        page.click("#files-btn")
        expect(page.locator("#files-panel")).to_be_visible()
        centred_on_the_chat(page)
    finally:
        context.close()
