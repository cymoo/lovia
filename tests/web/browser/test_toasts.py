"""The page's notices (``ui/toast.js``): at most two at a time, which one
gives way, what a key, a repeat, ``timeout: 0`` and an action do, how one
goes, and that they show above an open Settings dialog — plus
``window.lovia.toast``, the extension contract's way to the same notices.

The edge rules are driven through the page's own ``toast()``; a few real
notices (a save in Settings, the new-build notice) show the same rules hold
for what the page raises itself. The page's clock is Playwright's, paused
where a test counts time, so a timeout is stepped through, not waited for.

``lovia web`` on a model stub in this process (``_toast_pmcp_site.py``).
Skipped without ``playwright``.
"""

from __future__ import annotations

import base64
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
    toast,
    toasts,
)

pytestmark = pytest.mark.browser
SETTINGS = "dialog.lv-dialog-xl"
SHOWN = re.compile(r"\blv-show\b")
TIMEOUT = 3200  # ms, the default


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:  # noqa: F811
    with serving_site(tmp_path_factory.mktemp("toasts"), config(model.url)) as s:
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
    pause(live)
    return live


def pause(page: Any) -> None:
    page.clock.pause_at(page.evaluate("() => Date.now()") + 1)


def tick(page: Any, ms: int) -> None:
    page.clock.run_for(ms)


def texts(page: Any) -> list:
    return toasts(page).evaluate_all("ts => ts.map(t => t.firstChild.textContent)")


def gone(page: Any, text: str) -> None:
    """Expect the notice saying ``text`` to go: it fades (a frame, for its
    fade to start), then leaves the page."""
    tick(page, 500)
    expect(toasts(page).filter(has_text=text)).to_have_count(0)


# ---- how many, and which gives way ----------------------------------------------


def test_a_notice_says_its_text_and_its_kind(page: Any) -> None:
    toast(page, "Chat exported")
    toast(page, "Couldn’t rename chat", type="error")
    tick(page, 20)
    info, error = toasts(page).nth(0), toasts(page).nth(1)
    expect(info).to_have_text("Chat exported")
    expect(info).to_have_attribute("role", "status")
    expect(info).to_have_class(re.compile(r"^lv-toast lv-toast-info lv-show$"))
    expect(error).to_have_attribute("role", "alert")
    expect(error).to_have_class(re.compile(r"\blv-toast-error\b"))
    expect(error).to_be_visible()
    toast(page, "Saved", type="success")
    expect(toasts(page).last).to_have_class(re.compile(r"\blv-toast-success\b"))
    expect(toasts(page).last).to_have_attribute("role", "status")
    container = page.locator("#toast-container")
    expect(container).to_have_attribute("aria-live", "polite")
    expect(container).to_have_attribute("popover", "manual")
    assert container.evaluate("c => c.matches(':popover-open')")


def test_at_most_two_show_and_the_oldest_gives_way(page: Any) -> None:
    for text in ("One", "Two", "Three"):
        toast(page, text)
    assert texts(page) == ["Two", "Three"]
    toast(page, "Four")
    assert texts(page) == ["Three", "Four"]


def test_an_ordinary_notice_never_pushes_out_an_error(page: Any) -> None:
    toast(page, "Broke", type="error")
    toast(page, "One")
    toast(page, "Two")
    assert texts(page) == ["Broke", "Two"]


def test_with_two_errors_up_an_ordinary_notice_is_dropped(page: Any) -> None:
    toast(page, "First broke", type="error")
    toast(page, "Second broke", type="error")
    toast(page, "Saved")
    toast(page, "Saved again", type="success")
    assert texts(page) == ["First broke", "Second broke"]
    # Another error pushes out the oldest one.
    toast(page, "Third broke", type="error")
    assert texts(page) == ["Second broke", "Third broke"]


def test_an_error_pushes_out_an_ordinary_notice_first(page: Any) -> None:
    toast(page, "One")
    toast(page, "Broke", type="error")
    toast(page, "Broke again", type="error")
    assert texts(page) == ["Broke", "Broke again"]


