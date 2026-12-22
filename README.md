# lovia

[![PyPI](https://img.shields.io/pypi/v/lovia)](https://pypi.org/project/lovia/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/lovia/)
[![CI](https://github.com/cymoo/lovia/actions/workflows/ci.yml/badge.svg)](https://github.com/cymoo/lovia/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/cymoo/lovia/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-cymoo.github.io%2Flovia-black)](https://cymoo.github.io/lovia/)

**English** | [简体中文](https://github.com/cymoo/lovia/blob/main/README-zh.md)

**From a Python function to a full AI assistant.** lovia is a lightweight,
provider-neutral Python agent framework. Turn a function into a tool, run an
assistant in your project folder, or build a product around your own agent.
All three use the same agent loop.

[Quickstart](https://cymoo.github.io/lovia/quickstart/) ·
[Documentation](https://cymoo.github.io/lovia/) ·
[Cheatsheet](https://cymoo.github.io/lovia/cheatsheet/) ·
[Examples](https://github.com/cymoo/lovia/tree/main/examples)

**Try the local assistant** in a project you trust (Python 3.10+).

```bash
pip install "lovia[web]"
lovia web
```

Open [the chat page](http://127.0.0.1:5683), add a model, and ask
“Where does this project start, and how do I run its tests?”

![lovia web showing a performance chart and a code fix alongside background tasks and commands](https://raw.githubusercontent.com/cymoo/lovia/main/docs/images/web-ui.webp)

## Why lovia?

- **Start small.** The core depends only on `httpx`, `pydantic` and `pyyaml`.
  Switch between OpenAI-compatible and Anthropic-compatible endpoints or
  [bring your own provider](https://cymoo.github.io/lovia/providers/).
- **Keep control of long runs.** Ask for approval before a tool runs, steer
  work in progress, or [resume from a checkpoint](https://cymoo.github.io/lovia/sessions-and-checkpoints/)
  after an interruption.
- **Reuse the same code.** The local assistant is built with the public API.
  Add your tools to it, give your agent a chat page, or use the HTTP API
  with your own front end.

## Build your first agent

Install the core library. For OpenAI, replace
both placeholders with your key and a model that supports tool calling.

```bash
pip install lovia
export OPENAI_API_KEY="<your-api-key>"
export LOVIA_MODEL="<model-id>"
```

For another OpenAI-compatible service, also set `OPENAI_BASE_URL` to its API
base URL. For Anthropic, use `ANTHROPIC_API_KEY` and
`LOVIA_MODEL="anthropic:<model-id>"` instead.
[Model configuration](https://cymoo.github.io/lovia/quickstart/#2-configure-a-model)

Save this as `support.py`. The tool returns sample data so you can try it
without an order database.

```python
from lovia import Agent, model_from_env, tool


@tool
def get_order(order_id: str) -> str:
    """Look up an order's status by ID."""
    return f"Order {order_id} has shipped and will arrive Thursday."


agent = Agent(
    name="support",
    model=model_from_env(required=False),
    instructions="Look up the order before answering. Keep the reply brief.",
    tools=[get_order],
)

if __name__ == "__main__":
    print(agent.run_sync("Where is my order A-1042?").output)
```

Run `python support.py`. A typical reply is “Your order A-1042 has shipped
and should arrive on Thursday.”

For async code, import `Runner` from `lovia` and use `await Runner.run(agent, prompt)`
or iterate over `Runner.stream(agent, prompt)` with `async for`.

| To explore | Start with |
| --- | --- |
| Validate inputs and outputs | [Tools](https://cymoo.github.io/lovia/tools/) · [Structured output](https://cymoo.github.io/lovia/structured-output/) · [Guardrails](https://cymoo.github.io/lovia/guardrails/) |
| Delegate work and steer a run | [Subagents](https://cymoo.github.io/lovia/multi-agent/) · [Cancellation and steering](https://cymoo.github.io/lovia/cancellation/) |
| Manage long conversations | [Sessions](https://cymoo.github.io/lovia/sessions-and-checkpoints/) · [Context compaction](https://cymoo.github.io/lovia/context/) · [Memory](https://cymoo.github.io/lovia/memory/) |
| Control tool access and costs | [Approvals](https://cymoo.github.io/lovia/tools/#tool-approval) · [Workspaces](https://cymoo.github.io/lovia/workspace/) · [Retries and budgets](https://cymoo.github.io/lovia/budgets/) |
| Extend and test an agent | [Plugins](https://cymoo.github.io/lovia/plugins/) · [Offline testing](https://cymoo.github.io/lovia/testing/) |

## Work in a project with lovia web

`lovia web` starts in the current directory. Use `lovia web ~/code/app` to
choose another project. Each chat can use its own model, folder and permissions.

- **Work across machines.** Edit files, run commands and inspect changes
  locally, over SSH or in a container.
- **Keep work going.** Close the tab while the server runs. Background
  tasks report back to the chat. Schedule recurring work and edit what the
  assistant remembers.
- **Connect other tools.** Load project skills and MCP servers or install
  [extensions](https://cymoo.github.io/lovia/web-settings/#extensions)
  for WeChat, Telegram and notifications. Extensions run with your account's
  permissions. Install only those you trust.

**Changes and permissions.** Review diffs and restore [saved file versions](https://cymoo.github.io/lovia/web-files/).
Shell commands can change files that lovia cannot restore. In the default mode,
commands such as `git push` require approval. [Command rules](https://cymoo.github.io/lovia/workspace/)
do not sandbox the programs you run.

**Storage and access.** By default, `lovia web` keeps settings and chat history
in `~/.lovia`. Model requests go to the configured provider. Loopback addresses
need no token by default. On other addresses the CLI generates a token if you
haven't supplied one. [Settings and CLI](https://cymoo.github.io/lovia/web-settings/)

## Build your own agent app

Run `pip install "lovia[web]"` and keep the model settings from the
Python example. Save this as `app.py` next to `support.py`.

```python
from lovia.web import create_app, serve
from support import agent

serve(create_app(agent))
```

Run `python app.py` and ask about order A-1042 in the chat page.
`create_app` returns a FastAPI app you can extend with your own routes.

| Goal | Entry point |
| --- | --- |
| Add tools to the built-in assistant and keep its settings, memory and workspaces | `default_app(customize=...)` |
| Customize the chat page for your agent | `create_app(agent, ui=ChatUI(...))` |
| Let users choose a model in the page | `create_app(agent.clone(model=None), settings_dir="settings")` |
| Serve the JSON and SSE API for your own front end | `create_app(agent, ui=False)` |

To give the built-in assistant the same order lookup tool, use this
alternative `app.py`. The assistant uses its own model settings.

```python
from lovia.web import default_app, serve
from support import get_order

serve(default_app(customize=lambda a: a.clone(tools=[*a.tools, get_order])))
```

For a standalone starter project with an offline test, run `lovia web init myapp`.
Explore [customizing the UI](https://cymoo.github.io/lovia/web-customizing/),
[the web server](https://cymoo.github.io/lovia/web-server/),
[HTTP API](https://cymoo.github.io/lovia/http-api/) and
[deployment](https://cymoo.github.io/lovia/deployment/).

## Installation

Python 3.10 or newer is required. Install only the extras you need.

| Package | Command |
| --- | --- |
| Core | `pip install lovia` |
| MCP | `pip install "lovia[mcp]"` |
| PDF support for `web_fetch` | `pip install "lovia[pdf]"` |
| Web app including MCP and PDF | `pip install "lovia[web]"` |

For the [example scripts](https://github.com/cymoo/lovia/tree/main/examples),
clone the repository and run `pip install -e ".[examples,web]"` from its root.

## Stability

lovia has been stable since 1.0. The [stability policy](https://cymoo.github.io/lovia/stability/)
covers public APIs and deprecation timelines. Check the
[upgrade guide](https://cymoo.github.io/lovia/upgrading/) for breaking changes.

## Contributing

Read the [architecture overview](https://github.com/cymoo/lovia/blob/main/docs/architecture.md)
and [development guide](https://github.com/cymoo/lovia/blob/main/AGENTS.md).
To run the tests, use `pip install -e ".[dev]"` in a virtual environment
and run `python -m pytest` from the repository root.

## License

[MIT](https://github.com/cymoo/lovia/blob/main/LICENSE)
