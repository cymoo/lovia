# lovia

[![PyPI](https://img.shields.io/pypi/v/lovia)](https://pypi.org/project/lovia/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/lovia/)
[![CI](https://github.com/cymoo/lovia/actions/workflows/ci.yml/badge.svg)](https://github.com/cymoo/lovia/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/cymoo/lovia/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-cymoo.github.io%2Flovia-black)](https://cymoo.github.io/lovia/)

**English** | [简体中文](https://github.com/cymoo/lovia/blob/main/README-zh.md)

**lovia is a lightweight, extensible Python agent framework with a built-in local AI assistant.**

Build agents in Python, or run `lovia web` to analyze data, edit files and run
commands in your projects. The assistant is built with lovia’s public APIs.
Use those APIs to add tools, give your agent a chat interface or integrate it
into an existing application.

The core depends only on `httpx`, `pydantic` and `pyyaml`. Connect to hosted
or local models through OpenAI- or Anthropic-compatible APIs.

[Quickstart](https://cymoo.github.io/lovia/quickstart/) ·
[Documentation](https://cymoo.github.io/lovia/) ·
[Cheatsheet](https://cymoo.github.io/lovia/cheatsheet/) ·
[Examples](https://github.com/cymoo/lovia/tree/main/examples)

| Start here | Install (Python 3.10+) | Next step |
| --- | --- | --- |
| [Build a Python agent](#build-your-first-agent) | `pip install lovia` | Give an agent a tool |
| [Use the local AI assistant](#work-in-a-project-with-lovia-web) | `pip install "lovia[web]"` | Run `lovia web` in a project you trust |
| [Build your own agent app](#build-your-own-agent-app) | `pip install "lovia[web]"` | Add a chat UI, extend the assistant or use the HTTP API |

![lovia web charts six months of cancellations, saves report.md and shows two background tasks](https://raw.githubusercontent.com/cymoo/lovia/main/docs/images/web-ui.webp)

*Demo with sample data. The assistant reads a CSV and writes a report while two subagents check refunds and compare signup cohorts.*

## Why lovia?

**A built-in assistant you can extend.** Use the public API to add your own
tools to `lovia web`. If you already have an agent, give
it the same chat interface or serve just the HTTP API for your own front end.

**A Python-first API.** Register typed functions with `@tool` and
validate [structured output](https://cymoo.github.io/lovia/structured-output/) with Pydantic.
Write your application logic in ordinary Python without inheriting from
a base class or defining a workflow up front.

**Long-running tasks.** Delegate work to [background agents](https://cymoo.github.io/lovia/multi-agent/)
and send new instructions while a run is in progress. [Context compaction](https://cymoo.github.io/lovia/context/)
shortens what the model sees while preserving the original transcript.

**Approvals and recovery.** Require [approval](https://cymoo.github.io/lovia/tools/#tool-approval)
before sending an email and set a [budget](https://cymoo.github.io/lovia/budgets/) for the run.
[Sessions](https://cymoo.github.io/lovia/sessions-and-checkpoints/) preserve
conversation history across runs. Persistent checkpoints record progress
within a single run so you can resume it after a restart.
If the email may already have been sent, lovia won’t replay the call on
recovery unless you marked the tool idempotent.

**Models and plugins.** To support another model protocol,
[write a provider](https://cymoo.github.io/lovia/providers/).
Workspaces, memory, skills and MCP use the same [plugin interface](https://cymoo.github.io/lovia/plugins/)
available to your code.

**A transparent runtime.** Follow model calls, tool execution,
retries and persistence through [one loop](https://github.com/cymoo/lovia/blob/main/docs/architecture.md).
Use typed events to track progress, [traces](https://cymoo.github.io/lovia/observability/)
to diagnose failures and scripted model responses to reproduce a run in tests.

## Build your first agent

Install the core library with `pip install lovia`. This example uses the June
figures in the screenshot to answer a question about subscription cancellations.
[View the complete example and setup instructions](https://github.com/cymoo/lovia/blob/main/examples/subscription_analysis/README.md).

This example reads model settings from environment variables. The models you
configure in `lovia web` are separate.
For OpenAI, set your API key and choose a model that supports tool calling.

```bash
export OPENAI_API_KEY="<your-api-key>"
export LOVIA_MODEL="<model-id>"
```

For another OpenAI-compatible service, also set `OPENAI_BASE_URL` to its API
base URL. For Anthropic, use `ANTHROPIC_API_KEY` and
`LOVIA_MODEL="anthropic:<model-id>"` instead.
[Model configuration](https://cymoo.github.io/lovia/quickstart/#2-configure-a-model)

Save this as `churn.py`. To use your own data, replace the dictionary lookup with a database query.

```python
from typing import Literal

from lovia import Agent, model_from_env, tool


@tool
def cancellations(plan: Literal["Basic", "Pro"]) -> int:
    """Return the number of subscribers who canceled this plan in June."""
    return {"Basic": 108, "Pro": 36}[plan]


agent = Agent(
    name="analyst",
    model=model_from_env(required=False),  # Allow importing the tool without a model.
    instructions="Look up both plans before calculating shares. Show your calculation.",
    tools=[cancellations],
)
question = "What share of June cancellations came from Basic?"

if __name__ == "__main__":
    print(agent.run_sync(question).output)
```

Run `python churn.py`. You should see a reply like this.

> Of the 144 subscribers who canceled in June, 108 were on Basic and 36 on Pro.
> Basic accounted for **75%** of cancellations (108 / 144).

lovia’s API is async-first. Use `run_sync()` in a synchronous script. Inside
an async function, [`agent.stream()`](https://github.com/cymoo/lovia/blob/main/examples/subscription_analysis/stream.py)
streams events as the agent works, or you can
[`await agent.run()`](https://github.com/cymoo/lovia/blob/main/examples/subscription_analysis/async_run.py)
for the complete result.

```python
result = await agent.run(question)
print(result.output)
```

## Build your own agent app

Run `pip install "lovia[web]"` and keep the model settings from the Python
example. To give the analyst a chat page, save this as `app.py` next to `churn.py`.

```python
from churn import agent
from lovia.web import serve

serve(agent)
```

Run `python app.py`, open [the chat page](http://127.0.0.1:5683) and ask the
same question about June. By default the app stores chats in `.lovia/analyst.db`
under the current directory.

For a custom title or your own routes, use `create_app` to build a FastAPI
app. Replace `serve(agent)` with the following lines.

```python
from lovia.web import create_app

app = create_app(agent, title="Subscription Analyst")
serve(app)
```

`create_app(agent)` gives your agent a chat page and HTTP API, using the agent’s
own model by default. `default_app()` builds the full `lovia web` assistant
with the model configured in Settings. Use `customize` to add the `cancellations`
tool while keeping the assistant’s workspaces and memory.

| Goal | Entry point |
| --- | --- |
| Run the complete built-in assistant | `serve(default_app())` |
| [Add the lookup tool to the assistant](https://github.com/cymoo/lovia/blob/main/examples/subscription_analysis/assistant.py) | `default_app(customize=...)` |
| Brand your agent’s chat page | `create_app(agent, ui=ChatUI(...))` |
| Choose the model in the browser | `create_app(agent.clone(model=None), settings_dir="settings")` |
| Use your own front end | `create_app(agent, ui=False)` |

For a standalone starter project, run `lovia web init myapp`.

## Work in a project with lovia web

Run `lovia web` in a project you trust, or point it at a folder with
`lovia web ~/code/app`. Open [the chat page](http://127.0.0.1:5683) and add a
model. To use another port, run `lovia web --port 8000`.

Each chat can use its own model, folder and permissions. The assistant reads
project instructions from `AGENTS.md` and loads skills from `.agents/skills`.

- **Files and commands.** Edit files, run commands and inspect changes
  locally, over SSH or in a container.
- **Background tasks.** Tasks keep running on the server when you close
  the tab and report back to the chat when they finish. Schedule recurring work and edit what the
  assistant remembers.
- **MCP and extensions.** Connect existing MCP servers or install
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

## Documentation

| Goal | Guides |
| --- | --- |
| Get started | [Quickstart](https://cymoo.github.io/lovia/quickstart/) · [Cheatsheet](https://cymoo.github.io/lovia/cheatsheet/) · [Examples](https://github.com/cymoo/lovia/tree/main/examples) |
| Use the assistant | [Web UI](https://cymoo.github.io/lovia/web-ui/) · [Files and changes](https://cymoo.github.io/lovia/web-files/) · [Settings and CLI](https://cymoo.github.io/lovia/web-settings/) |
| Build an agent | [Tools](https://cymoo.github.io/lovia/tools/) · [Guardrails](https://cymoo.github.io/lovia/guardrails/) · [Sessions and checkpoints](https://cymoo.github.io/lovia/sessions-and-checkpoints/) · [Memory](https://cymoo.github.io/lovia/memory/) |
| Manage a run | [Subagents](https://cymoo.github.io/lovia/multi-agent/) · [Cancellation and steering](https://cymoo.github.io/lovia/cancellation/) · [Retries and budgets](https://cymoo.github.io/lovia/budgets/) |
| Build your own agent app | [Tutorial](https://cymoo.github.io/lovia/web-tutorial/) · [Web server](https://cymoo.github.io/lovia/web-server/) · [UI customization](https://cymoo.github.io/lovia/web-customizing/) · [HTTP API](https://cymoo.github.io/lovia/http-api/) |
| Test and deploy | [Offline testing](https://cymoo.github.io/lovia/testing/) · [Observability](https://cymoo.github.io/lovia/observability/) · [Deployment](https://cymoo.github.io/lovia/deployment/) |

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

## Stability and compatibility

CI covers Python 3.10 through 3.14. Since 1.0, the
[stability policy](https://cymoo.github.io/lovia/stability/) calls for a compatibility
shim for at least one minor release and 30 days when a covered API is renamed
or removed. The [upgrade guide](https://cymoo.github.io/lovia/upgrading/) lists
breaking changes, exceptions and migration steps.

## Contributing

Read the [architecture overview](https://github.com/cymoo/lovia/blob/main/docs/architecture.md)
and [development guide](https://github.com/cymoo/lovia/blob/main/AGENTS.md).
To run the tests, use `pip install -e ".[dev]"` in a virtual environment
and run `python -m pytest` from the repository root.

## License

[MIT](https://github.com/cymoo/lovia/blob/main/LICENSE)
