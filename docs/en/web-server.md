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
serve(create_app(agent, db_path="lovia.db"), host="127.0.0.1", port=5683)
```

`lovia web init myapp` starts a project around `create_app`: `app.py` serves
an agent with one tool, `test_app.py` tests it offline
([Testing a web app](testing.md#testing-a-web-app)), and `ui/` is the
[page's customization directory](web-customizing.md). Run it with
`LOVIA_MODEL=<model> lovia web --app app:app --reload`.

This page covers serving: the three ways in, `create_app()`'s options, and
the features the server runs. The rest of the web guide:

- [Build your own harness](web-tutorial.md) — a tutorial, from `lovia web init` to a tested app.
- [Customizing the page](web-customizing.md) — the `ui/` directory, template blocks, design tokens, `data-part`, wording.
- [Extending the page](web-extensions.md) — `window.lovia`: scripts, events, tool cards, commands, views, UI components.
- [Authentication and security](web-security.md) — `token` and `auth=`, a path prefix, the security checklist, a CSP.

## Three ways in

Two functions build an app, and they answer three different needs:

- **`create_app(agent)` serves the agent you built, as you built it.** Its
  defaults follow the core library and decide nothing for you; the page shows
  what your agent can use. Everything on this page below is about it.
- **`create_app(agent, settings_dir=...)` serves the agent you built on the
  models the people using it configure** in Settings → Models. The page adds
  that tab, the model chip and the first-run setup, and none of the
  assistant's other settings ([Models from Settings](#models-from-settings)).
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

| | `default_app()` / `lovia web` | `create_app(agent, settings_dir=)` | `create_app(agent)` |
| --- | --- | --- | --- |
| The agent | Built from `config.json`: skills, memory, todos, web search, scheduled runs, background subagents, a workspace | Yours, on a model from Settings | Yours |
| Settings (models, assistant, skills, MCP, web search), the model chip, first-run setup | Yes | Models, the model chip and first-run setup only | No — you configure in code |
| The project's `AGENTS.md` and `.agents/skills`, per chat | Yes | With `WorkspaceSwitch(agent_for=)` | With `WorkspaceSwitch(agent_for=)` |
| Permission-mode chip | Every mode the launch allows | With `workspaces=WorkspaceSwitch()` | With `workspaces=WorkspaceSwitch()` |
| Max turns / follow-ups / approval timeout | `500` / on / 60 s | `200` / off / none | `200` / off / none |
| Chat history | `<home>/lovia.db` | `./.lovia/<agent>.db` | `./.lovia/<agent>.db` |

`default_app(*, home="~/.lovia", workspace=".", readonly=False,
lock_workspace=False, db_path=None, originals=True, customize=None, ...)`: the
first five are the command line's own switches (`--home`, `DIR` or
`--no-workspace` for `None`, `--readonly`, `--lock-workspace`, `--db`).
`originals=False` keeps no earlier versions of the files a chat changes.
`extension_skills` is part of what [`Extensions.app_options()`](web-writing-extensions.md#in-an-app-of-your-own)
hands over. The rest — `title`, `budget`, `max_background_runs`,
`token`, `auth`, `desktop`, `ui`, `cors_origins`, `lifespan`, `run_deps`, `tracer` — are
`create_app`'s, with the same meaning; a save in Settings leaves them as given.

`customize(agent)` is handed each agent the configuration builds — the
assistant and its background child alike — and returns the one to serve,
under the same name. It runs at start and again after every save in Settings.
Add tools, plugins, hooks or instruction fragments. The base
`instructions` (from Settings and the project's `AGENTS.md`), the workspace
and the `Skills` plugin are rebuilt for each chat, so an agent that replaced
any of them is refused with a `UserError`: add instructions with
`agent.with_instructions(fn)`, and skill directories in Settings → Skills.

To keep something out of the tasks the assistant hands off, ask the run, not
the agent: a fork runs the assistant itself. `is_task_run()` is true while a
run is in a background task chat (a subagent's, fresh or fork, including a
message to it, a follow-up and a resume), and false in the person's own chats
and outside a served run. Call it in a plugin's `setup`:

```python
from lovia import PluginInstance
from lovia.web import is_task_run


class Capture:
    name = "capture"

    async def setup(self, ctx):
        if is_task_run():  # what a task is told is no to-do of the person's
            return PluginInstance()
        return PluginInstance(tools=[capture_todo])