# ---- the same notice again --------------------------------------------------------


def test_the_same_text_and_kind_show_once(page: Any) -> None:
    toast(page, "Saved")
    toast(page, "Saved")
    assert texts(page) == ["Saved"]
    toast(page, "Saved", type="error")  # another kind: another notice
    assert texts(page) == ["Saved", "Saved"]
    expect(toasts(page).last).to_have_attribute("role", "alert")


def test_a_keyed_notice_is_never_merged_with_one_of_the_same_text(page: Any) -> None:
    toast(page, "Uploading")
    toast(page, "Uploading", key="upload")
    assert texts(page) == ["Uploading", "Uploading"]
    page.evaluate(
        "() => document.querySelectorAll('.lv-toast').forEach(t => t.click())"
    )
    gone(page, "Uploading")
    # Nor is a plain one merged into a keyed one.
    toast(page, "Saving", key="save")
    toast(page, "Saving")
    assert texts(page) == ["Saving", "Saving"]


def test_a_key_updates_its_notice_in_place(page: Any) -> None:
    toast(page, "Uploading 1 of 3", key="upload")
    tick(page, 20)
    first = toasts(page).first
    first.evaluate("t => { t.dataset.mark = 'first'; }")
    toast(page, "Other")
    toast(page, "Uploading 2 of 3", key="upload")
    assert texts(page) == ["Uploading 2 of 3", "Other"]  # where it was
    expect(toasts(page).first).to_have_attribute("data-mark", "first")
    # Its kind follows the update.
    toast(page, "Upload failed", key="upload", type="error")
    error = toasts(page).first
    expect(error).to_have_text("Upload failed")
    expect(error).to_have_attribute("data-mark", "first")
    expect(error).to_have_attribute("role", "alert")
    expect(error).to_have_class(re.compile(r"^lv-toast lv-toast-error lv-show$"))


def test_an_update_or_a_repeat_starts_the_timeout_again(page: Any) -> None:
    toast(page, "Uploading 1 of 3", key="upload")
    toast(page, "Saved")
    tick(page, TIMEOUT - 400)
    toast(page, "Uploading 2 of 3", key="upload")
    toast(page, "Saved")
    tick(page, 800)  # past the first timeout, not the second
    for text in ("Uploading 2 of 3", "Saved"):
        expect(toasts(page).filter(has_text=text)).to_have_class(SHOWN)
    tick(page, TIMEOUT - 800)
    for text in ("Uploading 2 of 3", "Saved"):
        expect(toasts(page).filter(has_text=text)).not_to_have_class(SHOWN)
    gone(page, "Saved")
    expect(toasts(page)).to_have_count(0)


def test_a_notice_times_out_after_its_timeout(page: Any) -> None:
    toast(page, "Saved")
    toast(page, "Slow", timeout=6000)
    tick(page, TIMEOUT - 100)
    expect(toasts(page).filter(has_text="Saved")).to_have_class(SHOWN)
    tick(page, 200)
    expect(toasts(page).filter(has_text="Saved")).not_to_have_class(SHOWN)
    expect(toasts(page).filter(has_text="Slow")).to_have_class(SHOWN)
    gone(page, "Saved")
    tick(page, 6000 - TIMEOUT - 500)
    expect(toasts(page).filter(has_text="Slow")).not_to_have_class(SHOWN)
    gone(page, "Slow")


# ---- staying until clicked ----------------------------------------------------------


def test_a_click_dismisses_a_notice(page: Any) -> None:
    toast(page, "Saved")
    toast(page, "Broke", type="error")
    tick(page, 20)
    toasts(page).filter(has_text="Broke").click()
    expect(toasts(page).filter(has_text="Broke")).not_to_have_class(SHOWN)
    gone(page, "Broke")
    assert texts(page) == ["Saved"]


