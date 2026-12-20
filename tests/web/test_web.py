"""Tests for the optional ``lovia.web`` module."""

from __future__ import annotations

import json
import os
import re
import time

import pytest

pytest.importorskip("fastapi")

from fastapi import Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from lovia import Agent, Todo, UserError, __version__, tool  # noqa: E402
from lovia.web import ChatUI, create_app  # noqa: E402
from lovia.web.api import RouterDeps  # noqa: E402
from lovia.web.store import ChatStore  # noqa: E402

from ..scripted_provider import ScriptedProvider, call, text  # noqa: E402

_TODOS = {
    "todos": [
        {"content": "Design model", "status": "completed"},
        {
            "content": "Write tests",
            "status": "in_progress",
            "active_form": "Writing tests",
        },
        {"content": "Document", "status": "pending"},
    ]
}


# ---------------------------------------------------------------- helpers -


def _parse_sse(body: str) -> list[tuple[str, dict | str]]:
    """Parse an SSE response body into ``[(event, data)]`` tuples."""
    body = body.replace("\r\n", "\n")
    events: list[tuple[str, dict | str]] = []
    for chunk in body.split("\n\n"):
        if not chunk.strip():
            continue
        event = "message"
        data_lines: list[str] = []
        for line in chunk.splitlines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].lstrip())
        raw = "\n".join(data_lines)
        try:
            events.append((event, json.loads(raw)))
        except json.JSONDecodeError:
            events.append((event, raw))
    return events


def _make_agent(script) -> Agent:
    return Agent(name="bot", model=ScriptedProvider(script))


def _app(agent_or_agents, **kw):
    """Convenience: tests don't need title-gen polluting their scripts."""
    kw.setdefault("titles", False)
    kw.setdefault("store", ChatStore.in_memory())
    return create_app(agent_or_agents, **kw)


# ------------------------------------------------------------- basic shape -


def test_healthz_and_index() -> None:
    app = _app(_make_agent([text("hi")]))
    c = TestClient(app)
    assert c.get("/healthz").json() == {"status": "ok"}
    res = c.get("/")
    assert res.status_code == 200
    assert "<html" in res.text.lower()
    # lovia's own welcome copy is translatable; a deployer's is shown verbatim.
    assert 'data-i18n="welcome.title">What are we working on today?' in res.text
    assert 'data-i18n="welcome.description">Write code, research a topic' in res.text


def test_index_accepts_custom_welcome() -> None:
    app = _app(
        _make_agent([text("hi")]),
        ui=ChatUI(
            welcome_title="Mission control",
            welcome_description=["Tune the array", "Listen for the reply"],
        ),
    )
    res = TestClient(app).get("/")
    assert res.status_code == 200
    assert "Mission control" in res.text
    assert "Tune the array" in res.text
    assert "Listen for the reply" in res.text
    assert "welcome.title" not in res.text
    assert "welcome.description" not in res.text


def test_index_renders_example_prompts() -> None:
    app = _app(
        _make_agent([text("hi")]),
        ui=ChatUI(welcome_examples=["Summarize my inbox", "Plan a weekend trip"]),
    )
    res = TestClient(app).get("/")
    assert res.status_code == 200
    # Rendered as clickable chips AND into the welcome template the client
    # restores on "New chat", so they show there too.
    assert res.text.count("Summarize my inbox") == 2
    # `lv-chip` is the shared pill look; `lv-empty-example` is the behaviour the
    # delegated click handler keys off (fill the composer, don't send). Both
    # matter — a follow-up chip wears `lv-chip` but must NOT wear `lv-empty-example`.
    assert 'class="lv-chip lv-empty-example"' in res.text


def _app_config(page: str) -> dict:
    m = re.search(r'<script id="app-config"[^>]*>(.*?)</script>', page)
    assert m, "page should embed its app-config"
    return json.loads(m.group(1))


def test_index_under_a_root_path() -> None:
    """Behind a prefix-stripping proxy (or ``app.mount``) the assets and the
    client's API base carry the prefix. Asset URLs stay root-relative: no
    scheme or host for a TLS-terminating proxy to get wrong."""
    app = _app(_make_agent([text("hi")]), ui=ChatUI(login_url="/login?next={next}"))
    page = TestClient(app, root_path="/lovia").get("/").text
    assets = [r for r in re.findall(r'(?:src|href)="([^"]+)"', page) if "/static/" in r]
    assert assets and all(r.startswith("/lovia/static/") for r in assets)
    cfg = _app_config(page)
    assert cfg["base_path"] == "/lovia"
    assert cfg["login_url"] == "/login?next={next}"


_OVERRIDE = """{% extends "lovia/index.html" %}
{% block head %}<link rel="stylesheet" href="{{ url_for('brand', path='theme.css').path }}">{% endblock %}
{% block sidebar_header %}<img id="logo" src="/logo.svg" alt="Acme">{% endblock %}
{% block sidebar_nav %}<a id="help" href="/help">Help</a>{% endblock %}
{% block sidebar_footer %}<a id="signout" href="/logout">Sign out</a>{% endblock %}
{% block topbar_actions %}<button id="share">Share</button>{% endblock %}
{% block composer_actions %}<select id="kb"></select>{% endblock %}
{% block welcome %}{{ super() }}<p class="notice">Maintenance at 6pm</p>{% endblock %}
{% block body_end %}<script src="/extra.js"></script>{% endblock %}
"""


def _inside(page: str, part: str, needle: str) -> bool:
    """Whether ``needle`` follows the opening tag of ``data-part=part``."""
    start = page.index(f'data-part="{part}"')
    return needle in page[start : start + 4000]


def test_a_block_the_page_does_not_have_is_refused_or_reported(tmp_path) -> None:
    """Jinja drops an unknown block silently: a typo fails the start, and one
    made while the server runs reaches the page (which warns in the console)."""
    page = tmp_path / "index.html"
    typo = '{% extends "lovia/index.html" %}{% block composr_actions %}x{% endblock %}'
    page.write_text(typo, encoding="utf-8")
    with pytest.raises(UserError, match="composr_actions") as raised:
        _app(_make_agent([text("hi")]), ui=ChatUI(assets=tmp_path))
    assert "composer_actions" in str(raised.value)  # the hint lists the real ones

    # A page of its own (no extends) names its blocks itself.
    page.write_text("<html>{% block mine %}{% endblock %}</html>", encoding="utf-8")
    _app(_make_agent([text("hi")]), ui=ChatUI(assets=tmp_path))

    page.write_text(typo.replace("composr", "composer"), encoding="utf-8")
    client = TestClient(_app(_make_agent([text("hi")]), ui=ChatUI(assets=tmp_path)))
    assert _app_config(client.get("/").text)["unknown_blocks"] == []
    page.write_text(typo, encoding="utf-8")
    os.utime(page, (time.time() + 5, time.time() + 5))  # a later edit
    assert _app_config(client.get("/").text)["unknown_blocks"] == ["composr_actions"]


def test_assets_index_overrides_the_page_and_fills_the_blocks(tmp_path) -> None:
    from starlette.staticfiles import StaticFiles

    (tmp_path / "index.html").write_text(_OVERRIDE, encoding="utf-8")
    ui = ChatUI(welcome_title="<b>Acme</b>", assets=tmp_path)
    app = _app(_make_agent([text("hi")]), ui=ui)
    app.mount("/brand", StaticFiles(directory=tmp_path), name="brand")
    page = TestClient(app, root_path="/lovia").get("/").text

    head, body = page.split("</head>", 1)
    assert 'href="/lovia/brand/theme.css"' in head
    sidebar = body.split("</aside>", 1)[0]
    assert sidebar.index('id="sessions-list"') < sidebar.index('id="signout"')
    assert page.index("js/main.js") < page.index('src="/extra.js"')
    # Each block lands in its region; sidebar_header replaces the title.
    assert _inside(page, "sidebar-header", 'id="logo"')
    assert 'class="lv-sidebar-title"' not in sidebar
    assert _inside(page, "sidebar-nav", 'id="help"')
    assert _inside(page, "topbar-actions", 'id="share"')
    assert _inside(page, "composer", 'id="kb"')
    # The welcome extends the default (super) and reaches the template the
    # client restores on "New chat" too.
    assert page.count('class="notice"') == 2
    welcome = page.split('id="tmpl-welcome">', 1)[1].split("</template>", 1)[0]
    assert "&lt;b&gt;Acme&lt;/b&gt;" in welcome and 'class="notice"' in welcome
    # The bundled page is intact around the blocks, and still autoescaped.
    for anchor in ('id="composer"', 'id="app-config"', 'id="files-panel"'):
        assert anchor in page
    assert "&lt;b&gt;Acme&lt;/b&gt;" in page


def test_assets_directory_must_exist(tmp_path) -> None:
    from lovia.exceptions import UserError

    with pytest.raises(UserError, match="assets directory not found"):
        ChatUI(assets=tmp_path / "nope")


