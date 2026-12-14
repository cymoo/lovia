"""The page's extension contract in a real browser: a deployer's script and
template (example 33's, which draws its view with a component framework of
its own) keep working, and every ``window.lovia`` registry does what
``lovia.d.ts`` says. What a rewrite of the page's own code must not break.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterator

import pytest

from ._harness import (
    browser,  # noqa: F401  (a fixture)
    expect,
    load,
    new_page,
    serving,
)

pytestmark = pytest.mark.browser
CHAT = "d" * 32  # extension_app.py's seeded chat
APP = Path(__file__).with_name("extension_app.py")


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    root = tmp_path_factory.mktemp("extensions")
    with serving(lambda port: [str(APP), str(port), str(root / "chat.db")], root) as u:
        yield u


@pytest.fixture
def page(browser: Any, url: str) -> Iterator[Any]:  # noqa: F811  (the fixture)
    with new_page(browser) as fresh:
        load(fresh, f"{url}?session={CHAT}")
        yield fresh


def test_the_template_blocks_and_the_script_are_in_the_page(page: Any) -> None:
    nav = page.locator('[data-part="sidebar-nav"]')
    expect(nav.locator("#acme-new-ticket")).to_be_visible()
    expect(nav.locator('a[href="?view=docs"]')).to_be_visible()
    assert page.evaluate("() => window.lovia.state.sessionId") == CHAT


def test_a_view_drawn_by_the_script_covers_the_chat_and_gives_it_back(
    page: Any,
) -> None:
    page.evaluate(
        """() => {
            window.seen = [];
            let last = lovia.state.view;
            lovia.on('state', (s) => { if (s.view !== last) seen.push((last = s.view)); });
        }"""
    )
    page.click('[data-part="sidebar-nav"] a[href="?view=docs"]')
    view = page.locator('[data-part="view"]')
    expect(view).to_contain_text("Rotating API keys")
    transcript = page.locator('[data-part="transcript"]')
    expect(transcript).to_be_hidden()  # mounted underneath, out of sight
    assert page.evaluate("() => window.lovia.state.view") == "docs"
    view.locator('a[href^="?view=docs/"]').first.click()  # a link inside the view
    expect(page).to_have_url(re.compile(r"view=docs(/|%2F)keys-rotate"))
    # `state` comes a task after the change: let it land before the next one.
    page.wait_for_function("() => window.seen.length === 2")
    page.evaluate("() => window.lovia.closeView()")
    expect(view).to_be_hidden()
    expect(transcript).to_be_visible()
    expect(transcript).to_contain_text("revoke the old")
    assert page.evaluate("() => window.seen") == ["docs", "docs/keys-rotate", None]


def test_a_tool_view_draws_the_card_of_a_replayed_call(page: Any) -> None:
    card = page.locator('[data-part="tool"]').first
    link = card.locator('a[href="https://example.com/docs/keys#rotate"]').first
    expect(link).to_have_text("Rotating API keys")


def test_a_command_registered_by_a_script_runs_in_the_page(page: Any) -> None:
    page.evaluate(
        """() => lovia.registerCommand('ping', {
            description: 'Say pong',
            argument: 'what',  // without one, text after the name is a message
            run: ({ args }) => lovia.toast('pong ' + args),
        })"""
    )
    turns = page.locator('[data-part="turn"]').count()
    box = page.locator('[data-part="composer"] textarea')
    box.fill("/ping twice")
    box.press("Enter")
    expect(page.locator(".lv-toast")).to_contain_text("pong twice")
    expect(page.locator('[data-part="turn"]')).to_have_count(turns)  # nothing sent
    expect(box).to_have_value("")


def test_a_message_action_shows_runs_and_goes_when_undone(page: Any) -> None:
    page.evaluate(
        """() => { window.undo = lovia.registerMessageAction('star', {
            label: 'Star it',
            when: (m) => m.role === 'assistant',
            run: (m) => lovia.toast('starred: ' + m.text),
        }); }"""
    )
    star = page.locator('[data-part="transcript"] button[aria-label="Star it"]')
    expect(star).to_have_count(1)  # the reply only
    page.locator('[data-part="turn"]').last.hover()  # the footer shows on hover
    star.click()
    expect(page.locator(".lv-toast")).to_contain_text("starred: Create the new key")
    page.evaluate("() => window.undo()")
    expect(star).to_have_count(0)


def test_a_pressed_action_sits_at_the_edge_of_its_row(page: Any) -> None:
    page.evaluate(
        """() => { lovia.registerMessageAction('pin', {
            label: 'Pinned', icon: '★', pressed: () => true, run: () => {},
        }); lovia.registerMessageAction('note', { label: 'Note', run: () => {} }); }"""
    )

    def xs(turn: Any) -> list[str]:  # the footer's buttons, left to right
        turn.hover()
        return turn.evaluate(
            """(t) => [...t.querySelectorAll('.lv-turn-footer button')]
                .filter((b) => b.getClientRects().length)
                .sort((a, b) => a.getBoundingClientRect().x - b.getBoundingClientRect().x)
                .map((b) => b.getAttribute('aria-label'))"""
        )

    reply = xs(page.locator('[data-part="turn"].lv-assistant').last)
    assert reply[0] == "Pinned"  # first in a reply's row, which starts on the left
    mine = xs(page.locator('[data-part="turn"].lv-user').first)
    assert mine[-1] == "Pinned"  # last in a message's, which ends on the right
    assert "Note" in reply and "Note" in mine


def test_state_events_follow_the_page_and_keep_one_snapshot(page: Any) -> None:
    page.evaluate(
        """() => {
            window.seen = [];
            lovia.on('state', (s) => seen.push(s));
            window.before = lovia.state;
        }"""
    )
    assert page.evaluate("() => lovia.state === window.before")  # nothing changed
    page.evaluate("() => lovia.newChat()")
    page.wait_for_function("() => window.seen.some((s) => s.sessionId === null)")
    last = page.evaluate(
        """() => ({ same: seen.at(-1) === lovia.state, frozen: Object.isFrozen(seen.at(-1)),
                    agent: seen.at(-1).agent, model: seen.at(-1).model,
                    mode: seen.at(-1).mode, workspaceRoot: seen.at(-1).workspaceRoot })"""
    )
    assert last == {
        "same": True,
        "frozen": True,
        "agent": "docs",
        "model": None,  # ScriptedProvider names no model
        "mode": None,  # chats here pick no mode
        "workspaceRoot": None,  # nor a directory
    }


def test_lifecycle_events_reach_a_script(page: Any) -> None:
    page.evaluate(
        "() => { window.heard = []; lovia.on('lifecycle', (e) => heard.push(e)); }"
    )
    page.evaluate(
        f"""() => lovia.fetch('/api/sessions/{CHAT}', {{
            method: 'PATCH',
            headers: {{ 'content-type': 'application/json' }},
            body: JSON.stringify({{ title: 'Keys, rotated' }}),
        }})"""
    )
    page.wait_for_function(
        "() => heard.some((e) => e.event === 'session_retitled')", timeout=10_000
    )
    retitled = page.evaluate(
        "() => heard.find((e) => e.event === 'session_retitled').data"
    )
    assert retitled == {"session_id": CHAT, "title": "Keys, rotated"}


def test_strings_a_script_adds_relabel_the_marked_elements(page: Any) -> None:
    docs = page.locator('[data-part="sidebar-nav"] a[href="?view=docs"]')
    expect(docs).to_contain_text("Docs index")
    page.evaluate(
        "() => lovia.addMessages(lovia.state.lang, { 'acme.docs': 'All the docs' })"
    )
    expect(docs).to_contain_text("All the docs")
    assert page.evaluate("() => lovia.t('acme.docs')") == "All the docs"


def test_a_view_with_nav_gets_a_sidebar_link_that_opens_it(page: Any) -> None:
    page.evaluate(
        """() => {
          const render = (el) => { el.textContent = 'Stats here'; };
          window.offStats = lovia.registerView('stats', {
            title: 'Statistics', nav: { icon: 'braces', label: 'Stats' }, render,
          });
          lovia.registerView('plain', { title: 'No icon', nav: {}, render });
        }"""
    )
    nav = page.locator('[data-part="sidebar-nav"]')
    stats = nav.locator('a[href="?view=stats"]')
    plain = nav.locator('a[href="?view=plain"]')
    expect(stats).to_have_text("Stats")
    expect(plain).to_have_text("No icon")
    # After the page's own items and the template's link, in registration order.
    hrefs = nav.locator("a[href]").evaluate_all(
        "(links) => links.map((a) => a.getAttribute('href'))"
    )
    assert hrefs[-3:] == ["?view=docs", "?view=stats", "?view=plain"]
    # Drawn as the bundled items are.
    look = "(a) => { const s = getComputedStyle(a); return [s.display, s.padding, s.fontSize, s.color]; }"
    assert stats.evaluate(look) == nav.locator("#schedules-btn").evaluate(
        "(a) => { a.classList.remove('lv-hidden'); const s = getComputedStyle(a);"
        " return [s.display, s.padding, s.fontSize, s.color]; }"
    )
    stats.click()
    expect(page.locator('[data-part="view"]')).to_have_text("Stats here")
    expect(page.locator("#view-title")).to_have_text("Statistics")
    expect(stats).to_have_attribute("aria-current", "page")
    # The collapsed sidebar keeps the item with an icon only.
    page.click('[data-part="sidebar-toggle"]')
    expect(stats).to_be_visible()
    expect(plain).to_be_hidden()
    # Undoing the registration takes the link (and the open view) away.
    page.evaluate("() => window.offStats()")
    expect(stats).to_have_count(0)
    expect(page.locator('[data-part="view"]')).to_be_hidden()


def test_views_past_four_wait_under_more_until_pinned(page: Any) -> None:
    page.evaluate(
        """() => {
          const view = (id, nav = {}) => lovia.registerView(id, {
            title: id, nav: { icon: 'list', ...nav },
            render: (el) => { el.textContent = `${id} here`; },
          });
          // Five: one more than the sidebar's rows for views.
          for (const id of ['one', 'two', 'three', 'four']) view(id);
          view('setup', { pinned: false });
        }"""
    )
    nav = page.locator('[data-part="sidebar-nav"]')
    more = nav.locator(".lv-nav-more")
    setup = nav.locator('a[href="?view=setup"]')
    four = nav.locator('a[href="?view=four"]')
    expect(more).to_have_text("More2")
    expect(nav.locator('a[href="?view=three"]')).to_be_visible()
    expect(four).to_be_hidden()
    expect(setup).to_be_hidden()
    # The menu opens a view; "More" then stands for it as the current page.
    more.click()
    menu = page.locator(".lv-popup-menu")
    expect(menu.locator(".lv-popup-menu-label")).to_have_text(["four", "setup"])
    menu.get_by_role("menuitem", name="setup", exact=True).click()
    expect(page.locator('[data-part="view"]')).to_have_text("setup here")
    expect(more).to_have_class(re.compile(r"\blv-current\b"))
    # Its pin puts the view in the sidebar, and a reload keeps it there.
    more.click()
    menu.get_by_role("menuitem", name="Pin to sidebar").last.click()
    expect(setup).to_be_visible()
    expect(more).to_have_text("More1")
    assert page.evaluate("() => localStorage.getItem('lovia-nav-pinned')") == (
        '["one","two","three","setup"]'
    )
    # A right-click moves one back.
    setup.click(button="right")
    page.locator(".lv-popup-menu").get_by_role("menuitem", name="Move to More").click()
    expect(setup).to_be_hidden()
    expect(more).to_have_text("More2")
    # The collapsed sidebar has room for every icon, and no "More".
    page.click('[data-part="sidebar-toggle"]')
    expect(setup).to_be_visible()
    expect(four).to_be_visible()
    expect(more).to_be_hidden()
    page.evaluate("() => localStorage.removeItem('lovia-nav-pinned')")


def test_a_view_drawn_with_the_pages_preact_updates_and_cleans_up(page: Any) -> None:
    page.evaluate(
        """() => {
          const { html, render, useState, useEffect } = lovia.preact;
          window.unmounted = false;
          function Counter() {
            const [n, setN] = useState(0);
            useEffect(() => () => { window.unmounted = true; }, []);
            return html`<button class="count" onClick=${() => setN(n + 1)}>${n}</button>`;
          }
          lovia.registerView('counter', {
            title: 'Counter',
            render(el) {
              render(html`<${Counter} />`, el);
              return () => render(null, el);
            },
          });
          lovia.openView('counter');
        }"""
    )
    button = page.locator('[data-part="view"] button.count')
    expect(button).to_have_text("0")
    button.click()
    button.click()
    expect(button).to_have_text("2")
    page.evaluate("() => lovia.closeView()")
    # The view's cleanup unmounts the tree: its effects' cleanups run.
    page.wait_for_function("() => window.unmounted === true", timeout=5000)


def test_a_deployers_tokens_hold_in_code_and_the_dark_sidebar(page: Any) -> None:
    page.add_style_tag(
        content='[data-theme="dark"] { --lv-code-keyword: rgb(1, 2, 3);'
        " --lv-code-comment: rgb(7, 8, 9); --lv-sidebar-active: rgb(4, 5, 6); }"
    )
    page.evaluate(
        """() => {
          document.documentElement.dataset.theme = 'dark';
          const pre = document.createElement('pre');
          pre.innerHTML = '<code class="hljs"><span class="hljs-keyword">def</span>'
            + '<span class="hljs-comment"># x</span></code>';
          document.querySelector('[data-part="transcript"]').append(pre);
        }"""
    )
    expect(page.locator(".hljs-keyword")).to_have_css("color", "rgb(1, 2, 3)")
    expect(page.locator(".hljs-comment")).to_have_css("color", "rgb(7, 8, 9)")
    row = page.locator('[data-part="sessions"] .lv-active')  # it fades to its colour
    expect(row).to_have_css("background-color", "rgb(4, 5, 6)")


def test_a_view_draws_the_built_in_chart_and_table_without_a_context(
    page: Any,
) -> None:
    page.evaluate(
        """() => lovia.registerView('stats', {
          title: 'Stats',
          async render(el) {
            const chart = document.createElement('div');
            const table = document.createElement('div');
            el.replaceChildren(chart, table);
            const stops = [
              await lovia.getRenderer('chart').render(chart, {
                xAxis: { type: 'category', data: ['Mon', 'Tue'] },
                yAxis: {},
                series: [{ type: 'bar', data: [3, 5] }],
              }),
              await lovia.getRenderer('table').render(table, {
                columns: ['day', 'n'], rows: [['Mon', 3], ['Tue', 5]],
              }),
            ];
            return () => stops.forEach((stop) => stop?.());
          },
        })"""
    )
    page.evaluate("() => lovia.openView('stats')")
    view = page.locator('[data-part="view"]')
    expect(view.locator(".lv-chart svg")).to_have_count(1)
    # The card's styles hold outside a tool card: the chart has its height.
    body = view.locator(".lv-chart .lv-figure-body")
    assert body.evaluate("(e) => e.getBoundingClientRect().height") >= 240
    expect(view.locator("table")).to_contain_text("Tue")
    cell = view.locator("td").first
    assert cell.evaluate("(td) => getComputedStyle(td).paddingLeft") == "10px"


def test_a_table_drawn_by_a_view_formats_numbers_and_opens_rows(page: Any) -> None:
    page.evaluate(
        """() => lovia.registerView('picks', {
          title: 'Picks',
          render(el) {
            window.picked = [];
            return lovia.getRenderer('table').render(el, {
              columns: ['city', { name: 'pop', format: {} }],
              rows: [['Tokyo', 37400068], ['Osaka', 19000000]],
              onRow: (row, index) => window.picked.push([row[0], index]),
            });
          },
        })"""
    )
    page.evaluate("() => lovia.openView('picks')")
    view = page.locator('[data-part="view"]')
    expect(view.locator("tbody tr").first).to_contain_text("37,400,068")
    view.locator("th button").last.click()  # sorted by the number, not its text
    view.locator("tbody tr").first.click()
    view.locator("tbody tr").last.focus()
    page.keyboard.press("Enter")
    assert page.evaluate("() => window.picked") == [["Osaka", 1], ["Tokyo", 0]]
    assert (
        view.locator("tbody tr").first.evaluate("(tr) => getComputedStyle(tr).cursor")
        == "pointer"
    )


def test_a_draft_set_by_a_script_waits_in_the_composer(page: Any) -> None:
    page.evaluate("() => lovia.setDraft('a draft to edit')")
    expect(page.locator('[data-part="composer"] textarea')).to_have_value(
        "a draft to edit"
    )