def customize(agent):
    return agent.clone(plugins=[*agent.plugins, Capture()])
```

What a plugin leaves out changes a fork's prompt, so the fork can't reuse the
parent's cached one. Where that matters, keep the tools and instructions and
refuse the calls with a [tool guardrail](guardrails.md#tool-guardrails) in
`PluginInstance(tool_guardrails=...)` instead.

Don't change an agent's `model` here. Models belong to **Settings → Models**:
a chat's own pick, a subagent's model and the compaction window are all worked
out from the profiles there, and none of them knows about a model the hook
swapped in. To fix the model in code, build the agent yourself and serve it
with `create_app`.

`lovia web --app mymodule:app` serves an app built any of these ways, so a customized
`default_app` keeps the command line's `--host`, `--port` and logging flags.
While you develop it, add `--reload` to restart the server whenever its code
changes ([CLI options](web-settings.md#cli-options)).

## Your own Agent from the command line

Create `app.py`:

```python
from lovia import Agent

assistant = Agent(
    name="assistant",
    instructions="Answer clearly and use tools when they improve accuracy.",
    model="<model>",
)
```

Then run:

```bash
lovia web --app app:assistant
```

`--app MODULE:ATTR` accepts one Agent, a `{name: agent}` mapping, or an app
built with `create_app()` (or a zero-argument factory returning any of them).
An app is served as built — your own auth, storage, and UI options — with the
CLI still handling host, port, logging, and the startup banner; options it
would otherwise pass to `create_app()` (`--token`, `--db`, `--title`, …) are
ignored with a warning. For Python deployment and ASGI integration, see
[`create_app()` and `serve()`](#create_app-and-serve).

To keep everything `lovia web` offers and add to it — a tool, a plugin, your own
auth — build the same app in code with
[`default_app()`](#three-ways-in) and serve that. To serve your
own Agent but let the people using it pick and configure the models here,
build it with no model and pass
[`create_app(agent, settings_dir=...)`](#models-from-settings).

The interface renders GitHub-flavored Markdown, highlighted code, Mermaid, and
inline images. The default Agent is told about these capabilities; a custom
Agent is not. Add `SURFACE_NOTE` when you want the model to use them deliberately:

```python
from lovia.web import SURFACE_NOTE

assistant = Agent(
    name="assistant",
    instructions="Answer clearly.\n\n" + SURFACE_NOTE,
    model="<model>",
)
```

## Models from Settings

Build the agent with no model and name a directory for the settings:

```python
from lovia import Agent, tool
from lovia.web import create_app, serve


@tool
def lookup(key: str) -> str:
    """Look a key up."""
    return key