def test_assets_are_served_revalidated_but_not_templates_or_dotfiles(
    tmp_path,
) -> None:
    (tmp_path / "theme.css").write_text("body{}", encoding="utf-8")
    (tmp_path / "index.html").write_text(_OVERRIDE, encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("x", encoding="utf-8")
    c = TestClient(_app(_make_agent([text("hi")]), ui=ChatUI(assets=tmp_path)))

    res = c.get("/ui/theme.css")
    assert res.status_code == 200 and res.text == "body{}"
    assert res.headers["cache-control"] == "no-cache"
    again = c.get("/ui/theme.css", headers={"if-none-match": res.headers["etag"]})
    assert again.status_code == 304
    for hidden in ("/ui/index.html", "/ui/.env", "/ui/.git/config"):
        assert c.get(hidden).status_code == 404, hidden


@pytest.mark.parametrize("path", ["nested\\.env", ".git\\config", "a\\b\\.secret"])
async def test_asset_filter_reads_windows_paths(tmp_path, path) -> None:
    """StaticFiles passes an OS path, so on Windows the separator is '\\'."""
    from fastapi import HTTPException

    from lovia.web.app import _AssetFiles

    # Present at that path (on POSIX, a backslash is just a filename
    # character), so only the filter stands between it and a download.
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text("SECRET=1", encoding="utf-8")
    files = _AssetFiles(directory=str(tmp_path))
    with pytest.raises(HTTPException) as err:
        await files.get_response(path, {"type": "http", "method": "GET"})
    assert err.value.status_code == 404


def test_styles_logo_and_favicon_resolve_like_scripts(tmp_path) -> None:
    ui = ChatUI(
        assets=tmp_path,
        styles=["theme.css", "https://cdn.example.com/f.css"],
        logo="logo.svg",
        favicon="/brand/icon.png",
    )
    page = TestClient(_app(_make_agent([text("hi")]), ui=ui), root_path="/lovia")
    html = page.get("/").text
    head = html.split("</head>", 1)[0]
    bundled = head.index("styles.css")
    assert bundled < head.index('href="/lovia/ui/theme.css"')
    assert bundled < head.index('href="https://cdn.example.com/f.css"')
    assert '<link rel="icon" href="/lovia/brand/icon.png" />' in head
    assert "favicon.svg" not in head
    assert (
        '<img class="lv-sidebar-logo" src="/lovia/ui/logo.svg" alt="lovia" />' in html
    )
    assert 'class="lv-sidebar-title"' not in html
    assert "lv-sidebar-mark" not in html


def test_the_sidebar_title_carries_lovias_mark_unless_a_favicon_is_set() -> None:
    plain = TestClient(_app(_make_agent([text("hi")]))).get("/").text
    assert re.search(r'class="lv-sidebar-mark" src="/static/\S*favicon\.svg"', plain)
    own = ChatUI(favicon="/brand/icon.png")
    branded = TestClient(_app(_make_agent([text("hi")]), ui=own)).get("/").text
    assert 'class="lv-sidebar-title"' in branded
    assert "lv-sidebar-mark" not in branded


def test_app_config_carries_the_version() -> None:
    from lovia import __version__

    cfg = _app_config(TestClient(_app(_make_agent([text("hi")]))).get("/").text)
    assert cfg["version"] == __version__
    assert cfg["scripts"] == []


def test_index_at_the_root_has_no_base_path() -> None:
    cfg = _app_config(TestClient(_app(_make_agent([text("hi")]))).get("/").text)
    assert cfg["base_path"] == ""
    assert cfg["login_url"] is None
    assert cfg["i18n"] == {"default_lang": None, "messages": {}}


# Parts deployer CSS may target (web-customizing.md lists them). Renaming a
# structural one is a breaking change; stability.md says which those are.
_PUBLIC_PARTS = (
    "sidebar", "sidebar-header", "sidebar-toggle",
    "sidebar-nav", "new-chat", "schedules", "settings",
    "sessions-label", "sessions-search", "sessions", "topbar", "chat-title",
    "topbar-actions", "parent", "chat-menu",
    "files-toggle", "view", "transcript", "welcome", "todo-panel", "composer",
    "background-strip",
    "attach", "context-ring", "files-panel", "turn", "tool",
)  # fmt: skip


def test_index_carries_the_public_parts() -> None:
    page = TestClient(_app(_make_agent([text("hi")]))).get("/").text
    for part in _PUBLIC_PARTS:
        assert f'data-part="{part}"' in page, part


# Public parts and attributes the page's scripts draw (not in the template).
_JS_PARTS = ("activity", "message-actions", "agent-chip", "language")
_JS_ATTRIBUTES = ("tool", "status", "role", "action")


def test_scripts_draw_the_public_parts_and_attributes() -> None:
    from pathlib import Path

    import lovia.web

    js = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (Path(lovia.web.__file__).parent / "static" / "js").rglob("*.js")
    )
    # `dataset.part = 'x'`, `setAttribute('data-part', 'x')`, `part: 'x'`, `part="x"`.
    for part in _JS_PARTS:
        assert re.search(rf"part['\"]?\s*[=:,]\s*['\"]{part}['\"]", js), part
    for name in _JS_ATTRIBUTES:
        assert re.search(rf"dataset\.{name}\s*=|['\"]data-{name}['\"]", js), name


def test_template_i18n_keys_exist_in_the_bundled_strings() -> None:
    """A data-i18n key the dictionary lacks would silently stay English."""
    from pathlib import Path

    import lovia.web

    root = Path(lovia.web.__file__).parent
    html = (root / "templates" / "index.html").read_text(encoding="utf-8")
    en = (root / "static" / "js" / "core" / "i18n" / "en.js").read_text(
        encoding="utf-8"
    )
    keys = set(re.findall(r'data-i18n(?:-\w+)?="([^"]+)"', html))
    assert keys
    for key in keys:
        assert f"'{key}':" in en, key


def test_chat_ui_messages_reach_the_page() -> None:
    ui = ChatUI(
        default_lang="ja",
        messages={
            "ja": {"composer.placeholder": "メッセージ"},
            "zh": {"nav.chats": "会话"},
        },
    )
    cfg = _app_config(TestClient(_app(_make_agent([text("hi")]), ui=ui)).get("/").text)
    assert cfg["i18n"]["default_lang"] == "ja"
    assert cfg["i18n"]["messages"]["ja"] == {"composer.placeholder": "メッセージ"}
    # The welcome copy is rendered into the page, not shipped as config.
    assert "welcome_title" not in cfg


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"messages": {"Japanese": {}}}, "invalid language tag"),
        ({"messages": {"ja": {"nav.chats": 1}}}, "must map message keys to strings"),
        ({"default_lang": "fr"}, "default_lang 'fr' has no strings"),
    ],
)
def test_chat_ui_rejects_bad_i18n(kwargs, match) -> None:
    from lovia.exceptions import UserError

    with pytest.raises(UserError, match=match):
        ChatUI(**kwargs)


def test_chat_ui_default_lang_may_be_a_bundled_or_added_language() -> None:
    assert ChatUI(default_lang="zh").default_lang == "zh"
    assert ChatUI(default_lang="pt-BR", messages={"pt-BR": {}}).default_lang == "pt-BR"


def test_documented_design_tokens_exist() -> None:
    """The token table in web-customizing.md is a contract; keep it honest.

    Every token it names is one styles.css marks `/* public */`, and back.
    """
    from pathlib import Path

    import lovia.web

    css = (Path(lovia.web.__file__).parent / "static" / "styles.css").read_text(
        encoding="utf-8"
    )
    public = set(re.findall(r"^\s*(--lv-[a-z0-9-]+):.*/\* public \*/", css, re.M))
    assert len(public) > 40
    # ...declared by the light-theme rule, which a stray `*/` in a comment
    # above it would silently drop.
    bare = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    assert re.search(r'@layer lovia \{\s*:root,\s*\[data-theme="light"\] \{', bare)
    docs = Path(__file__).parents[2] / "docs"
    for lang in ("en", "zh"):
        page = (docs / lang / "web-customizing.md").read_text(encoding="utf-8")
        table = "| `--lv-bg`" + page.split("| `--lv-bg`", 1)[1].split("\n\n", 1)[0]
        # Only a row's first cell names tokens; descriptions may mention one.
        tokens = {
            token
            for row in table.split("\n")
            for token in re.findall(r"`(--[a-z0-9-]+)`", row.split("|")[1])
        }
        assert tokens == public, lang


def test_bundled_styles_sit_in_the_lovia_layer() -> None:
    """Unlayered deployer CSS must beat every bundled rule (styles.css header)
    but a person's pick in Settings → Appearance, which follows the layer as
    rules on ``:root[data-lv-…]`` alone."""
    from pathlib import Path

    import lovia.web

    css = (Path(lovia.web.__file__).parent / "static" / "styles.css").read_text(
        encoding="utf-8"
    )
    body = css.split("@layer lovia {", 1)
    assert len(body) == 2 and "{" not in re.sub(r"/\*.*?\*/", "", body[0], flags=re.S)
    layer, after = body[1].split("} /* @layer lovia */", 1)
    assert layer
    selectors = re.findall(r"([^{}]+)\{", re.sub(r"/\*.*?\*/", "", after, flags=re.S))
    assert selectors
    assert all(
        s.strip().startswith(":root[") and "[data-lv-" in s for s in selectors
    ), selectors


def test_a_closed_files_panel_is_never_displayed() -> None:
    """The panel is hidden unless ``.lv-open``; a rule that lays it out some
    other way (the wide list-beside-preview grid) outweighs the one that
    shows it, so it has to ask for ``.lv-open`` itself — or closing the
    panel in that layout does nothing."""
    from pathlib import Path

    import lovia.web

    css = (Path(lovia.web.__file__).parent / "static" / "styles.css").read_text(
        encoding="utf-8"
    )
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    shown = 0
    for selector, block in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        selector = selector.strip()
        if not re.fullmatch(r"\.lv-files-panel(\.[\w-]+)*", selector):
            continue
        # The phone drawer is always laid out and slides off screen instead.
        if "position: fixed" in block:
            continue
        if re.search(r"display:\s*(?!none)\S", block):
            shown += 1
            assert ".lv-open" in selector, selector
    assert shown >= 2  # the plain panel, and the wide grid


def test_shell_assets_get_executable_content_types(monkeypatch) -> None:
    """Shell assets keep an executable MIME type even on a hostile platform DB.

    On Windows the registry commonly maps ``.js`` -> ``text/plain``; served that
    way, the browser refuses our ES-module entry point ("Expected a
    JavaScript-or-Wasm module script...") and the UI never boots. Poison the
    global ``mimetypes`` table, re-run our startup pin, and confirm the served
    module/stylesheet come back with types the browser will execute.
    """
    import mimetypes

    from lovia.web.app import _register_web_mimetypes

    for ext in (".js", ".mjs", ".css"):
        monkeypatch.setitem(mimetypes.types_map, ext, "text/plain")
    _register_web_mimetypes()  # our import-time registration must win

    app = _app(_make_agent([text("hi")]))
    c = TestClient(app)
    for path, expected in (
        ("js/main.js", "text/javascript"),
        ("styles.css", "text/css"),
    ):
        res = c.get(app.url_path_for("static", path=path))
        assert res.status_code == 200, path
        assert res.headers["content-type"].split(";")[0].strip() == expected, path


def test_list_agents_single() -> None:
    agent = Agent(
        name="writer",
        model=ScriptedProvider([text("hi")]),
        instructions="be helpful",
    )
    c = TestClient(_app(agent))
    data = c.get("/api/agents").json()
    assert data == [
        {
            "name": "writer",
            # Set only by the CLI's configured agents.
            "mode": None,
            "instructions": "be helpful",
            "tools": [],
            "workspace": False,
            "remote": False,
            "vision": True,
            "memory": False,
            "memory_projects": False,
            "goal": False,
            "start_session": False,
            "context_window": None,
            "model": None,
        }
    ]


def test_list_agents_multi_and_pick() -> None:
    a = _make_agent([text("a")])
    b = _make_agent([text("b")])
    app = _app({"alpha": a, "beta": b})
    c = TestClient(app)
    names = sorted(x["name"] for x in c.get("/api/agents").json())
    assert names == ["alpha", "beta"]
    # No agent specified → the default: the first registered.
    first = c.post("/api/chat", json={"message": "hi"})
    assert first.json()["output"] == "a"
    # Picking by name works.
    ok = c.post("/api/chat", json={"message": "hi", "agent": "beta"})
    assert ok.json()["output"] == "b"