def test_timeout_zero_stays_until_clicked(page: Any) -> None:
    toast(page, "Reconnecting", timeout=0)
    tick(page, 60_000)
    sticky = toasts(page).filter(has_text="Reconnecting")
    expect(sticky).to_have_class(SHOWN)
    # Ordinary notices go past it rather than push it out.
    toast(page, "One")
    toast(page, "Two")
    assert texts(page) == ["Reconnecting", "Two"]
    sticky.click()
    gone(page, "Reconnecting")


def test_two_notices_that_stay_drop_an_ordinary_one_but_not_an_error(
    page: Any,
) -> None:
    toast(page, "Stays", timeout=0)
    toast(page, "Stays too", timeout=0)
    toast(page, "Saved")
    assert texts(page) == ["Stays", "Stays too"]
    toast(page, "Broke", type="error")
    assert texts(page) == ["Stays too", "Broke"]


def test_a_key_can_make_its_notice_stay(page: Any) -> None:
    toast(page, "Connecting", key="link")
    toast(page, "Still connecting", key="link", timeout=0)
    tick(page, 60_000)
    expect(toasts(page).filter(has_text="Still connecting")).to_have_class(SHOWN)
    toast(page, "Connected", key="link")  # back to timing out
    tick(page, TIMEOUT + 100)
    gone(page, "Connected")


# ---- a notice with an action ----------------------------------------------------------


def test_an_action_runs_from_its_button_and_dismisses_the_notice(page: Any) -> None:
    toast(page, "Chat archived", action="Undo")
    tick(page, 20)
    notice = toasts(page).first
    button = notice.get_by_role("button", name="Undo")
    expect(button).to_have_class("lv-toast-action")
    expect(button).to_have_attribute("type", "button")
    button.click()
    assert page.evaluate("() => window.__ran") == ["Undo"]
    expect(notice).not_to_have_class(SHOWN)
    gone(page, "Chat archived")


def test_an_action_notice_is_never_merged_or_updated(page: Any) -> None:
    toast(page, "Chat archived", action="Undo")
    toast(page, "Chat archived", action="Undo")
    assert texts(page) == ["Chat archived", "Chat archived"]
    expect(page.locator(".lv-toast-action")).to_have_count(2)
    page.evaluate(
        "() => document.querySelectorAll('.lv-toast').forEach(t => t.click())"
    )
    gone(page, "Chat archived")
    toast(page, "Archiving", key="archive", action="Undo")
    toast(page, "Archived", key="archive")  # would wipe the button
    assert texts(page) == ["Archiving", "Archived"]
    expect(
        toasts(page).filter(has_text="Archiving").get_by_role("button", name="Undo")
    ).to_be_visible()


def test_a_new_build_offers_a_reload_that_stays_until_used(live: Any) -> None:
    def probe(route: Any) -> None:
        if route.request.method == "HEAD":
            route.fulfill(status=404)
        else:
            route.fallback()

    live.route("**/favicon.svg", probe)
    live.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
    notice = toasts(live).filter(has_text="The app was updated")
    expect(notice).to_have_count(1)
    pause(live)
    expect(notice).to_have_text(
        "The app was updated — reload to use the new versionReload"
    )
    tick(live, 60_000)
    expect(notice).to_have_class(SHOWN)
    live.evaluate("() => { window.__before = true; }")
    with live.expect_navigation(wait_until="domcontentloaded"):
        notice.get_by_role("button", name="Reload").click()
    assert live.evaluate("() => window.__before") is None


# ---- above Settings ----------------------------------------------------------------------