agent = Agent(name="data-analyst", instructions="Answer from the data.", tools=[lookup])
serve(create_app(agent, settings_dir="~/.my-app"))
```

`settings_dir` is a directory. Its `config.json` holds the model connections
and their API keys, in the same format as `lovia web`'s
[home](web-settings.md#the-home-directory). The directory is created if missing
and protected as that home is: owner-only, with a `.gitignore` that ignores
everything; a repository's root, or a directory whose `.gitignore` doesn't
ignore everything, is refused.

The page shows Settings → Models, the [model chip](web-settings.md#models-and-switching)
in the composer, and the first-run setup while no model is configured. It shows
none of the assistant's settings: no Assistant, Skills, MCP, Web search or
Voice input tab, and General holds only the browser's own preferences.

- **Every run is on a configured model**: the chat's pick, else the default.
  A save in Settings serves the same agents on the new model; your code does
  not run again. Instructions, tools, plugins, hooks and workspace stay as you
  built them. With several agents, all run on the default model.
- **What follows the model.** An agent's `Compaction` (the default context
  policy) is replaced by one sized to the profile's context window; a policy
  of another kind, and `create_app(context_policy=)`, stay as given. A
  subagent built with no model runs on its chat's model. Titles use the model
  with the aux role, else the default. The vision role's `describe_image` tool is attached only
  when every served agent has a local workspace.
- **What stays in code**: `max_turns=`, and voice input, `transcribe=`.
- **Refused at startup** with a `UserError`: an agent with a model of its
  own; `title_model=`; a `settings_dir` inside an agent's
  local workspace, where its tools could read the keys.

The file has more than this mode reads. The top-level System proxy is not
read: a model whose own System proxy is left at Default follows how the server
was started (`LOVIA_HTTP_TRUST_ENV`, else the machine's proxy). Neither is
`assistant.max_turns`, nor the rest of `assistant`, `search`, `skills`, `mcp`
and `voice`; a save writes them back unchanged. A model's Note for the
assistant has no effect.

`lovia web --home` can use the same directory, so both share one set of keys.
Each then changes the other's default model, and a save by one reaches the
other on its next save or restart, not at once.

`config.json` holds the keys in plain text: keep it away from what the agent
works on ([Security checklist](web-security.md#security-checklist)).

Moving from a model in environment variables: drop `model=model_from_env()`
and pass `settings_dir=`.

## `create_app()` and `serve()`

`serve(target, *, host="127.0.0.1", port=5683, allowed_hosts=(), **uvicorn_kwargs)` runs an app
from `create_app()`, or builds one with the defaults when given an Agent (or a
`{name: agent}` mapping) directly — `serve(agent)` is the quickest start.
Server options such as `log_level`, `ssl_certfile`, and `root_path`
([behind a proxy](web-security.md#serving-under-a-path-prefix)) pass through to uvicorn. The
app runs in this one process: for `reload` or `workers`, or another ASGI server, skip `serve()`.
On loopback an app with neither `token` nor `auth` answers this machine's
own address and its own pages alone, as `lovia web` does
([details](web-security.md#lovia-web-on-this-machine)).

`create_app(agent_or_agents, ...)` options:

| Option | Default | Description |
| --- | --- | --- |
| `agent_or_agents` | required | One Agent or a `{name: agent}` mapping; the first is the default, for a request that names none |
| `db_path` / `store` / `session` | `./.lovia/<agent>.db` | Transcript and chat metadata storage |
| `max_turns` / `budget` / `retry` / `context_policy` | `200` / `None` / `None` / `None` | Settings applied to every served Run; `max_turns` may also be a `{name: n}` mapping, one per agent (`200` for any left out). A background subagent task runs on its `Subagents` plugin's own `max_turns` / `budget` where it sets them, and on these where it doesn't |
| `tracer` | `None` | Span recorder for served Runs |
| `titles` / `title_model` | `True` / Agent model | Generate conversation titles in the background |
| `followups` | `False` | Tell each chat's agent it may end an answer with next questions the user sends in one click (see below) |
| `settings_dir` | `None` | A directory whose `config.json` holds the models Settings → Models configures; the agents are built with no model and take no `title_model` (see [Models from Settings](#models-from-settings)) |
| `transcribe` | `None` | Speech-to-text for [voice input](#voice-input) (experimental) |
| `suspend_after` | `None` | Suspend a run whose approval card is unanswered after N seconds: it keeps its checkpoint and frees its slot, and answering the card resumes it |
| `question_channel` | `None` | The `HumanChannel` your `ask_human` tool was built with; its questions render as cards in the chat (see [Questions from the Agent](web-ui.md#questions-from-the-agent)) |
| `elicitations` | `None` | The `Elicitations` whose `ask` your MCP servers were given; what they ask the user mid-call renders as cards in the chat (see [below](#questions-from-an-mcp-server)) |
| `max_background_runs` | `8` | Concurrent supervised Runs; excess starts return 429 |
| `scheduler_poll` | `1.0` | Seconds between checks for due [schedules](#scheduling) |
| `wire_subagents` | `True` | Run the tasks of a `Subagents` Plugin left on its default execution mode under the server's supervision (see [Background subagents](web-ui.md#background-subagents)); `False` leaves every Plugin as configured |
| `workspaces` | `None` | A `WorkspaceSwitch`: each chat picks its own directory and permission mode (see [below](#per-chat-directories-and-permission-modes)) |
| `ui` | `True` | `False` serves the API only; a `ChatUI` customizes the bundled page (below) |
| `cors_origins` | `None` | Allowed browser origins; unset sends no CORS headers |
| `token` / `auth` | `None` | Bearer-token guard for business API routes, or your own FastAPI dependency (see [Authentication](web-security.md#authentication)) |
| `desktop` | `None` | [Show in Finder / Open in editor](web-files.md#files-and-go-to-file), which act on the server's own machine: `None` offers them when the app has neither `token` nor `auth` (a personal app on loopback), `False` never. `True` with `token` or `auth` is refused |
| `lifespan` | `None` | Your own resources' lifespan, as for `FastAPI(lifespan=...)` (see below) |
| `run_deps` | `None` | Builds each run's `RunContext.deps` from the page's context and the request's identity (see [Run deps](#run-deps)) |
| `title` | `"lovia"` | Page title and the API's reported title |
| `config_runtime` | `None` | Internal: the Settings page's configuration API, which `default_app()` passes. Leave it unset; call [`default_app()`](#three-ways-in) for an app that Settings configures |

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
| `welcome_title` / `welcome_description` | lovia's copy, in the user's language | The welcome (the blank chat state)'s copy; the description may be a list of short lines. A value set here is one string, shown in every language: for copy per language, leave these unset and set `messages[lang]["welcome.title"]` / `["welcome.description"]` (see [Wording and languages](web-customizing.md#wording-and-languages)) |
| `welcome_examples` | `()` | Clickable starter prompts on the welcome (clicking fills the composer) |
| `login_url` | `None` | Where a signed-out user goes under `auth=` (see [Authentication](web-security.md#authentication)) |
| `assets` | `None` | Your UI directory: an `index.html` override, stylesheets, images, scripts (see [Customizing the page](web-customizing.md)) |
| `scripts` | `()` | JS modules the page imports before it starts, e.g. component renderers (see [Extension scripts](web-extensions.md#extension-scripts)) |
| `styles` | `()` | Stylesheets loaded after the bundled one |
| `logo` / `favicon` | `None` | An image replacing the sidebar's title / the tab icon (with a `favicon`, lovia's mark beside the title goes too) |
| `messages` | `{}` | UI strings per language: overrides, extra languages, and keys for your own template (see [Wording and languages](web-customizing.md#wording-and-languages)) |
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

### Questions from your own Agent

A custom Agent must share one `HumanChannel` between the Tool and the Web app:

```python
from lovia import Agent
from lovia.tools import HumanChannel, ask_human
from lovia.web import create_app, serve