def test_agent_info_context_window_resolution() -> None:
    from lovia.context import Compaction

    # Unknown everywhere → None (the UI meter stays hidden).
    c = TestClient(_app(_make_agent([text("a")])))
    assert c.get("/api/agents").json()[0]["context_window"] is None

    # Server-level policy override wins.
    c2 = TestClient(
        _app(
            _make_agent([text("a")]),
            context_policy=Compaction(context_window=100_000),
        )
    )
    assert c2.get("/api/agents").json()[0]["context_window"] == 100_000

    # Provider-advertised window is the fallback.
    class _Windowed(ScriptedProvider):
        def context_window(self) -> int:
            return 32_000

    agent = Agent(name="bot", model=_Windowed([text("a")]))
    c3 = TestClient(_app(agent))
    assert c3.get("/api/agents").json()[0]["context_window"] == 32_000


def test_existing_session_keeps_its_agent() -> None:
    # A session created with alpha continues on alpha even when the request
    # names beta (a stale tab / switcher left elsewhere must not swap brains).
    a = _make_agent([text("a1"), text("a2")])
    b = _make_agent([text("b1")])
    c = TestClient(_app({"alpha": a, "beta": b}))
    sid = c.post("/api/chat", json={"message": "hi", "agent": "alpha"}).json()[
        "session_id"
    ]
    res = c.post(
        "/api/chat", json={"message": "more", "agent": "beta", "session_id": sid}
    )
    assert res.json()["output"] == "a2"
    # The metadata label matches the brain that actually ran.
    rows = c.get("/api/sessions").json()
    assert next(s for s in rows if s["id"] == sid)["agent"] == "alpha"


def test_existing_session_needs_no_agent_field() -> None:
    # Side benefit of stored-agent-wins: continuing an existing session no
    # longer 400s for lacking `agent` on a multi-agent server.
    a = _make_agent([text("a1"), text("a2")])
    b = _make_agent([text("b1")])
    c = TestClient(_app({"alpha": a, "beta": b}))
    sid = c.post("/api/chat", json={"message": "hi", "agent": "alpha"}).json()[
        "session_id"
    ]
    res = c.post("/api/chat", json={"message": "more", "session_id": sid})
    assert res.status_code == 200
    assert res.json()["output"] == "a2"


def test_stored_agent_gone_falls_back_to_requested() -> None:
    # Same store, new server without "alpha": its sessions continue on the
    # agent the request names instead of erroring on the stale label.
    store = ChatStore.in_memory()
    a = _make_agent([text("a1")])
    b = _make_agent([text("b1")])
    c1 = TestClient(_app({"alpha": a, "beta": b}, store=store))
    sid = c1.post("/api/chat", json={"message": "hi", "agent": "alpha"}).json()[
        "session_id"
    ]
    b2 = _make_agent([text("b-new")])
    c2 = TestClient(_app({"beta": b2}, store=store))
    res = c2.post(
        "/api/chat", json={"message": "again", "agent": "beta", "session_id": sid}
    )
    assert res.json()["output"] == "b-new"


def test_stream_existing_session_keeps_its_agent() -> None:
    # The streaming endpoint resolves the agent the same way as the blocking one.
    a = _make_agent([text("a1"), text("a2")])
    b = _make_agent([text("b1")])
    c = TestClient(_app({"alpha": a, "beta": b}))
    sid = c.post("/api/chat", json={"message": "hi", "agent": "alpha"}).json()[
        "session_id"
    ]
    with c.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "more", "agent": "beta", "session_id": sid},
    ) as res:
        body = "".join(res.iter_text())
    deltas = [d["delta"] for e, d in _parse_sse(body) if e == "text_delta"]
    assert "".join(deltas) == "a2"


# -------------------------------------------------------------- chat round -


def test_chat_round_trip_and_usage() -> None:
    c = TestClient(_app(_make_agent([text("hello world")])))
    res = c.post("/api/chat", json={"message": "hi"}).json()
    assert res["output"] == "hello world"
    assert res["usage"]["total_tokens"] == 2
    assert res["session_id"]


def test_session_persists_across_calls() -> None:
    agent = _make_agent([text("first"), text("second")])
    c = TestClient(_app(agent))
    sid = c.post("/api/chat", json={"message": "one"}).json()["session_id"]
    c.post("/api/chat", json={"message": "two", "session_id": sid})
    detail = c.get(f"/api/sessions/{sid}").json()
    assert detail["exists"] is True
    roles = [m["role"] for m in detail["entries"]]
    assert roles.count("user") == 2
    assert roles.count("assistant") == 2

    c.delete(f"/api/sessions/{sid}")
    gone = c.get(f"/api/sessions/{sid}").json()
    assert gone["entries"] == [] and gone["exists"] is False


# -------------------------------------------------------------- streaming -


def test_stream_yields_session_text_and_done() -> None:
    c = TestClient(_app(_make_agent([text("yo")])))
    with c.stream("POST", "/api/chat/stream", json={"message": "hi"}) as res:
        body = "".join(res.iter_text())
    events = _parse_sse(body)
    kinds = [e[0] for e in events]
    assert kinds[0] == "session"
    assert "text_delta" in kinds
    assert kinds[-1] == "run_completed"
    deltas = "".join(e[1]["delta"] for e in events if e[0] == "text_delta")
    assert deltas == "yo"


def test_stream_emits_tool_events() -> None:
    @tool
    async def weather(city: str) -> str:
        """Stub tool."""
        return f"{city}:sunny"

    provider = ScriptedProvider(
        [call("weather", {"city": "paris"}, call_id="c1"), text("done")]
    )
    agent = Agent(name="bot", model=provider, tools=[weather])
    c = TestClient(_app(agent))
    with c.stream("POST", "/api/chat/stream", json={"message": "go"}) as res:
        events = _parse_sse("".join(res.iter_text()))
    kinds = [e[0] for e in events]
    assert "tool_call_started" in kinds
    assert "tool_call_completed" in kinds
    # Its arguments came with the first of them.
    assert all("arguments" not in d for e, d in events if e == "tool_call_completed")


def test_a_call_rejected_before_it_starts_carries_its_arguments() -> None:
    """No `tool_call` precedes it, so its result is all a client has to draw."""
    provider = ScriptedProvider(
        [call("no_such_tool", {"city": "paris"}, call_id="c1"), text("done")]
    )
    c = TestClient(_app(Agent(name="bot", model=provider)))
    with c.stream("POST", "/api/chat/stream", json={"message": "go"}) as res:
        events = _parse_sse("".join(res.iter_text()))
    assert "tool_call_started" not in [e for e, _ in events]
    tr = next(d for e, d in events if e == "tool_call_completed")
    assert tr["is_error"] is True
    assert (tr["id"], tr["name"]) == ("c1", "no_such_tool")
    assert json.loads(tr["arguments"]) == {"city": "paris"}


def test_tool_result_images_stream_history_and_route() -> None:
    """The full image loop: SSE carries byte-free stubs, the replayed session
    stamps them onto the tool message, and the tool-images route serves the
    exact bytes the transcript recorded."""
    import base64

    from lovia.parts import ImagePart, TextPart

    png = b"\x89PNG-fake-but-bytes"
    b64 = base64.b64encode(png).decode("ascii")

    @tool(returns_images=True)
    async def snap() -> list:
        """Stub screenshot tool."""
        return [TextPart("shot.png"), ImagePart(data=b64, mime_type="image/png")]

    provider = ScriptedProvider([call("snap", {}, call_id="c1"), text("done")])
    agent = Agent(name="bot", model=provider, tools=[snap])
    c = TestClient(_app(agent))
    with c.stream("POST", "/api/chat/stream", json={"message": "go"}) as res:
        events = _parse_sse("".join(res.iter_text()))

    sid = next(d for e, d in events if e == "session")["session_id"]
    tr = next(d for e, d in events if e == "tool_call_completed")
    assert tr["images"] == [{"index": 0, "mime_type": "image/png"}]
    assert b64 not in json.dumps(tr)  # stubs, never inline base64

    detail = c.get(f"/api/sessions/{sid}").json()
    tool_msg = next(m for m in detail["entries"] if m["role"] == "tool")
    assert tool_msg["images"] == [{"index": 0, "mime_type": "image/png"}]

    img = c.get(f"/api/sessions/{sid}/tool-images/c1/0")
    assert img.status_code == 200
    assert img.headers["content-type"] == "image/png"
    assert img.content == png

    missing = c.get(f"/api/sessions/{sid}/tool-images/c1/7")
    assert missing.status_code == 404
    unknown = c.get(f"/api/sessions/{sid}/tool-images/nope/0")
    assert unknown.status_code == 404


def test_plain_tool_results_carry_no_image_stubs() -> None:
    @tool
    async def weather(city: str) -> str:
        """Stub tool."""
        return f"{city}:sunny"

    provider = ScriptedProvider(
        [call("weather", {"city": "paris"}, call_id="c1"), text("done")]
    )
    agent = Agent(name="bot", model=provider, tools=[weather])
    c = TestClient(_app(agent))
    with c.stream("POST", "/api/chat/stream", json={"message": "go"}) as res:
        events = _parse_sse("".join(res.iter_text()))
    tr = next(d for e, d in events if e == "tool_call_completed")
    assert "images" not in tr


def test_context_compacted_sse_forwards_notice() -> None:
    """The compaction SSE payload carries the notice the UI renders."""
    from lovia import events
    from lovia.web.sse import event_to_sse

    ev = events.ContextCompacted(
        notice=events.CompactionNotice(
            reason="reactive_offload+clear",
            reactive=True,
            summary="A running summary.",
            tokens_before=18000,
            tokens_after=9000,
            detail=["context was 82% full", "3 tool results cleared"],
        ),
    )
    payload = event_to_sse(ev)
    assert payload is not None
    assert payload["event"] == "context_compacted"
    data = json.loads(payload["data"])
    assert data["reactive"] is True
    assert data["summary"] == "A running summary."
    # The notice rides along flat so the UI shows before/after and the
    # policy-authored detail bullets without extra plumbing.
    assert data["tokens_before"] == 18000
    assert data["tokens_after"] == 9000
    assert data["detail"] == ["context was 82% full", "3 tool results cleared"]


