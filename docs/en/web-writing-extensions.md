# Writing an extension

An extension adds to `lovia web`: pages in the sidebar, tools for the
assistant, or a connection to a chat app. This page takes one from an empty
directory to a package someone installs. Installing, updating and removing
one are in [Settings and CLI → Extensions](web-settings.md#extensions).

The assistant knows this too: `lovia web` ships it the skill
`write-lovia-extension` ([Skills](web-settings.md#skills)), the same workflow read
from the installed lovia. Ask it for an extension and it writes the project,
tests it, and hands you the directory or wheel to install.

## What an extension is

A Python package with one entry point in the `lovia.web.extensions` group. At
each start `lovia web` imports it and calls its function with an
`ExtensionContext`; the `Extension` it returns says what to add. Nothing more
to learn: a page is [`window.lovia`](web-extensions.md), a tool is a
[`@tool`](tools.md) added with `Agent.clone()`, data goes over the
[HTTP API](http-api.md).

- **It runs as lovia itself**, in its process, with its access to files,
  keys and chats. There is no sandbox: whoever installs it trusts it.
- **It is loaded at start.** An install, update or removal takes effect at the
  next start.
- **It lives out of the assistant's reach.** Its install and its data are in
  `<home>/extensions/<id>/`, which the assistant's tools neither read nor
  write. Work on it in its source project.

Something smaller may do. A page script of an app you build yourself is
[`ChatUI(scripts=)`](web-extensions.md#extension-scripts); tools any MCP client can
use are an [MCP server](mcp.md), which Settings adds without code in lovia's
process.

## Start a project

```bash
lovia web init-extension notes          # writes notes/; the id is its name
lovia web init-extension . --id notes   # or into this empty directory
```

It writes a project of its own, which needs nothing but the environment
`lovia[web]` is in: a tool (`notes_add_note`), a route (`/ext/notes/notes`)
and a page in the sidebar (`view.js`, `view.css`), its notes kept in SQLite
in `ctx.data`; a test that runs it on a real `lovia web` with a scripted
model ([Testing one](#testing-one)); `lovia.d.ts`, which types the page's
`window.lovia`; and a README on testing, previewing and handing it over. It
prints the command that runs the tests with this very Python — the one with
lovia, which a bare `python` beside a `uv tool` or pipx install often isn't.

```text
notes/
├── pyproject.toml      the package lovia-notes, its entry point, its host extra
├── README.md
├── lovia.d.ts
├── src/lovia_notes/
│   ├── __init__.py
│   └── static/view.js, view.css
└── tests/test_extension.py
```

The id is lowercase letters and digits, words joined by single `-`, and
doesn't start with `lovia`: the package is `lovia-<id>`, the module
`lovia_<id>`, and the tool, the URLs, the view and the CSS classes all take
the id (the classes after `ext-` when it starts with a digit). A directory
with anything in it is refused. After upgrading lovia,
`lovia web init-ui notes --types` refreshes `lovia.d.ts`.

[`examples/extensions/reading-list`](https://github.com/cymoo/lovia/tree/main/examples/extensions/reading-list)
is another whole one: the assistant saves links with a tool, a page lists
them.

## The entry point

The entry point's name is the extension's id; it names the function:

```toml
[project.entry-points."lovia.web.extensions"]
notes = "lovia_notes:extension"
```

```python
from lovia.web.extensions import Extension, ExtensionContext


def extension(ctx: ExtensionContext) -> Extension:
    return Extension()  # every field is optional
```

A package has one such entry point. **The function may run more than once:**
each start of `lovia web` calls it, and under `--reload` the first process
calls it to check the app, then each restart again. Have it build the
`Extension` and no more — open nothing, start nothing, migrate nothing. Work
that keeps running (a connection, a poll, a task reading
[`ctx.events()`](#following-the-server)) and one-off work at start (a data
migration) go in `lifespan`, which only the process that serves enters,
before the first run, and leaves after the last one ended.

## `Extension`

| Field | What it adds |
| --- | --- |
| `static`, `scripts` | A directory served at `/ext/<id>/static/`, and the ES modules in it the page loads — where a page calls [`lovia.registerView`](web-extensions.md#views). A view registered under the extension's own id gets **Open** in Settings → Extensions, so a page opened once in a while (a setup page) can do without a sidebar link (`nav`), or start under the sidebar's More with `nav: { pinned: false }` |
| `styles` | Stylesheets in `static`, linked in the page's head after lovia's own (extensions in id order), so a view never draws unstyled |
| `router` | A FastAPI `APIRouter` at `/ext/<id>/`, behind the same check as the API, which refuses a request before its body is read |
| `lifespan` | Runs while the server does (`FastAPI(lifespan=)`'s shape): what keeps running, such as a chat app's connection ([Chat bridges](#chat-bridges)) |
| `customize` | The agent in, the one to serve out, as [`default_app(customize=)`](web-server.md#three-ways-in): tools for the assistant and its background child alike; [`is_task_run()`](web-server.md#three-ways-in) tells a task's run. It runs at start and after every save in Settings. What it can't do is refused, [below](#what-customize-may-change) |
| `skills` | Skill directories in the package — a package directory, not a single-module extension — (`Path(__file__).parent / "skills"`, or `"skills"`, taken from the package's directory), each holding `<name>/SKILL.md` subdirectories: the assistant's [skills](web-settings.md#skills), after every other directory's |
| `needs_setup` | `() -> bool`, for an extension that can do nothing until the user sets it up on its own page (a token to paste, an account to bind): while it returns `True`, Settings → Extensions marks the row **needs setup**, and **Open** reads **Set up**. Asked on the event loop each time the list is read, so make it a plain function that answers from memory. A connection that drops is not setup: say that on your page. From lovia 1.5.0: name it in the [`host` extra](#declare-the-lovia-version) |

The page's files must be in the wheel: each name in `scripts` and `styles`
is a file in `static`, and a `skills` directory is in the package, or the
extension fails to load and its row says which. A file the source has and an
install lacks is package data the build left out; see what `pyproject.toml`
ships (the scaffold's lists `static/*` and `skills/**/*`).

### What `customize` may change

`customize` adds to the agent; what lovia web rebuilds for every chat it
leaves alone. Each extension's gets lists of its own, so one that raises
half-way changes nothing, and what it returns is refused — the extension's
row says why, and the others go on — when it:

- replaces the base `instructions`, which come from Settings and the
  project's `AGENTS.md`: add a fragment with `agent.with_instructions(fn)`;
- replaces, adds or removes the workspace plugin;
- adds, removes or replaces the `Skills` plugin: ship skills with `skills`;
- gives two tools or two plugins one name: prefix yours with the
  extension's id. Settings' MCP servers are the plugin `mcp` already, so an
  `MCP(...)` of your own takes a `name=`;
- replaces an `approval_handler` an earlier extension set: an agent has one.

### Skills it ships

An extension's skills sit in its install, which the assistant's file and
shell tools can't read, so the chat's skill rules tell it to read their files
with `read_skill_file`, and to copy a bundled script into the workspace with
its file tools before running it. Only text files within that tool's size
limit copy that way, so keep what a skill bundles to those.

## `ExtensionContext`

| Member | What it is |
| --- | --- |
| `data` | The extension's own directory: kept across updates, deleted on removal. Keep everything there |
| `api` | An `httpx.AsyncClient` already signed in to this server's [HTTP API](http-api.md) over loopback, streams included; closed when the server stops. For this server only: it carries its credentials |
| `model()` | A model this server is configured with, [below](#a-model-of-its-own) |
| `events()` | What happens on the server, [below](#following-the-server) |

Keep `ctx` in a closure for what runs later: a tool, a route, the lifespan.

### A model of its own

For a model call of the extension's own (translate, summarize, classify),
`ctx.model()` hands over the model chat titles use (Settings → Models' aux
model, else the chat model); `ctx.model("chat")` the one the assistant runs
on. It goes into a small agent of the extension's own, so no chat appears in
the sidebar, and, like titles, the call is recorded nowhere:

```python
async def summarize(text: str) -> str:
    agent = Agent(name="summary", instructions="One line.", model=ctx.model())
    return (await agent.run(text)).output
```

Call it per job, not in the function itself: it follows a model changed in
Settings without a restart, and raises `UserError` while no model is
configured.

### Following the server

To act on what happens on the server — a run started or finished, a chat
created, retitled or rewound — read `ctx.events()` from a task the
`lifespan` starts: the [lifecycle events](http-api.md#lifecycle-events) as
`(name, data)`, reconnecting by itself after a drop. What happened while it
was away is not sent again, so each (re)connection first yields
`("open", {})`, the moment to read what you show; a drop yields
`("close", {})`. It ends when the server stops:

```python
async def follow() -> None:
    async for name, data in ctx.events():
        if name == "open":
            await refresh()  # nothing is replayed: read what is
        elif name == "run_finished":
            await announce(data["session_id"], data["status"])
```

## The page

The modules in `scripts` run in the chat page and reach it through
`window.lovia` — [Extending the page](web-extensions.md) is the whole of it.
What an extension uses most:

- **A view** is a page of its own in place of the chat:
  `lovia.registerView('<id>', { title, nav, render })`. `nav` puts a link to
  it in the sidebar ([Views](web-extensions.md#views)).
- **`lovia.fetch(path)`** calls the extension's routes (`/ext/<id>/…`) and
  the API: it adds the
  [path prefix](web-security.md#serving-under-a-path-prefix) and hands a
  `401` to the page's sign-in (the token prompt, or the app's `login_url`).
  A bare `fetch('/api/…')` works as well, but misses the prefix behind a
  proxy. For a URL the browser loads by itself (`<img src>`, a link),
  `lovia.url(path)` adds the prefix.
- **`lovia.on('lifecycle', …)`** hears the server's lifecycle events; on
  `event: 'open'`, read again what the view shows
  ([Events](web-extensions.md#events)).
- **The look** comes from the `--lv-` tokens and the
  [form controls](web-extensions.md#form-controls), so a view follows light,
  dark and Settings → Appearance.
- **An element that floats over the page** goes on `document.body` with
  `position: fixed; z-index: var(--lv-z-float)`: over the chat, the views and
  the top bar, under a phone's drawers, dialogs, menus and toasts. Inside a
  part of the page the token means nothing: that part has a level of its own.
- **Browser storage**: start your `localStorage` and `sessionStorage` keys
  with the extension's id and a colon (`notes:corner`). Keys that start with
  `lovia-` are the page's own.

## Reviewing approvals

To look at a call before its [approval card](web-ui.md#approvals) goes out,
give the assistant an `approval_handler` with `customize`. `"allow"` runs that
one call, `"ask"` puts the card up as usual; it only ever approves — it never
denies, and remembers nothing:

```python
async def review(request: ApprovalRequired, run: RunContext[Any]) -> str:
    if request.call.name == "reports_preview":  # a tool you know has no side effects
        return "allow"
    return "ask"


def extension(ctx: ExtensionContext) -> Extension:
    return Extension(customize=lambda agent: agent.clone(approval_handler=review))
```

A model as the reviewer: keep the function's `ctx` in a closure and call
`ctx.model()` on each review (the handler's `RunContext` has no `model()`),
in an agent of its own with no tools. Show it the call, why it asks and what
the user said themselves — not tool results or the assistant's words, which
are where injected text argues its own case. Write it `async def`: the 10
seconds hold only for one; it only judges — no side effects — and sets its
own timeouts on network calls.

## Chat bridges

An extension that lets a person talk to the assistant from a chat app
(Telegram, WeChat, Slack…) receives the app's messages in its `lifespan` or
on a route; `lovia.web.bridge` does the rest — one chat per peer, replies,
approvals and questions sent back once each, `/new` and `/stop`, files.
[Chat bridges](web-bridges.md) is the guide.

## Outbound HTTP

`ctx.api` is for this server alone. For calls to other services, build a
client that follows lovia's proxy and TLS settings:

```python
import httpx

from lovia import client_options


async def post(url: str, payload: dict) -> None:
    async with httpx.AsyncClient(timeout=15, **client_options()) as client:
        (await client.post(url, json=payload)).raise_for_status()
```

([Networking](providers.md#networking-timeouts-proxies-tls) says what it
sets.)

## Testing one

`lovia.web.testing.serve_extension()` serves an extension straight from its
project directory (the one with its `pyproject.toml`) on a real `lovia web`,
listening on `127.0.0.1`, with a [scripted model](testing.md) behind it.
Nothing needs installing, and it needs no pytest:

```python
from pathlib import Path

from lovia.testing import ScriptedProvider, call, text
from lovia.web.testing import serve_extension

PROJECT = Path(__file__).parents[1]  # the directory with pyproject.toml


async def test_a_note_is_kept(tmp_path: Path) -> None:
    model = ScriptedProvider(
        [call("notes_add_note", {"text": "buy milk"}), text("Noted.")]
    )
    async with serve_extension(PROJECT, model=model, root=tmp_path) as web:
        res = await web.client.post("/api/chat", json={"message": "Note: buy milk"})
        assert res.json()["output"] == "Noted."
        notes = await web.client.get("/ext/notes/notes")
        assert notes.json() == ["buy milk"]
```

- **What you get.** `web.client` is an `httpx.AsyncClient` signed in to the
  server: the [HTTP API](http-api.md) and the extension's `/ext/<id>/`,
  streams included. `web.url` is its address, for a browser; pass your own
  `token=` to sign a page in with `?token=`. `web.workspace` is where the
  assistant works, `web.data` the extension's `ctx.data`.
- **The project, from source.** The package is imported from `src/` or from
  beside `pyproject.toml`, which names it, its version and its one entry
  point. Another copy of it that would be imported instead (an earlier
  install, say) stops the test before any of its code runs. So does a
  namespace package (no `__init__.py`) when another part of it is installed
  elsewhere.
- **One model for every call.** `model` answers the assistant, a chat that
  picks another model, and `ctx.model()`. Chats get no generated title, so
  every turn of the script is the chat's. Without `model`, a run fails at its
  first model call: enough to test pages and routes.
- **Its own home, offline.** The server reads nothing of this machine's
  lovia: not its home, its installed extensions, its global skills or its
  models, and it asks nothing online. The assistant's skills are the
  extension's alone, without lovia's own `write-lovia-extension`. Outbound
  calls of the extension's own are yours to replace.
- **A restart.** `root` (a temporary directory by default, removed at the
  end) holds the home and the workspace; enter again with the same `root`
  and the server starts again with what the last one left. `prepare(data)`
  runs before the extension's function, to put in place what it reads at
  start (an account, say).
- **Failures raise.** An extension that doesn't load, mount, customize the
  assistant or enter its lifespan raises `UserError` on entry, naming the
  stage, with the cause chained.
- One such server per process at a time: entering a second while one runs
  raises `UserError`. `unittest.IsolatedAsyncioTestCase`
  runs it as well as pytest does.

These arguments and fields are what [Stability](#stability) covers; how the
server is built inside is not.

### In a browser

To test the page, give the server a token and open `web.url` with it; here
with [Playwright](https://playwright.dev/python/)'s async API, in the same
test file:

```python
from playwright.async_api import async_playwright


async def test_the_page_lists_a_note(tmp_path: Path) -> None:
    model = ScriptedProvider(
        [call("notes_add_note", {"text": "buy milk"}), text("Noted.")]
    )
    async with serve_extension(PROJECT, model=model, root=tmp_path, token="t") as web:
        await web.client.post("/api/chat", json={"message": "Note: buy milk"})
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page()
            await page.goto(f"{web.url}/?token=t&view=notes", wait_until="domcontentloaded")
            await page.get_by_text("buy milk", exact=True).wait_for()
            await browser.close()
```

`?token=` signs the page in, `?view=<id>` opens the view at start. Wait for
`domcontentloaded`, then for what you look for — never for `networkidle`:
the page keeps the event stream open, so the network never goes idle.
Playwright's sync API doesn't run inside an async test.

## Run from source

```bash
lovia web --dev-extension ./notes --reload
```

serves the extension of a project directory (the one with its
`pyproject.toml`) straight from its source, beside the assistant you use
every day, to try it by hand. Nothing is installed.

- **The project, from source.** Read as the [test server](#testing-one)
  reads it: the package from `src/` or from beside `pyproject.toml`, its
  name, version and one entry point written there. Another copy of the
  package that would be imported instead stops the start before any of its
  code runs. Its dependencies are not installed: a missing one is named on
  its row, with how to add it to the environment lovia runs in.
- **Your settings, its own chats.** The models and Settings are the home's
  (`~/.lovia`, or `--home`): a save in Settings changes that `config.json`.
  Chats, run records and schedules go to
  `<home>/dev-extensions/_chats/lovia.db` (`--db` names another, but never
  `<home>/lovia.db` nor the file `LOVIA_DB` names, which is not read), so a
  `lovia web` already running on the home is never cut off, nor its
  schedules run twice — and its chats aren't listed here. `ctx.data` is
  `<home>/dev-extensions/<id>/`, not
  the data of an installed extension with the same id; two projects with the
  same id share it.
- **That extension alone.** No installed extension is loaded, and nothing
  of them is cleaned up. Settings → Extensions lists the project, its
  version and why it failed, if it did; it installs, updates and removes
  none, and has no Restart now. It listens on its own port, as any `lovia
  web`: give `--port` while your usual one holds the default. It listens on
  loopback only: a `--host` (or `LOVIA_HOST`) other machines reach is
  refused.
- **`--reload` restarts it** when a `.py` file or the `pyproject.toml` in the
  project changes (`--reload-dir` watches more), reading the project again;
  a restart cuts off an answer that is streaming, and calls the function
  again ([The entry point](#the-entry-point)). For JS and CSS, reload the
  page. **It runs whatever is saved there:** whoever can write to the
  directory — a person, or an assistant working in it — can run code in
  lovia's process.
- Not with `--app` (or `LOVIA_APP`), nor with `--no-extensions`.

## Hand it over

Build a wheel and install it, or the project directory, in **Settings →
Extensions** (a path on the machine `lovia web` runs on); publish it to PyPI
and it installs by name. Then restart `lovia web`.

```bash
python -m pip wheel --no-deps -w dist .   # or: uv build
```

Before an install or update is kept, lovia checks what the installer staged:
one entry point in the group, under a valid id, and the lovia it runs on
(below); one that fails them is refused, saying why, and nothing is kept. A
page file or skills directory the wheel left out fails the load
([`Extension`](#extension)): the extension's row says why, and the rest of
the server starts as usual.

### Declare the lovia version

An extension names the lovia it runs on in an extra called `host`, one
requirement on `lovia` (or `lovia[web]`) with a version range:

```toml
[project]
dependencies = []  # what lovia lacks, and only that

[project.optional-dependencies]
host = ["lovia[web]>=0.9.491"]
```

- **Checked before it is kept and before it is imported.** An install or
  update checks what the installer staged before anything is replaced; each
  start, and a test or preview from source, check before importing it. One
  outside the range is refused, saying the range, this lovia and what to do.
  Installing a project directory or an sdist builds it first, so its build
  backend has run by the time of the check. A
  failed update leaves the installed release and its `data/` as they were; a
  start after lovia changed shows the row as an error and starts the rest. A
  prerelease of lovia counts as in a range it falls in.
- **Never installed with it.** No install asks for the extra, so it never
  brings a lovia of its own: lovia, and what it brings (`fastapi`, `httpx`,
  `pydantic`…), come from the `lovia web` that loads it. Put in
  `dependencies` only what lovia lacks. An install that puts a lovia beside
  the extension anyway — one in `dependencies`, or a dependency's — is
  refused. In a development environment of the extension's own,
  `pip install -e ".[host]"` gets that lovia.
- **A lower bound.** `init-extension` writes the lovia it was made with;
  lower it once the tests pass on an older one. An upper bound such as `<1`
  turns the extension off on that release's first day: add one only for a
  release you know it breaks on.
- **Only this shape.** A `host` extra holds one entry, `lovia` or
  `lovia[web]` with a range: an empty one, a URL, no range, or another
  package beside it is refused, and an entry with a marker (`; python_version
  …`) doesn't count as that one. An extension without a `host` extra is not
  checked. Nor is any by a lovia from before the convention, which doesn't
  know it.

## In an app of your own

[`default_app()`](web-server.md#three-ways-in) loads no extension by
itself; `lovia web` loads them around it. An app of your own that serves it
takes the same three steps:

```python
from lovia.web import default_app
from lovia.web.extensions import Extensions, api_base_url

HOME = "~/.lovia"
extensions = Extensions(HOME, base_url=api_base_url("127.0.0.1", 8000)).load()
app = default_app(**extensions.app_options(), home=HOME)
extensions.mount(app)  # then serve app on 127.0.0.1:8000
```

- `base_url` is where the server listens: `ctx.api` calls it. With a token,
  give both the same one: `Extensions(…, token=TOKEN)`, `default_app(…,
  token=TOKEN)`.
- `app_options()` is `default_app`'s `ui`, `lifespan`, `customize` and
  `extension_skills` (lovia's own skill directory, then those they ship:
  [Skills](web-settings.md#skills)). To pass your own
  `ui`, `lifespan` or `customize` as well, combine yours with those.
- Settings → Extensions works as in `lovia web`, without **Restart now**:
  after an install, update or removal, restart the server yourself.
  `readonly=True` or `workspace=None` installs and updates none, as
  `--readonly` and `--no-workspace` do. The home is the one `lovia web` uses
  by default, so what it installed there loads here too.

Loading extensions this way (`Extensions`, `api_base_url`) is experimental:
[Stability](stability.md#not-covered) leaves it out.

## Stability

[Stability](stability.md#covered) names what lovia keeps working across
releases — `Extension`, `ExtensionContext`, the entry point
group, `/ext/<id>/`, `lovia.web.bridge`, `lovia.web.testing` and the
`extensions` key of `lovia web contract` — and
[what it doesn't](stability.md#not-covered). [Upgrading](upgrading.md) lists
the breaking changes.

`lovia web contract` prints those names as JSON, read from the installed
lovia: snapshot it in your tests and diff on upgrade.

## See also

- [Settings and CLI → Extensions](web-settings.md#extensions) — installing, updating and removing one
- [Settings and CLI → Skills](web-settings.md#skills) — `write-lovia-extension`, this workflow for the assistant
- [Extending the page](web-extensions.md) — all of `window.lovia`
- [Chat bridges](web-bridges.md) — a chat app as an extension
- [HTTP API](http-api.md) — what `ctx.api` and `lovia.fetch` call
- [lovia-extensions](https://github.com/cymoo/lovia-extensions) — the official extensions, as examples