channel = HumanChannel()
agent = Agent(name="bot", model="<model>", tools=[ask_human(channel)])
serve(create_app(agent, question_channel=channel, suspend_after=60))
```

How the card behaves is in
[Questions from the Agent](web-ui.md#questions-from-the-agent).

### Questions from an MCP server

An MCP server may [ask the user](mcp.md#servers-that-ask-the-user) in the
middle of a tool call. Give the servers the `ask` of one `Elicitations` and
the app the object itself:

```python
from lovia import Agent
from lovia.plugins.mcp import MCP, MCPServerStdio
from lovia.web import Elicitations, create_app, serve

desk = Elicitations(timeout=600)
tests = MCPServerStdio(name="tests", command="tests-mcp", elicitation=desk.ask)
agent = Agent(name="bot", model="<model>", plugins=[MCP(tests)])
serve(create_app(agent, elicitations=desk))
```

`timeout` is how many seconds a request waits before the server is told
`cancel`; the default, `None`, waits as long as its tool call does. Nothing
is suspended or stored: an unanswered request is over when its time or its
run is. How the card behaves is in
[Questions from an MCP server](web-ui.md#questions-from-an-mcp-server).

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

## Attachments

In an app you build with `create_app` — a multi-user one, say:

- **Storage follows the `ChatStore`**: `attachments/` next to its database,
  so a store per user isolates their attachments, and removing a user's
  directory removes them. `ChatStore(..., attachments_dir=...)` puts them
  elsewhere.
- **The routes**: `POST /api/sessions/{id}/attachments` and
  `GET /api/sessions/{id}/attachments/{name}` (see
  [HTTP API](http-api.md)). A new chat's page mints its 32-hex id before
  the first upload and sends with it; the page only ever sees file names.
- **Give the agent a workspace config, not a bound session.** A
  `LocalWorkspace` or `RemoteWorkspace` takes any file. An agent bound to a
  session you opened yourself takes no uploads: that one session serves
  every chat. An agent without a workspace takes images, inline, when its
  model sees them — `/api/agents` reports `vision`, and a `"vendor:model"`
  string is resolved for it.
- **Every run gets the folder's two rules** — readable, never writable.
  Your `denied_paths` still win: deny the data
  directory and the tools can't read attachments (images still go inline).
  A custom workspace backend has no policy for them to join.
- **Limits are process-wide** (`LOVIA_MAX_UPLOAD_MB`,
  `LOVIA_UPLOAD_ALLOWED_EXT`): one server can't set them per user yet.

What users see is in [Files and changes](web-files.md#attachments).

## Follow-up suggestions

```python
create_app(agent, followups=True)
```

Each chat's agent is told, in a short addition to its instructions, that it
may end an answer with up to three questions the user might ask next, written
as Markdown links to `#ask`:

