# lovia

[![PyPI](https://img.shields.io/pypi/v/lovia)](https://pypi.org/project/lovia/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/lovia/)
[![CI](https://github.com/cymoo/lovia/actions/workflows/ci.yml/badge.svg)](https://github.com/cymoo/lovia/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/cymoo/lovia/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-cymoo.github.io%2Flovia-black)](https://cymoo.github.io/lovia/)

**English** | [简体中文](https://github.com/cymoo/lovia/blob/main/README-zh.md)

**One agent loop, three ways to use it.** lovia is a Python agent framework you
can import as a library, run as a ready-made assistant in your browser, or take
apart to build your own. Each layer is built on the one below, so going from a
script to a product never means switching frameworks. The core depends only on
`httpx`, `pydantic` and `pyyaml`; everything else is opt-in.

| Use lovia as… | What you get | Start with |
| --- | --- | --- |
| [**A library**](https://github.com/cymoo/lovia#a-library) | An agent loop in ordinary Python: tools, streaming, sessions, approvals, context management | `pip install lovia` |
| [**A ready-made harness**](https://github.com/cymoo/lovia#a-ready-made-harness-lovia-web) | A local assistant that works in your project folders, with files, shell, memory, skills and MCP | `pip install "lovia[web]"`, then `lovia web` |
| [**The base for your own**](https://github.com/cymoo/lovia#the-base-for-your-own-harness) | That assistant as a toolkit: add tools, brand the page, add views, or keep only the API | `lovia[web]`, then `default_app()` or `create_app()` |

## A library

```bash
pip install lovia
export OPENAI_BASE_URL=https://your-endpoint/v1  # any OpenAI-compatible endpoint
export OPENAI_API_KEY=...
```

```python
from lovia import Agent, tool


@tool
def get_order(order_id: str) -> str:
    """Look up an order's status by id."""
    return f"Order {order_id}: shipped 2 days ago, arriving Thursday."


agent = Agent(
    name="support",
    instructions="Look the order up before answering, in one or two sentences.",
    model="glm-5.3",  # a model your endpoint serves
    tools=[get_order],
)

print(agent.run_sync("Where is my order A-1042?").output)
```

From async code, use `await Runner.run(agent, ...)`, or `Runner.stream(...)` for
typed events. For Anthropic, set `ANTHROPIC_API_KEY` and write
`model="anthropic:<model>"`
([configure a model](https://cymoo.github.io/lovia/quickstart/#2-configure-a-model)).

What the loop gives you, each a few lines away:

- [**Tools**](https://cymoo.github.io/lovia/tools/) from typed functions, run
  concurrently, whose result can be the answer as is
  ([`return_direct`](https://cymoo.github.io/lovia/tools/#the-result-as-the-answer-return_direct)),
  and can [report progress](https://cymoo.github.io/lovia/tools/#reporting-progress)
  while they run; and [**structured output**](https://cymoo.github.io/lovia/structured-output/)
  validated into Pydantic models.
- [**Multi-agent**](https://cymoo.github.io/lovia/multi-agent/) by
  agent-as-tool, or background subagents that report back, message their
  parent mid-run when it must know, and take follow-ups — fresh, or forked from the conversation so far, on a model
  picked per task.
- [**Approvals**](https://cymoo.github.io/lovia/tools/#tool-approval) for
  sensitive tools: answer from any UI, or suspend the run until someone does.
- [**Sessions and checkpoints**](https://cymoo.github.io/lovia/sessions-and-checkpoints/):
  conversations persist, and a crashed run resumes where it stopped, without
  repeating a call that may already have run unless its tool is idempotent.
- [**Context compaction**](https://cymoo.github.io/lovia/context/) that never
  rewrites the transcript and keeps provider prompt caches warm.
- [**A workspace**](https://cymoo.github.io/lovia/workspace/): file and shell
  tools under one policy for paths and commands, locally, over SSH, or in a
  container.
- [**Plugins**](https://cymoo.github.io/lovia/plugins/): Skills, MCP, Todo and
  long-term Memory, built on the same extension point you get.
- [**Guardrails**](https://cymoo.github.io/lovia/guardrails/),
  [**retries and budgets**](https://cymoo.github.io/lovia/budgets/),
  [**cancellation and steering**](https://cymoo.github.io/lovia/cancellation/),
  and [**offline testing**](https://cymoo.github.io/lovia/testing/).

**→ [Cheatsheet](https://cymoo.github.io/lovia/cheatsheet/)**, every feature in
one snippet · [Quickstart](https://cymoo.github.io/lovia/quickstart/) ·
[Examples](https://github.com/cymoo/lovia/tree/main/examples), a numbered path
of runnable scripts

## A ready-made harness: `lovia web`

```bash
pip install "lovia[web]"
lovia web
```

Open `http://127.0.0.1:5683` and add a model on first launch. New chats work in
the directory you started from; `lovia web ~/code/app` picks another. It checks
PyPI for a newer lovia every few hours and shows the upgrade command, never
installing anything; `LOVIA_UPDATE_CHECK=0` turns that off.

![The lovia web UI](https://raw.githubusercontent.com/cymoo/lovia/main/docs/images/web-ui.webp)

*A profile charted in the chat, the fix it wrote, and on the right what is
still running in the background: two tasks and two commands.*

- **It works in your folders.** It reads and edits files, runs commands,
  searches the web, keeps a plan, and hands independent work to background
  subagents — when one reports, or a background command exits, the chat picks
  the work up again on its own. `/goal` holds it to a goal until that is met;
  `/worktree` starts a task in a git worktree of its own. The Files panel
  shows the folder beside the chat, and the files each message changed.
- **Many projects at once.** Chats are grouped by workspace. Each has its own
  folder, model and permission mode — on this machine, an SSH host, or in a
  container.
- **You stay in control.** Permission modes range from read-only to full
  access. By default, irreversible commands ask first and say why; dangerous
  ones are refused in every mode. A file the assistant edits keeps what it
  held before each message: the Files panel shows that version, compares it
  with the file now, and restores it in one click, undoably — or ask the
  assistant to put it back.
- **A complete chat.** Streaming, branching, steering a run while it works
  (or cutting its current step to read the steer now), attachments, scheduled runs, long-term memory you can edit, and a
  search that finds a chat by what was said in it and opens it at that
  message. A run keeps
  going when you close the tab; Stop ends a running command at once.
- **Extensions (beta).** Settings → Extensions installs one from a GitHub
  repository, a PyPI name or a local path, or one of the official ones it
  lists. An extension can add pages, give
  the assistant tools, connect a chat app, or make model calls of its own on
  the configured model. It runs as lovia itself, so
  install only ones you trust.

It keeps everything in `~/.lovia` — those earlier versions of files too —
never in your repository; the Agent's scratch files go in the system's temp
directory. On `127.0.0.1` no
credentials are needed; binding any other address requires a token.

**→ [Web UI guide](https://cymoo.github.io/lovia/web-ui/)**

## The base for your own harness

`lovia web` is assembled from public pieces. Pick the depth you need:

| You want | Use | What you keep |
| --- | --- | --- |
| The same assistant, plus your tools | `default_app(customize=...)` | All of `lovia web`: Settings, memory, workspaces, schedules |
| Your own agent in a branded, extended chat page | `create_app(agent, ui=ChatUI(...))` | The chat page: streaming, approvals, history, files |
| Your own agent, its models picked in the page | `create_app(agent, settings_dir=...)` | The chat page, plus Settings → Models and the model chip |
| Your own front end | `create_app(agent, ui=False)` | The JSON + SSE API behind the page (`/api/docs`) |

**The same assistant, plus your tools.** `default_app()` builds exactly what
`lovia web` serves, and `customize` hands you each agent it builds:

```python
from lovia import tool
from lovia.web import default_app, serve


@tool
def order_status(order_id: str) -> str:
    """Look up an order."""
    return "shipped"


serve(default_app(customize=lambda agent: agent.clone(tools=[*agent.tools, order_status])))
```

**Your agent, your page.** `create_app(agent)` serves the agent you built,
exactly as you built it. It returns a FastAPI app, so your own routes sit
beside it:

```python
from lovia.web import ChatUI, create_app, serve

app = create_app(
    agent,
    title="Acme",
    auth=my_auth,          # any FastAPI dependency
    run_deps=my_run_deps,  # who is asking, and what the page picked -> ctx.deps
    ui=ChatUI(assets="ui", styles=["theme.css"], logo="logo.svg", scripts=["acme.js"]),
)
serve(app)
```

`lovia web init myapp` starts such a project: an `app.py` serving an agent
with one tool, a `test_app.py` that runs offline, and the `ui/` directory.

- **Tool results that draw UI.** A tool returns `ui_result(kind, props)`.
  Tables, ECharts charts and sandboxed HTML pages are built in.
- **A scriptable page.** Through `window.lovia`, your scripts add renderers,
  tool cards, slash commands, and whole views beside the chat. Template blocks,
  design tokens and `data-i18n` keys change the page's markup, look and wording.
  `lovia web init-ui ui` scaffolds the directory.
- **Worked examples.** Examples `26`–`27` and `31`–`35` cover serving,
  components, branding and extensions.
  [lovia-react](https://github.com/cymoo/lovia-react) extends the bundled chat
  with React views.

**Your own front end.** `create_app(agent, ui=False)` serves only the API —
on its own, or mounted into your own FastAPI app with `app.mount(...)`.

**→ [Web server guide](https://cymoo.github.io/lovia/web-server/)** ·
[Build your own harness](https://cymoo.github.io/lovia/web-tutorial/) ·
[HTTP API](https://cymoo.github.io/lovia/http-api/) ·
[Deployment](https://cymoo.github.io/lovia/deployment/)

## Design principles

- **Concise.** An immutable `Agent`, a stateless `Runner`, `@tool`, and plugins
  as the one extension axis. Every piece fits one screen of mental model.
- **Lightweight.** Three hard dependencies. MCP, the web app and PDF reading
  are extras, imported only when used.
- **Readable.** Model calls, tool execution, retries and persistence run in one
  explicit loop. When something surprises you, there is one chain to follow.
- **Extensible, with restraint.** Extension points are dataclasses, Protocols
  and decorators, never subclassing. What fits in a short recipe on your side
  stays out of the framework.

## Install

lovia needs Python 3.10 or newer.

| Need | Install |
| --- | --- |
| Core library | `pip install lovia` |
| MCP | `pip install "lovia[mcp]"` |
| PDFs in `web_fetch` | `pip install "lovia[pdf]"` |
| Web app (includes MCP and PDF) | `pip install "lovia[web]"` |
| Runnable examples | `pip install "lovia[examples,web]"` |

## Status

lovia is in beta, on its way to 1.0. Until then, breaking changes can ship in
patch releases; pin a version if that matters to you.
[Stability](https://cymoo.github.io/lovia/stability/) lists what 1.0 will
promise to keep.

## License

[MIT](https://github.com/cymoo/lovia/blob/main/LICENSE)