def test_error_sse_falls_back_to_class_name_for_messageless_exceptions() -> None:
    """A bare exception (e.g. httpx.ConnectError from a dropped connection)
    stringifies to "" — the error event's message must fall back to the class
    name, mirroring the runner's own "Tool error: ..." fallback. Without it
    the UI rendered a bare ⚠️ with no text."""
    from lovia import events
    from lovia.messages import ToolCall
    from lovia.web.sse import event_to_sse

    class ConnectError(Exception):
        pass

    call = ToolCall(id="c1", name="web_fetch", arguments="{}")
    payload = event_to_sse(events.ToolCallFailed(error=ConnectError(), call=call))
    assert payload is not None
    assert payload["event"] == "tool_call_failed"
    data = json.loads(payload["data"])
    assert data["type"] == "ConnectError"
    assert data["message"] == "ConnectError"

    # A messageful exception keeps its message untouched.
    payload = event_to_sse(events.RunFailed(error=RuntimeError("boom")))
    assert payload is not None
    assert payload["event"] == "run_failed"
    data = json.loads(payload["data"])
    assert data["type"] == "RuntimeError"
    assert data["message"] == "boom"


def test_sse_payloads_keep_non_ascii_readable() -> None:
    """Non-ASCII text rides the wire as itself, not as ``\\uXXXX`` escapes.

    Escaped payloads still decode correctly, but make the raw event stream
    unreadable when inspected in devtools.
    """
    from lovia import events
    from lovia.web.sse import event_to_sse

    payload = event_to_sse(events.TextDelta(delta="汉字、emoji 🎉"))
    assert payload is not None
    assert payload["data"] == '{"delta": "汉字、emoji 🎉"}'
    assert json.loads(payload["data"])["delta"] == "汉字、emoji 🎉"


def test_session_detail_replays_persisted_compaction_notice() -> None:
    """A finished session surfaces a per-run compaction notice (persisted in the
    segment meta) as a synthetic ``context_compacted`` entry at the run boundary."""
    import asyncio

    from lovia.session import NOTICE_META_KEY
    from lovia.transcript import AssistantTextEntry, InputEntry

    store = ChatStore.in_memory()
    sid = "s-compact"
    notice = {
        "reason": "offload+clear",
        "reactive": False,
        "summary": None,
        "tokens_before": 9000,
        "tokens_after": 5000,
        "detail": ["2 tool results cleared"],
    }
    asyncio.run(
        store.session.append(
            sid,
            [
                InputEntry(role="user", content="hi"),
                AssistantTextEntry(content="hello"),
            ],
            run_id="r1",
            meta={NOTICE_META_KEY: notice},
        )
    )

    c = TestClient(_app(_make_agent([text("x")]), store=store))
    res = c.get(f"/api/sessions/{sid}").json()
    assert [e["role"] for e in res["entries"]] == [
        "user",
        "assistant",
        "context_compacted",
    ]
    out = res["entries"][-1]
    assert out["compaction"]["reason"] == "offload+clear"
    assert out["compaction"]["tokens_before"] == 9000


def test_session_detail_replays_each_compaction_where_it_happened() -> None:
    """A run's notices, each with its ``position`` among the run's entries,
    come out above what the call each shaped said; one without a position,
    after the run, and an older segment's lone dict at its run's end."""
    from lovia.session import NOTICE_META_KEY, Segment
    from lovia.transcript import (
        AssistantTextEntry,
        InputEntry,
        ToolCallEntry,
        ToolResultEntry,
    )
    from lovia.web.api.serialization import segments_to_out

    def notice(reason: str, position: int | None = None) -> dict:
        return {"reason": reason, "reactive": False, "position": position}

    loop = [
        InputEntry(role="user", content="go"),
        ToolCallEntry(call_id="c1", name="look", arguments="{}"),
        ToolResultEntry(call_id="c1", output="seen"),
        AssistantTextEntry(content="done"),
    ]
    segments = [
        Segment("r1", loop, {NOTICE_META_KEY: [notice("a", 1), notice("b", 3)]}),
        Segment(
            "r2",
            [InputEntry(role="user", content="more"), AssistantTextEntry(content="ok")],
            {NOTICE_META_KEY: [notice("c", 1), notice("d"), notice("e", 99)]},
        ),
        Segment(
            "r3",
            [InputEntry(role="user", content="old"), AssistantTextEntry(content="x")],
            {NOTICE_META_KEY: {"reason": "f", "reactive": False}},
        ),
    ]
    outs = segments_to_out(segments, created_at=0.0, updated_at=1.0)
    shown = [o.compaction["reason"] if o.compaction else o.role for o in outs]
    assert shown == [
        "user",
        "a",
        "assistant",  # the call (and its tool card)
        "tool",
        "b",
        "assistant",  # the answer
        "user",
        "c",
        "assistant",
        "d",  # no position: the run's end
        "e",  # past the run's entries: its end too
        "user",
        "assistant",
        "f",  # an older segment's one dict
    ]


# ---------------------------------------------------------- approval flow -


@pytest.mark.asyncio
async def test_approval_flow_via_http() -> None:
    import asyncio

    import httpx

    @tool(permission="ask")
    async def sensitive() -> str:
        """Sensitive."""
        return "did it"

    provider = ScriptedProvider([call("sensitive", {}, call_id="c1"), text("ack")])
    agent = Agent(name="bot", model=provider, tools=[sensitive])
    app = _app(agent)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        collected: list[str] = []

        async def consume() -> None:
            async with ac.stream(
                "POST",
                "/api/chat/stream",
                json={"message": "go", "session_id": "sess-1"},
            ) as res:
                async for line in res.aiter_lines():
                    collected.append(line)

        consumer = asyncio.create_task(consume())

        # Poll for the approval to be registered, then resolve via HTTP.
        for _ in range(100):
            r = await ac.post(
                "/api/chat/approve",
                json={
                    "session_id": "sess-1",
                    "call_id": "c1",
                    "decision": "approve",
                },
            )
            if r.status_code == 200:
                break
            await asyncio.sleep(0.02)
        else:
            consumer.cancel()
            raise AssertionError("approval was never registered")

        await asyncio.wait_for(consumer, timeout=5)

        body = "\n".join(collected)
        events = _parse_sse(body)
        kinds = [e[0] for e in events]
        assert "approval_required" in kinds
        assert kinds[-1] == "run_completed"

        transcript = (await ac.get("/api/sessions/sess-1")).json()["entries"]
        tool_msg = next(m for m in transcript if m["role"] == "tool")
        assert tool_msg["content"] == "did it"


def test_unknown_approval_returns_404() -> None:
    c = TestClient(_app(_make_agent([text("hi")])))
    r = c.post(
        "/api/chat/approve",
        json={"session_id": "nope", "call_id": "nope", "decision": "approve"},
    )
    assert r.status_code == 404


# --------------------------------- ApprovalRegistry direct unit tests -----


async def _make_approval_event(name: str = "do_it") -> object:
    """Build a minimal ApprovalRequired event for registry testing."""
    from lovia import events
    from lovia.messages import ToolCall

    loop = __import__("asyncio").get_running_loop()
    decision_fut: __import__("asyncio").Future[bool] = loop.create_future()

    class _Ev(events.ApprovalRequired):
        def __init__(self) -> None:
            super().__init__(call=ToolCall(id="c1", name=name, arguments={}))

        def approve(self) -> None:  # type: ignore[override]
            if not decision_fut.done():
                decision_fut.set_result(True)

        def reject(self, reason: str = "") -> None:  # type: ignore[override]
            if not decision_fut.done():
                decision_fut.set_result(False)

    return _Ev(), decision_fut


async def test_approval_registry_resolves() -> None:
    import asyncio

    from lovia.web.approvals import ApprovalRegistry

    reg = ApprovalRegistry()
    ev, verdict = await _make_approval_event()

    waiter = asyncio.create_task(reg.await_decision("s", ev))
    await asyncio.sleep(0)  # let waiter register
    assert await reg.resolve("s", "c1", True) is True
    assert (await waiter).approved is True
    assert verdict.result() is True


async def test_approval_registry_cancellation_default_denies() -> None:
    import asyncio

    from lovia.web.approvals import ApprovalRegistry

    reg = ApprovalRegistry()
    ev, verdict = await _make_approval_event()

    waiter = asyncio.create_task(reg.await_decision("s", ev))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    # The event must have been rejected so the runner doesn't hang.
    assert verdict.result() is False


async def test_approval_registry_release_default_denies() -> None:
    import asyncio

    from lovia.web.approvals import ApprovalRegistry

    reg = ApprovalRegistry()
    ev, verdict = await _make_approval_event()

    waiter = asyncio.create_task(reg.await_decision("s", ev))
    await asyncio.sleep(0)
    await reg.release("s")
    assert (await waiter).approved is False
    assert verdict.result() is False


async def test_approval_registry_resolve_unknown() -> None:
    from lovia.web.approvals import ApprovalRegistry

    reg = ApprovalRegistry()
    assert await reg.resolve("nope", "nope", True) is False


# ------------------------------------------------------------------ todos -


def _todo_agent() -> Agent:
    return Agent(
        name="bot",
        model=ScriptedProvider(
            [call("todo_write", _TODOS, call_id="c1"), text("done")]
        ),
        plugins=[Todo()],
    )


def test_stream_emits_todo_event_and_suppresses_tool_result() -> None:
    client = TestClient(_app(_todo_agent()))
    res = client.post("/api/chat/stream", json={"message": "go"})
    evs = _parse_sse(res.text)

    todos = [d for (e, d) in evs if e == "todo"]
    assert todos, "expected a todo event"
    payload = todos[0]
    assert payload["name"] == "todo_write"
    assert [t["content"] for t in payload["todos"]] == [
        "Design model",
        "Write tests",
        "Document",
    ]
    assert payload["todos"][1]["active_form"] == "Writing tests"
    # The structured todo event replaces the raw tool_result for that call.
    assert all(
        d.get("name") != "todo_write" for (e, d) in evs if e == "tool_call_completed"
    )


def test_todos_api_reconstructs_latest_from_session() -> None:
    client = TestClient(_app(_todo_agent()))
    client.post("/api/chat/stream", json={"message": "go", "session_id": "s1"})

    res = client.get("/api/sessions/s1/todos")
    assert res.status_code == 200
    data = res.json()
    assert [t["content"] for t in data["todos"]] == [
        "Design model",
        "Write tests",
        "Document",
    ]
    assert data["todos"][0]["status"] == "completed"


def test_todos_api_empty_for_session_without_todos() -> None:
    client = TestClient(_app(_make_agent([text("hi")])))
    client.post("/api/chat/stream", json={"message": "go", "session_id": "s2"})
    res = client.get("/api/sessions/s2/todos")
    assert res.status_code == 200
    assert res.json()["todos"] == []


