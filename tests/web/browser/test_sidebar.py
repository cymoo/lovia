"""The chat sidebar in a real browser: chats grouped by the folder they work
in, folding and paging those groups, the view menu (one list, the archive),
the filter, opening and starting chats, and what other clients change while
the page is open. A chat's "⋯" actions are in ``test_sidebar_actions.py``,
running chats in ``test_sidebar_runs.py``; both use the helpers here.

These drive a real ``lovia web`` (no model is ever called) with Chromium and
assert only what a user sees, so they hold across a rewrite of the sidebar's
code. Each test seeds the chats it needs into the server's database, after
deleting every chat the one before left. Skipped without ``playwright``
(``_harness.py`` says what runs where).
"""

from __future__ import annotations

import contextlib
import datetime
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Iterator


def seed(db: str, spec: str) -> None:
    """Write the chats ``spec`` (a JSON file) lists into ``db``: each with
    one exchange, its folder, and when it was last active. Runs under the
    server's interpreter."""
    import asyncio
    import sqlite3

    from lovia.transcript import AssistantTextEntry, InputEntry
    from lovia.web.store import ChatStore

    chats = json.loads(Path(spec).read_text())

    async def write() -> None:
        store = ChatStore.sqlite(db)
        for c in chats:
            entries = [
                InputEntry(role="user", content=f"Question about {c['title']}"),
                AssistantTextEntry(content=f"Answer about {c['title']}."),
            ]
            await store.session.append(c["id"], entries, run_id=f"run-{c['id']}")
            await store.upsert(
                c["id"], agent="lovia", title=c["title"], workspace_root=c["root"]
            )
            if c["pinned"]:
                await store.set_pinned(c["id"], True)
            if c["archived"]:
                await store.set_archived(c["id"], True)

    asyncio.run(write())
    with sqlite3.connect(db) as con:  # the order the list sorts by
        for c in chats:
            con.execute(
                "UPDATE chat_sessions SET updated_at = ? WHERE id = ?",
                (c["at"], c["id"]),
            )


if __name__ == "__main__":  # the seeding half, under the server's interpreter
    seed(*sys.argv[2:4])
    sys.exit(0)


import pytest  # noqa: E402  (not needed by the seeding half)

from ._harness import (  # noqa: E402
    AUTH,
    browser,  # noqa: F401  (a fixture)
    expect,
    held,
    load,
    new_page,
    server_python,
    serving,
)

pytestmark = pytest.mark.browser
LIST = "#sessions-list"
TITLE = "#chat-title"


class Site:
    """The server, its folders, and a way to put chats in it."""

    def __init__(self, url: str, root: Path) -> None:
        self.url, self.root = url, root
        self.home = root / "home"
        # As the server names them: the resolved paths.
        self.folders = {
            "ws": str((root / "ws").resolve()),
            "other": str((root / "other").resolve()),
            "general": str((self.home / "workspace").resolve()),
            "gone": str((root / "gone").resolve()),  # on no list
            None: None,
        }

    def api(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.url + path.lstrip("/"),
            data=data,
            method=method,
            headers={"Content-Type": "application/json", **AUTH},
        )
        with urllib.request.urlopen(req, timeout=10) as res:
            return json.loads(res.read() or b"null")

    def chats(self, *chats: dict[str, Any], now: float | None = None) -> dict[str, str]:
        """Replace every chat with ``chats``, each active ``age`` seconds
        before ``now`` (default: the real time); returns their ids by title."""
        self.api("DELETE", "/api/sessions")
        now = time.time() if now is None else now
        spec = [
            {
                "id": f"{i + 1:032x}",
                "root": self.folders[c.get("where", "ws")],
                "at": now - c.get("age", i),
                "pinned": c.get("pinned", False),
                "archived": c.get("archived", False),
                "title": c["title"],
            }
            for i, c in enumerate(chats)
        ]
        path = self.root / "spec.json"
        path.write_text(json.dumps(spec))
        db = str(self.home / "lovia.db")
        subprocess.run([server_python(), __file__, "--seed", db, str(path)], check=True)
        return {c["title"]: c["id"] for c in spec}


