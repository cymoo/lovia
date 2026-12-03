"""The session sidebar in a real browser: renames that race the chat list.
Found in review of the sidebar's move to Preact (#657); the tests that pin
the sidebar as it was are ``test_sidebar*.py``.

Same server and seeding as ``test_sidebar.py``; no model is ever called.
Skipped without ``playwright``.
"""

from __future__ import annotations

from typing import Any, Callable, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    new_page,
)
from .test_sidebar import (
    EVENTS_OPEN,
    LIST,
    TITLE,
    Site,
    chat,
    events_open,
    group,
    lists_in,
    open_app,
    row,
    serving_site,
    settle,
    titles,
)
from .test_sidebar_runs import RUNNING, Model, start_run

pytestmark = pytest.mark.browser

# Counts the page's `session_retitled` events as they arrive.
RETITLED = """(() => {
  window.__retitled = 0;
  const Base = window.EventSource;
  if (!Base) return;
  window.EventSource = class extends Base {
    constructor(...args) {
      super(...args);
      this.addEventListener('session_retitled', () => { window.__retitled += 1; });
    }
  };
})();"""


@pytest.fixture(scope="module")
def model() -> Iterator[Model]:
    m = Model()
    yield m
    m.gate.set()
    m.server.shutdown()


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory, model: Model) -> Iterator[Site]:
    root = tmp_path_factory.mktemp("sidebar-rewrite")
    with serving_site(root, model.url) as s:
        yield s


@pytest.fixture(autouse=True)
def held_model(model: Model) -> Iterator[None]:
    model.gate.clear()
    yield
    model.gate.set()  # no run outlives its test


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        fresh.add_init_script(RETITLED)
        yield fresh


def answered_late(
    page: Any, pattern: str
) -> tuple[Callable[[], None], Callable[[], None]]:
    """Let every request matching ``pattern`` reach the server at once, but
    hand its answer to the page only on ``release()``: an answer made before
    what the test does next, arriving after it. ``answered()`` waits until
    the server has answered one."""
    waiting: list[Any] = []
    released = False

    def handle(route: Any) -> None:
        res = route.fetch()
        if released:  # its turn came after release(): nothing to hold it for
            route.fulfill(response=res)
        else:
            waiting.append((route, res, res.body()))

    page.route(pattern, handle)

    def answered() -> None:
        for _ in range(500):  # each round trip lets the page's routes run
            if waiting:
                return
            page.evaluate("() => 0")
        raise AssertionError(f"nothing asked for {pattern}")

    def release() -> None:
        nonlocal released
        assert waiting, f"nothing asked for {pattern}: the test proves nothing"
        released = True
        while waiting:
            route, res, body = waiting.pop(0)
            route.fulfill(response=res, body=body)
        settle(page)

    return answered, release


# The run dot is drawn right after the title: the title shrinks to its text.
# Its box and its text's, and the dot's left edge (the ::after, measured as
# the space between the title and what follows it).
TITLE_AND_DOT = """(item) => {
  const title = item.querySelector('.lv-session-title');
  const text = document.createRange();
  text.selectNodeContents(title);
  const next = item.querySelector('.lv-session-age, .lv-session-folder');
  return {
    title: title.getBoundingClientRect().right,
    text: text.getBoundingClientRect().right,
    next: next.getBoundingClientRect().left,
  };
}"""


def test_a_run_on_a_drawn_row_puts_its_dot_after_the_title(
    page: Any, site: Site, model: Model
) -> None:
    ids = site.chats(chat("Working", age=60), chat("Watching", age=30))
    open_app(page, site, ids["Watching"])
    events_open(page)
    item = row(page, "Working")
    before = item.evaluate(TITLE_AND_DOT)
    assert before["title"] > before["text"] + 20  # idle: the title fills the row
    sent = start_run(site, ids["Working"])
    expect(item).to_have_class(RUNNING)
    lists_in(page)
    box = item.evaluate(TITLE_AND_DOT)
    # The title ends where its text does; the dot, then a gap, then the age.
    assert box["title"] <= box["text"] + 1, box
    assert box["next"] - box["title"] > 20, box
    model.gate.set()
    assert sent.answer()[0] == 200
    expect(item).not_to_have_class(RUNNING)


def test_focus_follows_show_more_and_show_less(page: Any, site: Site) -> None:
    names = [f"Busy {n}" for n in range(1, 8)]  # newest first; a page is five
    site.chats(*(chat(n, where="ws", age=i) for i, n in enumerate(names)))
    open_app(page, site)
    ws = group(page, "ws")
    more = ws.get_by_role("button", name="Show more")
    less = ws.get_by_role("button", name="Show less")
    more.focus()
    page.keyboard.press("Enter")  # all seven: no more to show
    titles(ws).to_have_text(names)
    expect(less).to_be_focused()
    page.keyboard.press("Space")  # back to the first page
    titles(ws).to_have_text(names[:5])
    expect(more).to_be_focused()
    more.click()
    titles(ws).to_have_text(names)
    expect(less).to_be_focused()


def test_a_list_answered_after_a_rename_keeps_the_new_title(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Before"), chat("Unrelated"))
    open_app(page, site, ids["Before"])
    events_open(page)
    answered, release = answered_late(page, "**/api/sessions?*")
    # A chat created elsewhere: the page asks for the list, which the server
    # answers while the chat is still called "Before".
    site.api("POST", f"/api/sessions/{ids['Unrelated']}/fork", {})
    answered()
    site.api("PATCH", f"/api/sessions/{ids['Before']}", {"title": "After"})
    expect(row(page, "After")).to_be_visible()
    expect(page.locator(TITLE)).to_have_text("After")
    release()
    lists_in(page)
    expect(row(page, "Unrelated")).to_have_count(2)
    expect(row(page, "Before")).to_have_count(0)
    expect(row(page, "After")).to_be_visible()
    expect(page.locator(TITLE)).to_have_text("After")


def test_a_rename_before_the_first_list_draws_nothing_until_it_lands(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Renamed early"), chat("Other"))
    release = held(page, "**/api/sessions?*")
    page.goto(site.url, wait_until="domcontentloaded")
    page.wait_for_function("() => window.__eventsOpen === true")
    site.api("PATCH", f"/api/sessions/{ids['Renamed early']}", {"title": "Early name"})
    page.wait_for_function("() => window.__retitled > 0")
    settle(page)
    # No list yet: nothing to say about the chats ("No chats yet" would be a guess).
    expect(page.locator(f"{LIST} > *")).to_have_count(0)
    label = page.locator('[data-part="sessions-label"]')
    expect(label).to_have_text("Chats")
    expect(label.locator(".lv-section-label-tools")).to_have_count(0)
    release()
    page.evaluate("() => window.lovia.ready")
    expect(row(page, "Early name")).to_be_visible()
    expect(row(page, "Other")).to_be_visible()
    expect(label.locator(".lv-section-label-text")).to_have_text("Workspaces")