```markdown
- [How do I add auth to this endpoint?](#ask)
```

The page draws such a link in an answer as a chip, and a click sends its text
as the user's next message, as a typed one would go (mid-run, into the run).
A list of only such links, tight or loose, is a row of chips. When one is
clearly the best next step, the model links it to `#ask!` instead —
`- [Run the tests](#ask!)` — and the page draws that chip a step up: a darker
outline and a leading arrow (only the first, should it mark more); anywhere
else it is a plain link still.
The links are part of the answer, so history, copy and export keep them as
written. No extra model call is made. A task's agent (a subagent's chat) is
not told: its answer is a report to its parent. Off by default; the bundled
`lovia web` CLI turns it on, and Settings → Assistant turns it off for the
next message.

Want other suggestions? Leave `followups` off and tell your agent in its own
`instructions` when to write `[question](#ask)` links: the page sends any of
them the same way.

## Voice input

!!! note "Experimental"

    The route and the Python names below may still change (see
    [Stability](stability.md#not-covered)). What it looks like in the
    bundled page is in [Using lovia web](web-ui.md#voice-input).

`transcribe` turns one recorded take into text. A client posts an audio file
to [`POST /api/transcribe`](http-api.md#endpoints) (the page sends WAV; a chat
bridge may send OGG, MP3 or M4A as it is) and inserts the text it gets back;
the server keeps nothing, and the service's key never reaches the browser. Off by default: a take is uploaded to a third party and billed.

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
`TranscriptionRequest` (`audio`: the file's bytes; `media_type`: its type,
`audio/wav` from the page) and returns the text; raise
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
contributes `start_session(instruction, title=None, workspace=None)`. It opens a new top-level
chat that runs the current chat's agent on `instruction` at once, in the
context of the run that called it, and returns `{session_id, title, status}`.
The new chat links back to the one that started it (`origin.kind == "spawn"`)
but belongs to no one: deleting either chat leaves the other, and its answer
is not reported back. It needs no approval, since the chat is visible right
away and `max_background_runs` bounds it; at that limit the call fails and
leaves no chat behind.

`workspace` — the absolute path of a directory on this machine — puts the new
chat there instead of in the current chat's directory, in the same permission
mode: a git worktree the agent just made, another project. It takes
[`workspaces=`](#per-chat-directories-and-permission-modes) and a directory
that allows; a remote location, a relative path, or a call from a task's chat
is refused. This one asks first, with "always allow in this chat" on offer,
because a chat's file tools write its own directory without asking — except
in a mode whose shell runs unasked (Full access) on this machine, which
reaches that directory anyway. A chat on another host or in a container is
always asked.

## Introspection

`Introspection()` gives the agent read-only tools for questions about the app
it runs in, so it never goes looking in lovia's database for them:

| Tool | Returns |
| --- | --- |
| `list_workspaces()` | The page's workspace list, with each one's chat count (no tasks, nothing archived) and which one this chat works in |
| `list_chats(query="", workspace=None, archived=False, limit=20)` | Chats, pinned first, then most recent: id, title, workspace, last activity. A `query` lists title matches first, then the chats where it was said, each with a piece of what was said. `workspace` takes a root or a listed name |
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
and `cancelled` settle it). `waiting` lets an answer stand while the chat has
a background command running in its workspace, or a detached
[`Subagents`](multi-agent.md) child — each wakes the chat when it ends — until
the next message or notice arrives; with neither running, it counts as
`active`.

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

## See also

- [Build your own harness](web-tutorial.md) — the tutorial, start to finish
- [Customizing the page](web-customizing.md) and [Extending the page](web-extensions.md) — the chat page
- [Authentication and security](web-security.md) — before anyone else uses it
- [Using lovia web](web-ui.md) and [Settings and CLI](web-settings.md) — built-in browser experience and CLI
- [HTTP API](http-api.md) — endpoints, SSE wire format, and `ChatStore`
- [Tools: approval](tools.md#tool-approval) — server-side approval flow