def chat(title: str, **kw: Any) -> dict[str, Any]:
    return {"title": title, **kw}


@contextlib.contextmanager
def serving_site(root: Path, model_url: str) -> Iterator[Site]:
    """``lovia web`` launched in ``ws``, with ``other`` added to its folders,
    on a model at ``model_url``."""
    for d in ("home", "ws", "other", "gone"):
        (root / d).mkdir()
    model = {
        "id": "stub",
        "name": "stub",
        "model": "stub",
        "flavor": "openai",
        "base_url": model_url,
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
    (root / "home" / "config.json").write_text(json.dumps(config))

    def command(port: int) -> list[str]:
        home = str(root / "home")
        return [
            "-m",
            "lovia.web",
            "--port",
            str(port),
            "--home",
            home,
            str(root / "ws"),
        ]

    with serving(command, root) as url:
        s = Site(url, root)
        s.api("POST", "/api/workspaces", {"path": s.folders["other"]})
        yield s


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    # The model is never called: no test here sends a message.
    with serving_site(tmp_path_factory.mktemp("sidebar"), "http://127.0.0.1:9/v1") as s:
        yield s


# Notes when the page's lifecycle stream is open (what another client does
# reaches the page only from then on), and counts the chat lists asked for and
# not yet read: the page refetches its list on its own (the stream opening,
# an event), and one still on its way may land after anything a test does.
EVENTS_OPEN = """(() => {
  window.__listsOut = 0;
  const fetch0 = window.fetch;
  window.fetch = function (input, init) {
    const answer = fetch0.call(this, input, init);
    const url = String(input instanceof Request ? input.url : input);
    if (/\\/api\\/sessions\\?/.test(url)) {
      window.__listsOut += 1;
      answer
        .then((res) => res.clone().text())
        .catch(() => {})
        .finally(() => { window.__listsOut -= 1; });
    }
    return answer;
  };
  const Base = window.EventSource;
  if (!Base) return;
  window.EventSource = class extends Base {
    constructor(...args) {
      super(...args);
      this.addEventListener('open', () => { window.__eventsOpen = true; });
    }
  };
})();"""


@pytest.fixture
def page(browser: Any, site: Site) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        fresh.add_init_script(EVENTS_OPEN)
        yield fresh


def open_app(page: Any, site: Site, session: str | None = None) -> None:
    load(page, site.url + (f"?session={session}" if session else ""))


def settle(page: Any) -> None:
    """Give the page's handlers their turn (a dialog's close event, say)."""
    page.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => setTimeout(r, 50)))"
    )


def lists_in(page: Any) -> None:
    """Wait until every chat list the page asked for has come in and been
    drawn: none can land later over what a test does next."""
    page.wait_for_function("() => window.__listsOut === 0")
    settle(page)


def events_open(page: Any) -> None:
    """Wait for the lifecycle stream to be open and the list the page
    refetches on opening it to be in."""
    page.wait_for_function("() => window.__eventsOpen === true")
    lists_in(page)


def exact(text: str) -> re.Pattern[str]:
    return re.compile(f"^{re.escape(text)}$")


def group(page: Any, name: str) -> Any:
    """A folder's group (or Pinned, or Not linked) by the name it shows."""
    name_el = page.locator(".lv-ws-group-name", has_text=exact(name))
    return page.locator(f"{LIST} section.lv-ws-group").filter(has=name_el)


def row(page: Any, title: str) -> Any:
    title_el = page.locator(".lv-session-title", has_text=exact(title))
    return page.locator(f"{LIST} .lv-session-item").filter(has=title_el)


def titles(scope: Any) -> Any:
    return expect(scope.locator(".lv-session-title"))


def row_menu(page: Any, title: str) -> Any:
    item = row(page, title)
    item.hover()
    item.locator(".lv-session-more").click()
    return page.locator(".lv-popup-menu")