def test_max_turns_caps_the_agent_loop() -> None:
    @tool
    async def noop() -> str:
        """A tool that never ends the loop on its own."""
        return "ok"

    # The script would keep calling the tool forever; max_turns must stop it.
    provider = ScriptedProvider([call("noop", {}, call_id=f"c{i}") for i in range(6)])
    agent = Agent(name="bot", model=provider, tools=[noop])
    client = TestClient(_app(agent, max_turns=2))
    res = client.post("/api/chat/stream", json={"message": "go"})
    evs = _parse_sse(res.text)
    assert len(provider.calls) <= 2
    # The cap surfaces as a clean `run_failed` event, not a faulted response.
    assert any(e == "run_failed" for (e, _) in evs)


# ---------------------------------------------------------------- export -


def test_export_md_renders_reasoning_as_visible_blockquote() -> None:
    c = TestClient(
        _app(_make_agent([text("the answer", reasoning="step one\nstep two")]))
    )
    c.post("/api/chat", json={"message": "go", "session_id": "s1"})
    body = c.get("/api/sessions/s1/export?format=md").text
    # No collapsed HTML disclosure widget (it would hide reasoning in PDF).
    assert "<details>" not in body
    assert "<summary>" not in body
    # Reasoning is a visible blockquote with the new label, and every line is quoted.
    assert "> **💭 Thinking**" in body
    assert "> step one" in body
    assert "> step two" in body
    # Thinking comes before the answer (the model reasons first), under one heading.
    assert (
        body.index("### Assistant")
        < body.index("💭 Thinking")
        < body.index("the answer")
    )


def test_export_md_quotes_blank_lines_within_reasoning() -> None:
    c = TestClient(_app(_make_agent([text("ok", reasoning="para one\n\npara two")])))
    c.post("/api/chat", json={"message": "go", "session_id": "s1"})
    body = c.get("/api/sessions/s1/export?format=md").text
    # The blank line stays inside the blockquote as a bare `>` so it doesn't break.
    assert "> para one\n>\n> para two" in body


def test_export_md_omits_thinking_block_when_no_reasoning() -> None:
    c = TestClient(_app(_make_agent([text("just an answer")])))
    c.post("/api/chat", json={"message": "go", "session_id": "s1"})
    body = c.get("/api/sessions/s1/export?format=md").text
    assert "💭 Thinking" not in body
    assert "just an answer" in body


def test_export_json_envelope_shape() -> None:
    """The shape the client-side HTML export consumes (export.js)."""
    c = TestClient(_app(_make_agent([text("the answer", reasoning="because")])))
    c.post("/api/chat", json={"message": "go", "session_id": "s1"})
    data = c.get("/api/sessions/s1/export?format=json").json()
    assert set(data) >= {"session_id", "title", "agent", "messages"}
    assert data["session_id"] == "s1"
    msg = data["messages"][-1]  # the assistant turn
    assert set(msg) >= {"role", "content", "reasoning", "tool_calls"}
    assert msg["reasoning"] == "because"
    assert isinstance(msg["tool_calls"], list)


def test_export_attributes_tool_result_to_its_tool() -> None:
    """MD export labels a tool result with its tool's name; JSON carries the link."""

    @tool
    async def weather(city: str) -> str:
        """Stub tool."""
        return f"{city}:sunny"

    provider = ScriptedProvider(
        [call("weather", {"city": "paris"}, call_id="c1"), text("done")]
    )
    c = TestClient(_app(Agent(name="bot", model=provider, tools=[weather])))
    c.post("/api/chat", json={"message": "go", "session_id": "s1"})

    md = c.get("/api/sessions/s1/export?format=md").text
    assert "**Tool: `weather`**" in md  # the call
    assert "Tool result: `weather`" in md  # the result, attributed to its tool
    assert "paris:sunny" in md

    data = c.get("/api/sessions/s1/export?format=json").json()
    # A tool-result message carries tool_call_id linking it back to the call so a
    # consumer (export.js) can label it.
    result_msg = next(m for m in data["messages"] if m["role"] == "tool")
    assert result_msg["tool_call_id"] == "c1"
    assert result_msg["is_error"] is False
    assert result_msg["images"] == []


async def test_export_json_keeps_tool_errors_and_image_stubs() -> None:
    """The flags entries_to_messages drops: a tool card's export snapshot needs
    them as much as the replayed card does."""
    from lovia.parts import ImagePart, TextPart
    from lovia.transcript import AssistantTextEntry, ToolCallEntry, ToolResultEntry

    store = ChatStore.in_memory()
    await store.session.append(
        "s1",
        [
            ToolCallEntry(call_id="bad", name="fetch", arguments="{}"),
            ToolResultEntry(call_id="bad", output="boom", is_error=True),
            ToolCallEntry(call_id="pic", name="view_image", arguments="{}"),
            ToolResultEntry(
                call_id="pic",
                output="an image",
                parts=[
                    TextPart("an image"),
                    ImagePart(data="iVBORw0KGgo=", mime_type="image/png"),
                ],
            ),
            AssistantTextEntry(content="done"),
        ],
    )
    await store.upsert("s1", agent="bot")
    c = TestClient(_app(_make_agent([text("hi")]), store=store))
    data = c.get("/api/sessions/s1/export?format=json").json()
    results = {m["tool_call_id"]: m for m in data["messages"] if m["role"] == "tool"}
    assert results["bad"]["is_error"] is True
    assert results["pic"]["is_error"] is False
    assert results["pic"]["images"] == [{"index": 0, "mime_type": "image/png"}]


async def test_tool_flags_pair_by_position_when_a_provider_reuses_ids() -> None:
    """One call's failure must not mark another result with the same id —
    in the session view (what a reopened chat replays) and the JSON export."""
    from lovia.transcript import AssistantTextEntry, ToolCallEntry, ToolResultEntry

    store = ChatStore.in_memory()
    await store.session.append(
        "s1",
        [
            ToolCallEntry(call_id="call_0", name="todo_write", arguments="{}"),
            ToolResultEntry(call_id="call_0", output="Updated todo list:\n[ ] a"),
            ToolCallEntry(call_id="call_0", name="fetch", arguments="{}"),
            ToolResultEntry(call_id="call_0", output="boom", is_error=True),
            AssistantTextEntry(content="done"),
        ],
    )
    await store.upsert("s1", agent="bot")
    c = TestClient(_app(_make_agent([text("hi")]), store=store))
    view = c.get("/api/sessions/s1").json()
    flags = [m["is_error"] for m in view["entries"] if m["role"] == "tool"]
    assert flags == [False, True]
    data = c.get("/api/sessions/s1/export?format=json").json()
    flags = [m["is_error"] for m in data["messages"] if m["role"] == "tool"]
    assert flags == [False, True]


def test_export_md_does_not_misattribute_tool_result_with_empty_id() -> None:
    """Empty tool-call ids must not collide and mislabel an unrelated result."""
    from lovia.messages import Message, ToolCall
    from lovia.web.api.serialization import export_md

    msgs = [
        Message(
            role="assistant",
            content=None,
            tool_calls=[ToolCall(id="", name="foo", arguments="{}")],
        ),
        Message(role="tool", content="some result", tool_call_id=""),
    ]
    md = export_md(msgs, title="t", session_id="s")
    assert "Tool result: `foo`" not in md  # no real correlation via an empty id
    assert "Tool result" in md  # falls back to the generic label


# ------------------------------------------------------------- pin / patch -


def test_patch_session_pins_and_reorders_list() -> None:
    c = TestClient(_app(_make_agent([text("a"), text("b")])))
    c.post("/api/chat", json={"message": "first", "session_id": "old"})
    c.post("/api/chat", json={"message": "second", "session_id": "new"})  # most recent

    # Unpinned: most recent first.
    ids = [s["id"] for s in c.get("/api/sessions").json()]
    assert ids == ["new", "old"]
    assert all(s["pinned"] is False for s in c.get("/api/sessions").json())

    # Pin the older one → it jumps to the top and reports pinned.
    res = c.patch("/api/sessions/old", json={"pinned": True}).json()
    assert res["pinned"] is True
    ids = [s["id"] for s in c.get("/api/sessions").json()]
    assert ids == ["old", "new"]

    # Unpin → back to recency order.
    c.patch("/api/sessions/old", json={"pinned": False})
    ids = [s["id"] for s in c.get("/api/sessions").json()]
    assert ids == ["new", "old"]


def test_session_archive_hides_it_until_the_user_returns() -> None:
    c = TestClient(_app(_make_agent([text("a"), text("b"), text("c")])))
    c.post("/api/chat", json={"message": "first", "session_id": "old"})
    c.post("/api/chat", json={"message": "second", "session_id": "new"})

    res = c.patch("/api/sessions/old", json={"archived": True}).json()
    assert res["archived"] is True
    assert [s["id"] for s in c.get("/api/sessions").json()] == ["new"]
    assert [s["id"] for s in c.get("/api/sessions?archived=true").json()] == ["old"]
    # Still there: opened by id, found by a search.
    assert c.get("/api/sessions/old").json()["archived"] is True
    assert [s["id"] for s in c.get("/api/sessions?q=first").json()] == ["old"]

    # A message from the user brings it back.
    c.post("/api/chat", json={"message": "again", "session_id": "old"})
    assert [s["id"] for s in c.get("/api/sessions").json()] == ["old", "new"]
    assert c.get("/api/sessions?archived=true").json() == []


def test_clear_finished_is_kept_on_the_chat_until_taken_back() -> None:
    c = TestClient(_app(_make_agent([text("a"), text("b")])))
    c.post("/api/chat", json={"message": "first", "session_id": "old"})
    c.post("/api/chat", json={"message": "second", "session_id": "new"})

    def cleared(chat: str) -> object:
        return c.get(f"/api/sessions/{chat}").json()["background_cleared"]

    assert cleared("old") == []

    marks = ["cmd:p1", "task:t1@1700000000.5"]
    res = c.patch("/api/sessions/old", json={"background_cleared": marks})
    assert res.status_code == 200
    assert cleared("old") == marks
    # Hiding finished work is not a change to the chat: it keeps its place.
    assert [s["id"] for s in c.get("/api/sessions").json()] == ["new", "old"]
    # Another field leaves it be; the list before takes it back (Undo).
    c.patch("/api/sessions/old", json={"title": "renamed"})
    c.patch("/api/sessions/old", json={"background_cleared": None})
    assert cleared("old") == marks
    c.patch("/api/sessions/old", json={"background_cleared": []})
    assert cleared("old") == []
    # Only the chat it was set on.
    assert cleared("new") == []


def test_clear_finished_takes_a_bounded_list_of_marks_once_each() -> None:
    c = TestClient(_app(_make_agent([text("a")])))
    c.post("/api/chat", json={"message": "first", "session_id": "s"})
    for bad in ("cmd:p1", [1], [""], ["x" * 201], [f"cmd:{i}" for i in range(1001)]):
        res = c.patch("/api/sessions/s", json={"background_cleared": bad})
        assert res.status_code == 422, bad
    res = c.patch("/api/sessions/s", json={"background_cleared": ["a", "b", "a"]})
    assert res.status_code == 200
    assert c.get("/api/sessions/s").json()["background_cleared"] == ["a", "b"]
    res = c.patch("/api/sessions/nope", json={"background_cleared": ["a"]})
    assert res.status_code == 404