def painted_on_top(page: Any, notice: Any) -> None:
    """Expect ``notice`` drawn over everything: a pixel of its pill, on
    screen, is its own background — not dimmed by a dialog's backdrop."""
    expect(notice).to_have_css("opacity", "1")  # faded in
    # The dialog and its backdrop faded in too.
    page.evaluate(
        """() => Promise.all(document.getAnimations()
            .filter(a => a.effect?.getComputedTiming().endTime !== Infinity)
            .map(a => a.finished.catch(() => {})))"""
    )
    box = notice.bounding_box()
    clip = {
        "x": box["x"] + 4,
        "y": box["y"] + 4,
        "width": box["width"] - 8,
        "height": box["height"] - 8,
    }
    png = base64.b64encode(page.screenshot(clip=clip)).decode()
    # Under a backdrop the pill is blurred and tinted: its light text on
    # dark loses its contrast. Drawn on top, both ends are there.
    darkest, lightest = page.evaluate(
        """async (png) => {
            const bitmap = await createImageBitmap(
                await (await fetch('data:image/png;base64,' + png)).blob());
            const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
            const ctx = canvas.getContext('2d');
            ctx.drawImage(bitmap, 0, 0);
            const px = ctx.getImageData(0, 0, bitmap.width, bitmap.height).data;
            let lo = 255, hi = 0;
            for (let i = 0; i < px.length; i += 4) {
                const v = (px[i] + px[i + 1] + px[i + 2]) / 3;
                lo = Math.min(lo, v);
                hi = Math.max(hi, v);
            }
            return [lo, hi];
        }""",
        png,
    )
    assert darkest < 60 and lightest > 220, (darkest, lightest)


def test_a_notice_raised_in_settings_is_drawn_above_it(live: Any) -> None:
    live.click("#settings-btn")
    dialog = live.locator(SETTINGS)
    expect(dialog).to_be_visible()
    assert dialog.evaluate("d => d.matches(':modal')")
    live.get_by_role("tab", name="Assistant", exact=True).click()
    pane = live.locator("#settings-pane")
    pane.get_by_label("Custom instructions").fill("Answer in French.")
    pane.get_by_role("button", name="Save", exact=True).click()
    notice = toasts(live).filter(has_text="Saved — applies from the next run")
    expect(notice).to_have_count(1)
    painted_on_top(live, notice)


def test_window_lovia_toast_is_drawn_above_an_open_dialog(live: Any) -> None:
    live.click("#settings-btn")
    expect(live.locator(SETTINGS)).to_be_visible()
    live.evaluate("() => window.lovia.toast('pong', { type: 'error' })")
    notice = toasts(live).filter(has_text="pong")
    painted_on_top(live, notice)


def test_a_notice_raised_in_settings_lifts_those_shown_before_it_opened(
    live: Any,
) -> None:
    toast(live, "Before", timeout=0)
    expect(toasts(live).first).to_have_css("opacity", "1")
    live.click("#settings-btn")
    expect(live.locator(SETTINGS)).to_be_visible()
    toast(live, "During", timeout=0)
    for text in ("Before", "During"):
        painted_on_top(live, toasts(live).filter(has_text=text))


def test_without_a_dialog_a_notice_is_drawn_on_top(live: Any) -> None:
    # The check above, where nothing covers the notice: it can pass.
    toast(live, "Saved", timeout=0)
    painted_on_top(live, toasts(live).first)


# ---- window.lovia.toast -------------------------------------------------------------------


def test_window_lovia_toast_passes_the_text_and_whether_it_is_an_error(
    page: Any,
) -> None:
    page.evaluate("() => window.lovia.toast(42)")
    page.evaluate("() => window.lovia.toast('Broke', { type: 'error' })")
    number, error = toasts(page).nth(0), toasts(page).nth(1)
    expect(number).to_have_text("42")
    expect(number).to_have_class(re.compile(r"\blv-toast-info\b"))
    expect(error).to_have_attribute("role", "alert")
    page.evaluate("() => window.lovia.toast('Saved', { type: 'success' })")
    expect(toasts(page).last).to_have_class(re.compile(r"\blv-toast-info\b"))


def test_window_lovia_toast_takes_no_key_timeout_or_action(page: Any) -> None:
    page.evaluate(
        """() => {
            window.lovia.toast('One', { key: 'k' });
            window.lovia.toast('Two', { key: 'k', timeout: 0,
                action: { label: 'Go', run() {} } });
        }"""
    )
    assert texts(page) == ["One", "Two"]  # not one notice updated
    expect(page.locator(".lv-toast-action")).to_have_count(0)
    tick(page, TIMEOUT + 100)
    expect(toasts(page).filter(has_text="Two")).not_to_have_class(SHOWN)