def item(page: Any, label: str) -> Any:
    """An open menu's item, by its exact label ("Pin" is not "Unpin")."""
    return page.locator(".lv-popup-menu").get_by_role(
        "menuitem", name=label, exact=True
    )


def pick(page: Any, label: str) -> None:
    item(page, label).click()


def view_menu(page: Any, label: str) -> None:
    page.locator('[data-part="sessions-label"]').get_by_role(
        "button", name="View"
    ).click()
    page.locator(".lv-popup-menu").get_by_role("menuitemradio", name=label).click()


def dialog(page: Any) -> Any:
    return page.locator("dialog[open]")


def active_row(page: Any) -> Any:
    return page.locator(f"{LIST} .lv-session-item.lv-active .lv-session-title")


ACTIVE = re.compile(r"\blv-active\b")


# ---- groups ----------------------------------------------------------------


def test_chats_are_grouped_by_folder_pinned_first_and_unlinked_last(
    page: Any, site: Site
) -> None:
    site.chats(
        chat("Plan the release", where="ws", age=20),
        chat("Fix the build", where="ws", age=10),
        chat("Draft a poem", where="general", age=40),
        chat("Other work", where="other", age=5),
        chat("Pinned notes", where="other", pinned=True, age=60),
        chat("Old chat", where=None, age=70),
        chat("Lost folder", where="gone", age=1),
        chat("Put away", archived=True),
    )
    open_app(page, site)
    label = page.locator('[data-part="sessions-label"] .lv-section-label-text')
    expect(label).to_have_text("Workspaces")
    names = page.locator(f"{LIST} .lv-ws-group-name")
    # The launch folder first, the rest by their latest chat, chats that
    # work in no folder yet last; a folder no longer listed is not shown.
    expect(names).to_have_text(["Pinned", "ws", "other", "Chats", "Not linked"])
    titles(group(page, "Pinned")).to_have_text(["Pinned notes"])
    titles(group(page, "ws")).to_have_text(["Fix the build", "Plan the release"])
    titles(group(page, "other")).to_have_text(["Other work"])
    titles(group(page, "Chats")).to_have_text(["Draft a poem"])
    titles(group(page, "Not linked")).to_have_text(["Old chat"])
    # A pinned chat names its folder; Not linked offers to link its chats.
    expect(row(page, "Pinned notes")).to_contain_text("other")
    expect(
        group(page, "Not linked").get_by_role("button", name="Link…")
    ).to_be_visible()
    expect(row(page, "Lost folder")).to_have_count(0)
    expect(row(page, "Put away")).to_have_count(0)


def test_an_empty_folder_says_so(page: Any, site: Site) -> None:
    site.chats(chat("Only here", where="ws"))
    open_app(page, site)
    expect(group(page, "other")).to_contain_text("No chats yet")
    expect(group(page, "other").locator(".lv-session-item")).to_have_count(0)


def test_a_folded_group_hides_its_chats_and_stays_folded(page: Any, site: Site) -> None:
    ids = site.chats(chat("Inside", where="other"), chat("Elsewhere", where="ws"))
    open_app(page, site, ids["Inside"])
    toggle = group(page, "other").locator(".lv-ws-group-toggle")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(row(page, "Inside")).to_have_count(0)
    expect(row(page, "Elsewhere")).to_be_visible()
    # Folded, its heading says the open chat is inside.
    head = group(page, "other").locator(".lv-ws-group-head")
    expect(head).to_have_class(re.compile(r"\blv-current\b"))
    page.reload(wait_until="domcontentloaded")
    page.evaluate("() => window.lovia.ready")
    toggle = group(page, "other").locator(".lv-ws-group-toggle")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(row(page, "Inside")).to_have_count(0)
    toggle.click()
    expect(row(page, "Inside")).to_be_visible()
    expect(row(page, "Inside")).to_have_class(ACTIVE)