async def test_clear_finished_survives_the_store() -> None:
    """Kept in the chat's row: a reopened store (a restart) still has it."""
    store = ChatStore.in_memory()
    await store.upsert("s", agent="bot", title="t")
    await store.set_background_cleared("s", ["cmd:p1", "task:t@12.5"])
    meta = await store.get("s")
    assert meta is not None and meta.background_cleared == ("cmd:p1", "task:t@12.5")
    assert meta.to_dict()["background_cleared"] == ["cmd:p1", "task:t@12.5"]
    await store.set_background_cleared("s", [])
    meta = await store.get("s")
    assert meta is not None and meta.background_cleared == ()


def test_list_sessions_paginates_with_limit_and_offset() -> None:
    c = TestClient(_app(_make_agent([text(str(i)) for i in range(5)])))
    for i in range(5):
        c.post("/api/chat", json={"message": "hi", "session_id": f"s{i}"})

    # Most recent first: s4 … s0.
    ids = [s["id"] for s in c.get("/api/sessions").json()]
    assert ids == ["s4", "s3", "s2", "s1", "s0"]

    page = [s["id"] for s in c.get("/api/sessions?limit=2&offset=2").json()]
    assert page == ["s2", "s1"]
    # Search pages the same way.
    page = [s["id"] for s in c.get("/api/sessions?q=s&limit=2&offset=2").json()]
    assert page == ["s2", "s1"]
    # Past the end → empty, not an error.
    assert c.get("/api/sessions?limit=2&offset=10").json() == []
    # Paged by directory (ChatStore.list covers the cut): these five have
    # none, and such chats all come.
    assert len(c.get("/api/sessions?per_workspace=2").json()) == 5


def test_patch_session_rename_still_works() -> None:
    c = TestClient(_app(_make_agent([text("a")])))
    c.post("/api/chat", json={"message": "hi", "session_id": "s1"})
    res = c.patch("/api/sessions/s1", json={"title": "Renamed"}).json()
    assert res["title"] == "Renamed"
    assert res["pinned"] is False


def test_patch_session_with_an_empty_title_clears_it() -> None:
    c = TestClient(_app(_make_agent([text("a")])))
    c.post("/api/chat", json={"message": "hi", "session_id": "s1"})
    assert c.get("/api/sessions/s1").json()["title"] == "hi"
    res = c.patch("/api/sessions/s1", json={"title": ""})
    assert res.status_code == 200
    assert res.json()["title"] is None
    assert c.get("/api/sessions/s1").json()["title"] is None
    assert [s["title"] for s in c.get("/api/sessions").json()] == [None]
    c.patch("/api/sessions/s1", json={"title": "Back"})
    assert c.patch("/api/sessions/s1", json={"title": "  "}).json()["title"] is None


def test_patch_unknown_session_returns_404() -> None:
    c = TestClient(_app(_make_agent([text("a")])))
    assert c.patch("/api/sessions/nope", json={"pinned": True}).status_code == 404


# ----------------------------------------------------------- server info -


def test_info_single_agent_capabilities() -> None:
    c = TestClient(_app(_make_agent([text("hi")])))
    data = c.get("/api/info").json()
    assert data["title"] == "lovia"
    assert data["agents"] == ["bot"]
    assert data["default_agent"] == "bot"
    # The running code's version, not the installed metadata's (stale under
    # an editable install).
    assert data["version"] == __version__
    # ChatStore.in_memory() wires an InMemoryCheckpointer.
    assert data["features"]["checkpointing"] is True
    # _app disables title generation.
    assert data["features"]["titles"] is False
    # Every flag is always there (the set docs/en/http-api.md lists).
    assert set(data["features"]) == {
        "checkpointing",
        "titles",
        "transcription",
        "workspace",
        "memory",
        "rewind",
        "settings",
        "chat_model",
        "workspace_switch",
        "originals",
        "extensions",
        "restart",
    }
    assert data["features"]["extensions"] is data["features"]["restart"] is False


def test_info_multi_agent_default_is_the_first() -> None:
    app = _app({"alpha": _make_agent([text("a")]), "beta": _make_agent([text("b")])})
    data = TestClient(app).get("/api/info").json()
    assert data["agents"] == ["alpha", "beta"]
    assert data["default_agent"] == "alpha"


def test_info_reflects_custom_title_and_title_flag() -> None:
    app = _app(_make_agent([text("hi")]), title="My Bot", titles=True)
    data = TestClient(app).get("/api/info").json()
    assert data["title"] == "My Bot"
    assert data["features"]["titles"] is True


def test_get_agent_by_name() -> None:
    agent = Agent(
        name="writer",
        model=ScriptedProvider([text("hi")]),
        instructions="be helpful",
    )
    c = TestClient(_app(agent))
    assert c.get("/api/agents/writer").json() == {
        "name": "writer",
        "mode": None,
        "instructions": "be helpful",
        "tools": [],
        "workspace": False,
        "remote": False,
        "vision": True,
        "memory": False,
        "memory_projects": False,
        "goal": False,
        "start_session": False,
        "context_window": None,
        "model": None,
    }
    assert c.get("/api/agents/nope").status_code == 404


def test_agent_info_reports_model_name() -> None:
    # A string model is itself the id; a Provider exposes its `model` attr
    # (ScriptedProvider has none → None, as the exact-dict tests above pin).
    from lovia.web.api.agents import model_name

    assert model_name(Agent(name="a", model="claude-fable-5")) == "claude-fable-5"
    provider = ScriptedProvider([text("hi")])
    provider.model = "scripted-v1"
    assert model_name(Agent(name="b", model=provider)) == "scripted-v1"


def test_usage_dict_includes_cache_counts() -> None:
    from lovia.messages import Usage
    from lovia.web.sse import usage_dict

    d = usage_dict(
        Usage(
            input_tokens=10, output_tokens=2, cache_read_tokens=7, cache_write_tokens=1
        )
    )
    assert d == {
        "input_tokens": 10,
        "output_tokens": 2,
        "cache_read_tokens": 7,
        "cache_write_tokens": 1,
        "total_tokens": 12,
    }


def test_usage_dict_carries_last_input_tokens_when_known() -> None:
    # ``input_tokens`` sums every call's prompt; ``last_input_tokens`` is the
    # final call's alone (the context-fill number). Absent → key omitted, so
    # old records and clients see an unchanged shape.
    from lovia.messages import Usage

    from lovia.web.sse import usage_dict

    u = Usage(input_tokens=35, output_tokens=5)
    assert usage_dict(u, last_input_tokens=25)["last_input_tokens"] == 25
    assert "last_input_tokens" not in usage_dict(u)


def test_chat_usage_reports_last_input_tokens() -> None:
    # Scripted turns report input_tokens=1 each; with a tool loop the REST
    # response's cumulative input is 2 while the final prompt stays 1.
    @tool
    async def add(a: int, b: int) -> int:
        return a + b

    agent = Agent(
        name="bot",
        model=ScriptedProvider(
            [call("add", {"a": 1, "b": 2}, call_id="c1"), text("3")]
        ),
        tools=[add],
    )
    res = TestClient(_app(agent)).post("/api/chat", json={"message": "1+2?"}).json()
    assert res["usage"]["input_tokens"] == 2
    assert res["usage"]["last_input_tokens"] == 1


# ----------------------------------------------------- delete-all + limit -


def test_delete_all_sessions() -> None:
    c = TestClient(_app(_make_agent([text("a"), text("b")])))
    c.post("/api/chat", json={"message": "one"})
    c.post("/api/chat", json={"message": "two"})
    assert len(c.get("/api/sessions").json()) == 2

    r = c.delete("/api/sessions")
    assert r.status_code == 200
    assert r.json() == {"ok": True}
    assert c.get("/api/sessions").json() == []


def test_sessions_limit_caps_results() -> None:
    c = TestClient(_app(_make_agent([text(str(i)) for i in range(3)])))
    for i in range(3):
        c.post("/api/chat", json={"message": f"m{i}"})
    assert len(c.get("/api/sessions").json()) == 3
    assert len(c.get("/api/sessions?limit=2").json()) == 2


async def test_reconnect_view_does_not_duplicate_user_message() -> None:
    """An interrupted run's user input appears exactly once.

    get_session rebuilds the view as ``session.load() + snapshot.entries``. The
    in-flight input lives only in the checkpoint until the run succeeds, so the
    two halves are disjoint — the user message must not be doubled.
    """
    import httpx

    from lovia.checkpointer import RunHead
    from lovia.messages import Usage
    from lovia.transcript import AssistantTextEntry, InputEntry

    app = _app(_make_agent([text("done")]))
    store: ChatStore = app.state.deps.store
    sid = "sess-reconnect"

    # A prior, already-persisted exchange.
    await store.session.append(
        sid,
        [
            InputEntry(role="user", content="first question"),
            AssistantTextEntry(content="first answer"),
        ],
    )
    await store.upsert(sid, agent="bot")
    # An interrupted run: its own input + partial output live in the checkpoint,
    # not yet in the session.
    await store.checkpointer.append(
        "run-1",
        [
            InputEntry(role="user", content="second question"),
            AssistantTextEntry(content="partial answer"),
        ],
        RunHead(agent_name="bot", usage=Usage(), turns=1, status="interrupted"),
    )
    await store.set_active_run_id(sid, "run-1")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        res = await ac.get(f"/api/sessions/{sid}")
    assert res.status_code == 200
    data = res.json()

    assert data["active_run_id"] == "run-1"
    user_msgs = [e["content"] for e in data["entries"] if e["role"] == "user"]
    assert user_msgs == ["first question", "second question"]  # not doubled
    assert any("partial answer" in str(e["content"]) for e in data["entries"])


# ------------------------------------------------------- API/UI decoupling -


def test_ui_false_serves_api_without_html() -> None:
    app = create_app(
        _make_agent([text("hi")]),
        ui=False,
        store=ChatStore.in_memory(),
        titles=False,
    )
    c = TestClient(app)
    assert c.get("/").status_code == 404  # no bundled chat page
    assert c.get("/static/js/core/api.js").status_code == 404  # no /static mount
    assert c.get("/api/agents").status_code == 200  # API still works


