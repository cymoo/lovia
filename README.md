# lovia

[![PyPI](https://img.shields.io/pypi/v/lovia)](https://pypi.org/project/lovia/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/lovia/)
[![CI](https://github.com/cymoo/lovia/actions/workflows/ci.yml/badge.svg)](https://github.com/cymoo/lovia/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/cymoo/lovia/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-cymoo.github.io%2Flovia-black)](https://cymoo.github.io/lovia/)

**English** | [简体中文](https://github.com/cymoo/lovia/blob/main/README-zh.md)

**lovia is a lightweight Python agent framework with a built-in local AI assistant.**

Use `lovia web` in your browser to analyze data, edit code or run tests in a
project folder. We built the assistant with lovia’s public APIs. Use them to
add tools to the assistant, give your own agent a chat page or serve it over HTTP.

[Quickstart](https://cymoo.github.io/lovia/quickstart/) ·
[Documentation](https://cymoo.github.io/lovia/) ·
[Cheatsheet](https://cymoo.github.io/lovia/cheatsheet/) ·
[Examples](https://github.com/cymoo/lovia/tree/main/examples)

**Try the local assistant** in a project you trust (Python 3.10+).

```bash
pip install "lovia[web]"
lovia web
```

Open [the chat page](http://127.0.0.1:5683) and add a model. Try asking
“Read the README and tell me how to run this project's tests.”

![lovia web charts six months of cancellations, saves report.md and shows two background tasks](https://raw.githubusercontent.com/cymoo/lovia/main/docs/images/web-ui.webp)

*Demo with sample data. The assistant reads a CSV and writes a report while two subagents check refunds and compare signup cohorts.*

## Why lovia?

- **Use your existing Python code.** Decorate a typed function with `@tool`
  so an agent can call it. Define a Pydantic model to validate the answer.
- **Choose your model.** Connect to a hosted or local model through an
  OpenAI- or Anthropic-compatible API, or [implement a provider](https://cymoo.github.io/lovia/providers/).
- **Decide when to intervene.** Require approval before a tool runs, send new
  instructions during a run or cancel it. Configure [checkpoints](https://cymoo.github.io/lovia/sessions-and-checkpoints/)
  to resume interrupted work.

## Work in a project with lovia web

`lovia web` starts in the current directory. Use `lovia web ~/code/app` to
choose another project. Each chat can use its own model, folder and permissions.

- **Files and commands.** Edit files, run commands and inspect changes
  locally, over SSH or in a container.
- **Background tasks.** Tasks keep running on the server when you close
  the tab and report back to the chat when they finish. Schedule recurring work and edit what the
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

### Ask a question

Run this Python snippet in the same environment.

```python
from lovia import Agent, model_from_env

agent = Agent(name="assistant", model=model_from_env())
print(agent.run_sync("What does a 5% monthly churn rate mean?").output)
```

### Let the agent look up an order

Save the following as `support.py`. The function returns sample data.
In your application, it could query an order database.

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

### Stream the reply

Save this as `stream.py` next to `support.py` and run `python stream.py`. The
[streaming example](https://github.com/cymoo/lovia/blob/main/examples/03_streaming.py)
also handles retries and discarded output.

```python
import asyncio

from lovia import events
from support import agent


async def reply(prompt: str) -> None:
    run = agent.stream(prompt)
    async for event in run:
        if isinstance(event, events.TextDelta):
            print(event.delta, end="", flush=True)
    await run.result()


if __name__ == "__main__":
    asyncio.run(reply("Where is my order A-1042?"))
```

### More Python guides

| To explore | Start with |
| --- | --- |
| Validate inputs and outputs | [Tools](https://cymoo.github.io/lovia/tools/) · [Structured output](https://cymoo.github.io/lovia/structured-output/) · [Guardrails](https://cymoo.github.io/lovia/guardrails/) |
| Delegate work and steer a run | [Subagents](https://cymoo.github.io/lovia/multi-agent/) · [Cancellation and steering](https://cymoo.github.io/lovia/cancellation/) |
| Manage long conversations | [Sessions](https://cymoo.github.io/lovia/sessions-and-checkpoints/) · [Context compaction](https://cymoo.github.io/lovia/context/) · [Memory](https://cymoo.github.io/lovia/memory/) |
| Control tool access and costs | [Approvals](https://cymoo.github.io/lovia/tools/#tool-approval) · [Workspaces](https://cymoo.github.io/lovia/workspace/) · [Retries and budgets](https://cymoo.github.io/lovia/budgets/) |
| Extend and test an agent | [Plugins](https://cymoo.github.io/lovia/plugins/) · [Offline testing](https://cymoo.github.io/lovia/testing/) |

## Build your own agent app

Install the web extra with `pip install "lovia[web]"`. Choose one of the
following examples for `app.py` and run `python app.py`. Stop any running
`lovia web` first so port 5683 is free.

**Start the built-in assistant.** The CLI builds its app with `default_app()`.

```python
from lovia.web import default_app, serve

serve(default_app())
```

**Serve your own agent.** Put `app.py` next to `support.py` and keep the
model environment variables from the Python example.

```python
from lovia.web import create_app, serve
from support import agent

serve(create_app(agent))
```

Ask about order A-1042 in the chat page.
`create_app` returns a FastAPI app you can extend with your own routes.

**Extend the built-in assistant.** Import just the order lookup tool from
`support.py`. The assistant uses its own model settings.

```python
from lovia.web import default_app, serve
from support import get_order

serve(default_app(customize=lambda a: a.clone(tools=[*a.tools, get_order])))
```

| Goal | Entry point |
| --- | --- |
| Add tools to the built-in assistant and keep its settings, memory and workspaces | `default_app(customize=...)` |
| Customize the chat page for your agent | `create_app(agent, ui=ChatUI(...))` |
| Let users choose a model in the page | `create_app(agent.clone(model=None), settings_dir="settings")` |
| Serve the JSON and SSE API for your own front end | `create_app(agent, ui=False)` |

For a standalone starter project with an offline test, run `lovia web init myapp`.
Explore [customizing the UI](https://cymoo.github.io/lovia/web-customizing/),
[the web server](https://cymoo.github.io/lovia/web-server/),
[HTTP API](https://cymoo.github.io/lovia/http-api/) and
[deployment](https://cymoo.github.io/lovia/deployment/).

## Design

The core has three direct dependencies, `httpx`, `pydantic` and `pyyaml`.
A stateless `Runner` drives each run through a single loop. Workspaces,
memory and MCP use the same [plugin API](https://cymoo.github.io/lovia/plugins/)
available to your own code. Follow a run in the [architecture overview](https://github.com/cymoo/lovia/blob/main/docs/architecture.md).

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