def test_a_group_shows_five_chats_then_more_on_request(page: Any, site: Site) -> None:
    names = [f"Busy {n}" for n in range(1, 8)]  # newest first
    site.chats(*(chat(n, where="ws", age=i) for i, n in enumerate(names)))
    open_app(page, site)
    ws = group(page, "ws")
    titles(ws).to_have_text(names[:5])
    expect(ws.get_by_role("button", name="Show less")).to_have_count(0)
    ws.get_by_role("button", name="Show more").click()
    titles(ws).to_have_text(names)
    expect(ws.get_by_role("button", name="Show more")).to_have_count(0)
    ws.get_by_role("button", name="Show less").click()
    titles(ws).to_have_text(names[:5])
    expect(ws.get_by_role("button", name="Show more")).to_be_visible()


def test_a_groups_new_chat_button_starts_a_chat_in_that_folder(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("In ws", where="ws"))
    open_app(page, site, ids["In ws"])
    expect(page.locator(TITLE)).to_have_text("In ws")
    group(page, "other").get_by_role("button", name="New chat in “other”").click()
    expect(page.locator(TITLE)).to_have_text("New chat")
    expect(active_row(page)).to_have_count(0)
    expect(page.locator("#workspace-chip")).to_contain_text("other")
    assert "session=" not in page.url


# ---- the view menu -----------------------------------------------------------


def test_one_list_view_orders_by_date_names_folders_and_is_kept(
    page: Any, site: Site
) -> None:
    # The date headings follow the page's clock, held at a noon (in this
    # machine's time zone, the browser's too): no midnight falls in the test.
    noon = datetime.datetime(2026, 6, 15, 12, 0)
    page.clock.set_fixed_time(noon)
    day = 86400
    site.chats(
        chat("Fresh", where="ws", age=5),
        chat("From yesterday", where="other", age=day),
        chat("Last month", where="general", age=40 * day),
        chat("Kept at hand", where="ws", pinned=True, age=3 * day),
        now=noon.timestamp(),
    )
    open_app(page, site)
    view_menu(page, "One list")
    label = page.locator('[data-part="sessions-label"] .lv-section-label-text')
    expect(label).to_have_text("Chats")
    expect(page.locator(f"{LIST} .lv-ws-group")).to_have_count(0)
    headings = page.locator(f"{LIST} .lv-session-group")
    expect(headings).to_have_text(["Pinned", "Today", "Yesterday", "Older"])
    titles(page.locator(LIST)).to_have_text(
        ["Kept at hand", "Fresh", "From yesterday", "Last month"]
    )
    expect(row(page, "From yesterday")).to_contain_text("other")
    expect(row(page, "Last month")).to_contain_text("Chats")
    page.reload(wait_until="domcontentloaded")
    page.evaluate("() => window.lovia.ready")
    expect(headings).to_have_text(["Pinned", "Today", "Yesterday", "Older"])
    view_menu(page, "Workspace")
    expect(page.locator(f"{LIST} .lv-ws-group-name").first).to_have_text("Pinned")
    expect(label).to_have_text("Workspaces")


def test_the_archive_view_lists_archived_chats_and_is_not_kept(
    page: Any, site: Site
) -> None:
    site.chats(chat("In use"), chat("Put away", archived=True))
    open_app(page, site)
    view_menu(page, "Archived")
    label = page.locator('[data-part="sessions-label"] .lv-section-label-text')
    expect(label).to_have_text("Archived")
    titles(page.locator(LIST)).to_have_text(["Put away"])
    row_menu(page, "Put away")
    expect(item(page, "Unarchive")).to_be_visible()
    page.keyboard.press("Escape")
    page.reload(wait_until="domcontentloaded")
    page.evaluate("() => window.lovia.ready")
    expect(label).to_have_text("Workspaces")
    titles(page.locator(LIST)).to_have_text(["In use"])


def test_an_empty_archive_says_so(page: Any, site: Site) -> None:
    site.chats(chat("In use"))
    open_app(page, site)
    view_menu(page, "Archived")
    expect(page.locator(LIST)).to_have_text("No archived chats.")