def test_ui_true_serves_bundled_page_and_static() -> None:
    c = TestClient(_app(_make_agent([text("hi")])))  # ui defaults to True
    resp = c.get("/")
    page = resp.text
    assert "<html" in page.lower()
    assert "vendor/marked.min.js" in page  # the markdown renderer is bundled in
    # Mermaid (2.6 MB) loads on the first diagram, not with every page.
    assert "mermaid.min.js" not in page
    # The shell must revalidate so a new build's version-stamped asset URLs are
    # picked up right after an upgrade (see _asset_token in app.py).
    assert resp.headers["cache-control"] == "no-cache"
    # Static assets live under a version-stamped prefix (the cache-busting seam);
    # the bare /static path no longer exists, so a heuristically-cached shell
    # can't load stale bytes from it.
    assert c.get("/static/js/core/api.js").status_code == 404
    m = re.search(r'/static/([^/"]+)/js/main\.js', page)
    assert m, "page should reference a versioned static prefix"
    token = m.group(1)
    api_js = c.get(f"/static/{token}/js/core/api.js")
    assert api_js.status_code == 200
    assert "immutable" in api_js.headers["cache-control"]  # cache forever
    assert f'href="/static/{token}/favicon.svg"' in page
    favicon = c.get(f"/static/{token}/favicon.svg")
    assert favicon.status_code == 200
    assert favicon.headers["content-type"].startswith("image/svg+xml")


def test_static_assets_are_gzipped_when_the_browser_accepts_it(tmp_path) -> None:
    import os

    from fastapi import FastAPI

    from lovia.web.app import _ImmutableStaticFiles

    big = b"export const x = 1;\n" * 200  # bytes: no newline translation on Windows
    (tmp_path / "big.js").write_bytes(big)
    (tmp_path / "small.js").write_bytes(b"export {};\n")
    app = FastAPI()
    app.mount("/s", _ImmutableStaticFiles(directory=str(tmp_path)))
    c = TestClient(app)
    gz = {"accept-encoding": "gzip, deflate, br"}

    r = c.get("/s/big.js", headers=gz)
    assert r.headers["content-encoding"] == "gzip"
    assert r.headers["content-type"].startswith("text/javascript")
    assert "immutable" in r.headers["cache-control"]
    assert r.headers["vary"] == "Accept-Encoding"
    assert int(r.headers["content-length"]) < 200  # 4,000 bytes of one line, compressed
    assert "accept-ranges" not in r.headers  # ranges would count uncompressed bytes
    assert r.content == big  # httpx decoded it

    plain = c.get("/s/big.js", headers={"accept-encoding": "identity"})
    assert "content-encoding" not in plain.headers
    assert plain.headers["content-length"] == "4000"
    assert plain.headers["etag"] != r.headers["etag"]  # two representations, two tags
    for refused in ("gzip;q=0", "gzip; q=0.", "br"):
        res = c.get("/s/big.js", headers={"accept-encoding": refused})
        assert "content-encoding" not in res.headers, refused
    assert "content-encoding" not in c.get("/s/small.js", headers=gz).headers
    ranged = c.get("/s/big.js", headers={**gz, "range": "bytes=0-9"})
    assert ranged.status_code == 206 and "content-encoding" not in ranged.headers

    # HEAD describes the same representation GET sends.
    head = c.head("/s/big.js", headers=gz)
    assert head.headers["content-encoding"] == "gzip"
    assert head.headers["content-length"] == r.headers["content-length"]
    assert head.headers["etag"] == r.headers["etag"]

    # A revalidation is answered for the representation the encoding picks,
    # with its cache headers.
    match = c.get("/s/big.js", headers={**gz, "if-none-match": r.headers["etag"]})
    assert match.status_code == 304
    assert match.headers["vary"] == "Accept-Encoding"
    assert "immutable" in match.headers["cache-control"]
    other = c.get("/s/big.js", headers={**gz, "if-none-match": plain.headers["etag"]})
    assert other.status_code == 200 and other.headers["content-encoding"] == "gzip"
    since = {**gz, "if-modified-since": r.headers["last-modified"]}
    assert c.get("/s/big.js", headers=since).status_code == 304
    plain_match = {
        "accept-encoding": "identity",
        "if-none-match": plain.headers["etag"],
    }
    assert c.get("/s/big.js", headers=plain_match).status_code == 304

    # An edit while the server runs (development) is served fresh, not the
    # copy compressed before it.
    (tmp_path / "big.js").write_bytes(b"export const y = 2;\n" * 300)
    st = (tmp_path / "big.js").stat()
    os.utime(tmp_path / "big.js", ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    again = c.get("/s/big.js", headers=gz)
    assert again.headers["content-encoding"] == "gzip"
    assert again.content == b"export const y = 2;\n" * 300


def test_build_api_router_is_embeddable() -> None:
    from fastapi import FastAPI

    from lovia.web.api import RouterDeps, build_api_router

    deps = RouterDeps(
        agents={"bot": _make_agent([text("hi")])},
        store=ChatStore.in_memory(),
    )
    app = FastAPI()
    app.include_router(build_api_router(deps))
    c = TestClient(app)
    # The probe belongs to the app (create_app serves it), not the API.
    assert c.get("/healthz").status_code == 404
    assert c.get("/api/agents").json() == [
        {
            "name": "bot",
            "mode": None,
            "instructions": "",
            "tools": [],
            "workspace": False,
            "remote": False,
            "vision": True,
            "memory": False,
            "memory_projects": False,
            "goal": False,
            "start_session": False,
            "context_window": None,
            "model": None,
        }
    ]


# --------------------------------------------------- mid-run injection ----


def test_inject_no_active_run_is_not_accepted() -> None:
    c = TestClient(_app(_make_agent([text("hi")])))
    r = c.post("/api/chat/inject", json={"session_id": "nope", "message": "x"})
    assert r.status_code == 200
    assert r.json() == {"accepted": False}


def test_inject_looks_the_run_up_again_after_its_content_resolves(monkeypatch) -> None:
    # Resolving attachments awaits (a remote chat's are on another machine):
    # a run that ends meanwhile is no longer there to steer.
    from types import SimpleNamespace

    from lovia.parts import TextPart
    from lovia.web.api import chat as chat_api

    app = _app(_make_agent([text("hi")]))
    ended = SimpleNamespace(
        agent=None,
        is_task=False,
        inject=lambda *a, **k: pytest.fail("steered a run that ended"),
    )
    lookups: list[str] = []

    def get(session_id: str) -> object:
        lookups.append(session_id)
        return ended if len(lookups) == 1 else None  # live, then gone

    async def resolve(message, attachments, agent, folder):  # type: ignore[no-untyped-def]
        return [TextPart(message)]

    monkeypatch.setattr(app.state.deps.supervisor, "get", get)
    monkeypatch.setattr(chat_api, "user_content", resolve)
    r = TestClient(app).post(
        "/api/chat/inject", json={"session_id": "s", "message": "x"}
    )
    assert r.json() == {"accepted": False}
    assert lookups == ["s", "s"]


def test_inject_rejects_empty_message() -> None:
    c = TestClient(_app(_make_agent([text("hi")])))
    r = c.post("/api/chat/inject", json={"session_id": "s", "message": "   "})
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_inject_mid_run_emits_user_injected_event() -> None:
    import asyncio

    import httpx

    release = asyncio.Event()

    @tool
    async def block() -> str:
        """Block until the test releases the run."""
        await release.wait()
        return "unblocked"

    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("after")])
    agent = Agent(name="bot", model=provider, tools=[block])
    app = _app(agent)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        collected: list[str] = []

        async def consume() -> None:
            async with ac.stream(
                "POST", "/api/chat/stream", json={"message": "go", "session_id": "s1"}
            ) as res:
                async for line in res.aiter_lines():
                    collected.append(line)

        consumer = asyncio.create_task(consume())

        # Wait until turn 1 is actually underway (the model has been called) so
        # the injection is mid-run — an earlier inject would be drained at turn
        # 1's start and land before the tool call.
        for _ in range(250):
            if provider.calls:
                break
            await asyncio.sleep(0.02)
        else:
            consumer.cancel()
            raise AssertionError("run never reached turn 1")
        r = await ac.post(
            "/api/chat/inject", json={"session_id": "s1", "message": "meanwhile"}
        )
        assert r.json().get("accepted")

        release.set()  # let the tool finish → turn 2 drains the injected message
        await asyncio.wait_for(consumer, timeout=5)

    evs = _parse_sse("\n".join(collected))
    kinds = [e[0] for e in evs]
    assert "input_injected" in kinds
    payload = next(d for (e, d) in evs if e == "input_injected")
    assert payload["content"] == "meanwhile"
    assert payload["origin"] == "user"
    # It lands between the first turn's tool call and the run's end.
    assert (
        kinds.index("tool_call_started")
        < kinds.index("input_injected")
        < kinds.index("run_completed")
    )


@pytest.mark.asyncio
async def test_leftover_message_auto_chains_into_next_run() -> None:
    import httpx

    from lovia.messages import Usage
    from lovia.transcript import FinishDelta, TextDelta, UsageDelta

    class ChainProvider:
        name = "chain"
        supports_json_schema = False

        def __init__(self) -> None:
            self.deps = None
            self.sid = "s1"
            self.n = 0

        async def stream(
            self, entries, *, tools=None, response_format=None, settings=None
        ):
            self.n += 1
            if self.n == 1:
                # Pushed after this run's turn-start drain → a leftover that
                # seeds the next run over the same connection.
                self.deps.supervisor.get(self.sid).mailbox.push("again")
                yield TextDelta(text="first")
            else:
                yield TextDelta(text="second")
            yield UsageDelta(usage=Usage(input_tokens=1, output_tokens=1))
            yield FinishDelta(reason="stop")

    provider = ChainProvider()
    app = _app(Agent(name="bot", model=provider))
    provider.deps = app.state.deps

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        collected: list[str] = []
        async with ac.stream(
            "POST", "/api/chat/stream", json={"message": "go", "session_id": "s1"}
        ) as res:
            async for line in res.aiter_lines():
                collected.append(line)

    evs = _parse_sse("\n".join(collected))
    kinds = [e[0] for e in evs]
    # Two runs over one connection: two `run_completed`, a single `session` envelope.
    assert kinds.count("run_completed") == 2
    assert kinds.count("session") == 1
    deltas = "".join(d["delta"] for (e, d) in evs if e == "text_delta")
    assert deltas == "firstsecond"
    # The leftover reaches the next run as a rendered user turn (not silent input).
    injected = [d["content"] for (e, d) in evs if e == "input_injected"]
    assert injected == ["again"]
    # The run (and its mailbox) was torn down once the chain finished.
    assert app.state.deps.supervisor.get("s1") is None


@pytest.mark.asyncio
async def test_inject_then_cancel_does_not_chain() -> None:
    import asyncio

    import httpx

    release, entered = asyncio.Event(), asyncio.Event()

    @tool
    async def block() -> str:
        """Block until released."""
        entered.set()
        await release.wait()
        return "ok"

    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("after")])
    agent = Agent(name="bot", model=provider, tools=[block])
    app = _app(agent)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        collected: list[str] = []

        async def consume() -> None:
            async with ac.stream(
                "POST", "/api/chat/stream", json={"message": "go", "session_id": "s1"}
            ) as res:
                async for line in res.aiter_lines():
                    collected.append(line)

        consumer = asyncio.create_task(consume())
        # Inside the tool, so the first turn has run and the message queues.
        await asyncio.wait_for(entered.wait(), timeout=5)
        for _ in range(100):
            r = await ac.post(
                "/api/chat/inject", json={"session_id": "s1", "message": "queued"}
            )
            if r.json().get("accepted"):
                break
            await asyncio.sleep(0.02)
        else:
            consumer.cancel()
            raise AssertionError("inject was never accepted")

        # Cancel instead of releasing the tool: the run stops, no next run.
        await ac.post("/api/chat/cancel", params={"session_id": "s1"})
        release.set()
        await asyncio.wait_for(consumer, timeout=5)

    # Only the first turn ran; the mailbox was cleaned up; no second run.
    assert len(provider.calls) == 1
    assert app.state.deps.supervisor.get("s1") is None


@pytest.mark.asyncio
async def test_uninject_withdraws_a_queued_message() -> None:
    import asyncio

    import httpx

    release, entered = asyncio.Event(), asyncio.Event()

    @tool
    async def block() -> str:
        """Block until released."""
        entered.set()
        await release.wait()
        return "ok"

    provider = ScriptedProvider([call("block", {}, call_id="c1"), text("after")])
    agent = Agent(name="bot", model=provider, tools=[block])
    app = _app(agent)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        collected: list[str] = []

        async def consume() -> None:
            async with ac.stream(
                "POST", "/api/chat/stream", json={"message": "go", "session_id": "s1"}
            ) as res:
                async for line in res.aiter_lines():
                    collected.append(line)

        consumer = asyncio.create_task(consume())
        # Inside the tool, so the first turn has drained the empty mailbox.
        await asyncio.wait_for(entered.wait(), timeout=5)
        inj_id = None
        for _ in range(100):
            d = (
                await ac.post(
                    "/api/chat/inject", json={"session_id": "s1", "message": "oops"}
                )
            ).json()
            if d.get("accepted"):
                inj_id = d["id"]
                break
            await asyncio.sleep(0.02)
        else:
            consumer.cancel()
            raise AssertionError("inject was never accepted")

        # Withdraw it before the run drains it.
        r = await ac.post("/api/chat/uninject", json={"session_id": "s1", "id": inj_id})
        assert r.json() == {"removed": True}

        release.set()  # turn 2 runs with nothing queued
        await asyncio.wait_for(consumer, timeout=5)

    evs = _parse_sse("\n".join(collected))
    assert "input_injected" not in [e[0] for e in evs]
    # The model never saw the withdrawn message.
    assert all("oops" not in str(m.content) for msgs in provider.calls for m in msgs)


# ----------------------------------------------------------- phase-1 fixes -


def test_chat_rejects_empty_message() -> None:
    c = TestClient(_app(_make_agent([text("hi")])))
    assert c.post("/api/chat", json={"message": "   "}).status_code == 422
    # Stream: an empty message with no live run to attach to is also a 422 —
    # and must not leave an empty "New chat" row behind.
    assert c.post("/api/chat/stream", json={"message": ""}).status_code == 422
    assert c.get("/api/sessions").json() == []


def test_coerce_handles_datetime_fields_in_structured_output() -> None:
    import datetime as dt
    import json as _json

    from pydantic import BaseModel

    from lovia.web.sse import _coerce

    class Report(BaseModel):
        title: str
        due: dt.datetime

    out = _coerce(Report(title="x", due=dt.datetime(2026, 7, 5, 12, 0)))
    # Must round-trip through json.dumps — the SSE `done` event depends on it.
    assert _json.loads(_json.dumps(out)) == {"title": "x", "due": "2026-07-05T12:00:00"}


# ------------------------------------------------------------- rewind API -


def test_rewind_endpoint_edits_history() -> None:
    agent = _make_agent([text("a1"), text("a2"), text("a3")])
    c = TestClient(_app(agent))
    sid = c.post("/api/chat", json={"message": "one"}).json()["session_id"]
    c.post("/api/chat", json={"message": "two", "session_id": sid})

    res = c.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 1})
    assert res.status_code == 200
    data = res.json()
    assert data["removed"] == 2  # user "two" + its reply
    contents = [m["content"] for m in data["entries"]]
    assert contents == ["one", "a1"]

    # The session continues cleanly from the rewound state.
    out = c.post("/api/chat", json={"message": "two v2", "session_id": sid})
    assert out.json()["output"] == "a3"
    transcript = c.get(f"/api/sessions/{sid}").json()["entries"]
    assert [m["content"] for m in transcript] == ["one", "a1", "two v2", "a3"]


def test_rewind_to_zero_and_unknown_turn() -> None:
    c = TestClient(_app(_make_agent([text("a1")])))
    sid = c.post("/api/chat", json={"message": "one"}).json()["session_id"]
    assert (
        c.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 5}).status_code == 404
    )
    res = c.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 0})
    assert res.status_code == 200
    assert res.json()["entries"] == []


def test_rewind_refused_while_run_is_live() -> None:
    app = _app(_make_agent([text("hi")]))
    c = TestClient(app)
    sid = c.post("/api/chat", json={"message": "one"}).json()["session_id"]
    # A live supervised run owns the session — rewinding under it would let
    # the run's wind-down resurrect the tail.
    app.state.deps.supervisor._controllers[sid] = object()
    try:
        res = c.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 0})
        assert res.status_code == 409
    finally:
        app.state.deps.supervisor._controllers.pop(sid, None)


def test_rewind_clears_stale_resume_pointer() -> None:
    import asyncio

    store = ChatStore.in_memory()
    c = TestClient(_app(_make_agent([text("a1")]), store=store))
    sid = c.post("/api/chat", json={"message": "one"}).json()["session_id"]
    asyncio.run(store.set_active_run_id(sid, "r-stale"))

    res = c.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 0})
    assert res.status_code == 200
    # The stale pointer would offer a reconnect that replays the undone tail.
    assert asyncio.run(store.get_active_run_id(sid)) is None


def test_rewind_unsupported_store_501_and_feature_flag() -> None:
    from lovia.session import Session
    from lovia.stores import InMemorySession

    class _NoRewindSession(Session):
        """Protocol-only store — no off-protocol rewind."""

        def __init__(self) -> None:
            self._inner = InMemorySession()

        async def segments(self, session_id):
            return await self._inner.segments(session_id)

        async def append(self, session_id, entries, *, run_id=None, meta=None):
            return await self._inner.append(
                session_id, entries, run_id=run_id, meta=meta
            )

        async def clear(self, session_id):
            await self._inner.clear(session_id)

    store = ChatStore(_NoRewindSession(), meta_path=":memory:")
    c = TestClient(_app(_make_agent([text("a1")]), store=store))
    assert c.get("/api/info").json()["features"]["rewind"] is False
    sid = c.post("/api/chat", json={"message": "one"}).json()["session_id"]
    res = c.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 0})
    assert res.status_code == 501

    # The bundled stores advertise support.
    c2 = TestClient(_app(_make_agent([text("x")])))
    assert c2.get("/api/info").json()["features"]["rewind"] is True


def test_rewind_reaches_into_a_stale_resumable_checkpoint() -> None:
    # An interrupted run's user turns live only in its checkpoint; the GET
    # view splices them in, so the client can ask to rewind to one. That must
    # resolve as "drop the checkpoint, keep the whole stored transcript" —
    # not a 404 for a turn the user can plainly see.
    import asyncio

    from lovia import Usage
    from lovia.checkpointer import RunSnapshot
    from lovia.transcript import AssistantTextEntry, InputEntry

    store = ChatStore.in_memory()
    c = TestClient(_app(_make_agent([text("a1")]), store=store))
    sid = c.post("/api/chat", json={"message": "one"}).json()["session_id"]
    snap = RunSnapshot(
        run_id="r-int",
        agent_name="bot",
        entries=[
            InputEntry(role="user", content="two"),
            AssistantTextEntry(content="partial"),
        ],
        usage=Usage(),
        turns=1,
        status="interrupted",
    )
    asyncio.run(store.checkpointer.append(snap.run_id, snap.entries, snap.head))
    asyncio.run(store.set_active_run_id(sid, "r-int"))

    # The spliced view renders both user turns.
    view = c.get(f"/api/sessions/{sid}").json()
    users = [m["content"] for m in view["entries"] if m["role"] == "user"]
    assert users == ["one", "two"]

    # An out-of-range ordinal (stale client) must refuse WITHOUT destroying
    # the resumable checkpoint.
    assert (
        c.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 5}).status_code == 404
    )
    assert asyncio.run(store.get_active_run_id(sid)) == "r-int"
    assert asyncio.run(store.checkpointer.load("r-int")) is not None

    res = c.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 1})
    assert res.status_code == 200
    data = res.json()
    assert data["removed"] == 0  # nothing stored was dropped
    assert [m["content"] for m in data["entries"]] == ["one", "a1"]
    assert asyncio.run(store.get_active_run_id(sid)) is None
    assert asyncio.run(store.checkpointer.load("r-int")) is None

    # Past everything that ever existed → still a 404.
    assert (
        c.post(f"/api/sessions/{sid}/rewind", json={"user_turn": 5}).status_code == 404
    )


def test_lifespan_wraps_lovias_own(monkeypatch) -> None:
    """The app's resources open before lovia's machinery and close after it."""
    from contextlib import asynccontextmanager

    log: list[str] = []
    real = RouterDeps.lifespan

    @asynccontextmanager
    async def lovia_lifespan(self, app=None):
        log.append("lovia up")
        async with real(self, app):
            yield
        log.append("lovia down")

    monkeypatch.setattr(RouterDeps, "lifespan", lovia_lifespan)

    @asynccontextmanager
    async def resources(app):
        log.append("open")
        yield {"pool": "the-pool"}
        log.append("close")

    agent = Agent(name="bot", model=ScriptedProvider([]))
    app = create_app(
        agent, titles=False, store=ChatStore.in_memory(), lifespan=resources
    )

    @app.get("/probe")
    async def probe(request: Request) -> dict[str, str]:
        return {"pool": request.state.pool}

    with TestClient(app) as c:
        assert log == ["open", "lovia up"]
        assert c.get("/probe").json() == {"pool": "the-pool"}
    assert log == ["open", "lovia up", "lovia down", "close"]