def test_a_late_archive_list_is_not_drawn_after_going_back(
    page: Any, site: Site
) -> None:
    site.chats(chat("In use"), chat("Put away", archived=True))
    open_app(page, site)
    release = held(page, "**/api/sessions?*archived=true*")
    with page.expect_request("**/api/sessions?*archived=true*"):
        view_menu(page, "Archived")
    view_menu(page, "Current chats")
    titles(page.locator(LIST)).to_have_text(["In use"])
    release()
    titles(page.locator(LIST)).to_have_text(["In use"])
    label = page.locator('[data-part="sessions-label"] .lv-section-label-text')
    expect(label).to_have_text("Workspaces")


# ---- the filter ------------------------------------------------------------


def test_the_filter_lists_matches_flat_with_their_folders(
    page: Any, site: Site
) -> None:
    site.chats(
        chat("Report draft", where="ws", age=1),
        chat("Report numbers", where="other", age=2),
        chat("Report archived", where="ws", archived=True, age=3),
        chat("Report lost", where="gone", age=4),
        chat("Holiday", where="ws", age=5),
    )
    open_app(page, site)
    search = page.get_by_role("searchbox", name="Search chats")
    search.fill("report")
    search.press("Enter")
    expect(page.locator(f"{LIST} .lv-ws-group")).to_have_count(0)
    titles(page.locator(LIST)).to_have_text(
        ["Report draft", "Report numbers", "Report archived", "Report lost"]
    )
    expect(row(page, "Report numbers")).to_contain_text("other")
    expect(row(page, "Report archived")).to_contain_text("Archived")
    label = page.locator('[data-part="sessions-label"] .lv-section-label-text')
    expect(label).to_have_text("Chats")
    search.fill("nothing like it")
    search.press("Enter")
    expect(page.locator(LIST)).to_have_text("No matching chats.")
    search.fill("")
    search.press("Enter")
    expect(label).to_have_text("Workspaces")
    titles(group(page, "ws")).to_have_text(["Report draft", "Holiday"])


def test_the_filter_applies_while_typing(page: Any, site: Site) -> None:
    site.chats(chat("Apples"), chat("Pears"))
    open_app(page, site)
    page.get_by_role("searchbox", name="Search chats").press_sequentially("pear")
    titles(page.locator(LIST)).to_have_text(["Pears"])


def test_ctrl_k_focuses_the_filter(page: Any, site: Site) -> None:
    site.chats(chat("Anything"))
    open_app(page, site)
    page.keyboard.press("Control+k")
    expect(page.get_by_role("searchbox", name="Search chats")).to_be_focused()


def test_a_late_answer_to_an_older_query_is_not_drawn(page: Any, site: Site) -> None:
    site.chats(chat("Alpha one"), chat("Beta two"))
    open_app(page, site)
    search = page.get_by_role("searchbox", name="Search chats")
    release = held(page, "**/api/sessions?q=alpha*")
    with page.expect_request("**/api/sessions?q=alpha*"):
        search.fill("alpha")
        search.press("Enter")
    search.fill("beta")
    search.press("Enter")
    titles(page.locator(LIST)).to_have_text(["Beta two"])
    release()
    titles(page.locator(LIST)).to_have_text(["Beta two"])


# ---- load more ---------------------------------------------------------------


def test_one_list_loads_fifty_then_more(page: Any, site: Site) -> None:
    site.chats(*(chat(f"Chat {n:02d}", age=n) for n in range(55)))
    open_app(page, site)
    view_menu(page, "One list")
    rows = page.locator(f"{LIST} .lv-session-item")
    expect(rows).to_have_count(50)
    more = page.locator(LIST).get_by_role("button", name="Load more")
    more.click()
    expect(rows).to_have_count(55)
    expect(rows.last).to_contain_text("Chat 54")
    expect(more).to_have_count(0)


# ---- opening and starting chats ----------------------------------------------


def test_clicking_a_chat_opens_it_and_marks_it(page: Any, site: Site) -> None:
    ids = site.chats(chat("First"), chat("Second"))
    open_app(page, site)
    expect(active_row(page)).to_have_count(0)
    row(page, "Second").locator(".lv-session-main").click()
    expect(page.locator(TITLE)).to_have_text("Second")
    expect(page.locator("#transcript")).to_contain_text("Question about Second")
    expect(active_row(page)).to_have_text("Second")
    assert f"session={ids['Second']}" in page.url
    row(page, "First").locator(".lv-session-main").click()
    expect(page.locator(TITLE)).to_have_text("First")
    expect(active_row(page)).to_have_text("First")
    expect(row(page, "Second")).not_to_have_class(ACTIVE)


def test_the_chat_in_the_address_is_open_and_marked_after_a_reload(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("First"), chat("Second"))
    open_app(page, site, ids["Second"])
    expect(page.locator(TITLE)).to_have_text("Second")
    expect(active_row(page)).to_have_text("Second")


def test_new_chat_leaves_the_open_one(page: Any, site: Site) -> None:
    ids = site.chats(chat("Open one"))
    open_app(page, site, ids["Open one"])
    expect(page.locator("#chat-menu-btn")).to_be_visible()
    page.get_by_role("button", name="New chat", exact=True).first.click()
    expect(page.locator(TITLE)).to_have_text("New chat")
    expect(active_row(page)).to_have_count(0)
    expect(page.locator("#chat-menu-btn")).to_be_hidden()
    expect(page.locator("#prompt")).to_be_focused()
    assert "session=" not in page.url
    titles(page.locator(LIST)).to_have_text(["Open one"])  # still listed


def test_a_chat_the_server_does_not_have_opens_as_a_new_chat(
    page: Any, site: Site
) -> None:
    site.chats(chat("Real"))
    open_app(page, site, "f" * 32)
    expect(page.locator(TITLE)).to_have_text("New chat")
    expect(active_row(page)).to_have_count(0)
    expect(page.locator("#chat-menu-btn")).to_be_hidden()
    assert "session=" not in page.url


def test_a_late_chat_is_not_drawn_over_the_one_opened_after_it(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Slow one"), chat("Quick one"))
    open_app(page, site)
    release = held(page, f"**/api/sessions/{ids['Slow one']}")
    with page.expect_request(f"**/api/sessions/{ids['Slow one']}"):
        row(page, "Slow one").locator(".lv-session-main").click()
    row(page, "Quick one").locator(".lv-session-main").click()
    expect(page.locator("#transcript")).to_contain_text("Question about Quick one")
    release()
    expect(page.locator(TITLE)).to_have_text("Quick one")
    expect(page.locator("#transcript")).to_contain_text("Question about Quick one")
    expect(page.locator("#transcript")).not_to_contain_text("Slow one")
    expect(active_row(page)).to_have_text("Quick one")
    assert f"session={ids['Quick one']}" in page.url


# ---- what another client changes -------------------------------------------


def test_a_rename_elsewhere_shows_in_the_row_and_the_header(
    page: Any, site: Site
) -> None:
    ids = site.chats(chat("Before"), chat("Unrelated"))
    open_app(page, site, ids["Before"])
    events_open(page)
    # No list can be fetched: only the rename's own event can carry the news.
    page.route("**/api/sessions?*", lambda route: route.abort())
    site.api("PATCH", f"/api/sessions/{ids['Before']}", {"title": "After"})
    expect(row(page, "After")).to_be_visible()
    expect(page.locator(TITLE)).to_have_text("After")
    expect(row(page, "Unrelated")).to_be_visible()


def test_a_chat_created_elsewhere_appears(page: Any, site: Site) -> None:
    ids = site.chats(chat("Original"))
    open_app(page, site, ids["Original"])
    events_open(page)
    titles(page.locator(LIST)).to_have_text(["Original"])
    site.api("POST", f"/api/sessions/{ids['Original']}/fork", {})
    titles(page.locator(LIST)).to_have_text(["Original", "Original"])
    expect(page.locator(TITLE)).to_have_text("Original")
    expect(active_row(page)).to_have_count(1)
