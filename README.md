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

- **Extend the built-in assistant.** Use the public API to add your own
  tools to `lovia web`. If you already have an agent, give
  it the same chat interface or serve just the HTTP API for your own front end.
- **A small Python core.** The core depends on `httpx`, `pydantic` and `pyyaml`.
  Expose a typed function with `@tool` and use a Pydantic model to validate
  [structured output](https://cymoo.github.io/lovia/structured-output/). Web, MCP and PDF support are optional.
- **Long-running tasks.** Delegate work to [background agents](https://cymoo.github.io/lovia/multi-agent/)
  and send new instructions while a run is in progress. [Context compaction](https://cymoo.github.io/lovia/context/)
  shortens what the model sees while preserving the original transcript.
- **Control over execution.** Require [approval](https://cymoo.github.io/lovia/tools/#tool-approval)
  before sending an email and set a [budget](https://cymoo.github.io/lovia/budgets/) for the run.
  With [checkpoints](https://cymoo.github.io/lovia/sessions-and-checkpoints/) enabled, a run can resume
  after a crash. If a tool may already have run, lovia only replays that call
  if the tool is marked idempotent.
- **Choice of models and tools.** Connect a hosted model, local server or
  gateway through an OpenAI- or Anthropic-compatible API, or [write a provider](https://cymoo.github.io/lovia/providers/).
  Workspaces, memory and MCP use the same [plugin interface](https://cymoo.github.io/lovia/plugins/)
  available to your code.
- **An execution loop you can inspect and test.** A stateless `Runner` drives
  model calls, tools and retries through [one loop](https://github.com/cymoo/lovia/blob/main/docs/architecture.md).
  Follow a run through typed events or use `ScriptedProvider` to test it
  offline with your real tools.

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

Install the core library with `pip install lovia`. To try it without an API key,
save `churn.py` below and go straight to the [offline test](#test-the-tool-offline).

For OpenAI, set your API key and choose a model that supports tool calling.

```bash
export OPENAI_API_KEY="<your-api-key>"
export LOVIA_MODEL="<model-id>"
```

For another OpenAI-compatible service, also set `OPENAI_BASE_URL` to its API
base URL. For Anthropic, use `ANTHROPIC_API_KEY` and
`LOVIA_MODEL="anthropic:<model-id>"` instead.
[Model configuration](https://cymoo.github.io/lovia/quickstart/#2-configure-a-model)

### Give the agent access to subscription data

Save this as `churn.py`. The tool uses the June counts from the screenshot.
In your application, replace the lookup with a database query.

```python
from typing import Literal

from lovia import Agent, model_from_env, tool


@tool
def cancellations(plan: Literal["Basic", "Pro"]) -> int:
    """Return the number of subscribers who canceled this plan in June."""
    return {"Basic": 108, "Pro": 36}[plan]


agent = Agent(
    name="analyst",
    model=model_from_env(required=False),
    instructions="Look up both plans before calculating shares. Show your calculation.",
    tools=[cancellations],
)

if __name__ == "__main__":
    print(agent.run_sync("What share of June cancellations came from Basic?").output)
```

Run `python churn.py`. A typical reply is “Basic accounted for **75%** of
June cancellations (108 out of 144).”

### Stream the reply

Save this as `stream.py` next to `churn.py` and run `python stream.py`. The
[streaming example](https://github.com/cymoo/lovia/blob/main/examples/03_streaming.py)
also handles retries and discarded output.

```python
import asyncio

from lovia import events
from churn import agent


async def reply(prompt: str) -> None:
    run = agent.stream(prompt)
    async for event in run:
        if isinstance(event, events.TextDelta):
            print(event.delta, end="", flush=True)
    await run.result()


if __name__ == "__main__":
    asyncio.run(reply("What share of June cancellations came from Basic?"))
```

### Test the tool offline

After `pip install lovia`, you can skip model setup and run this as
`check_churn.py` next to `churn.py`. `ScriptedProvider` supplies the model's
two turns. The test checks the actual tool result sent back to the model.

```python
from lovia.testing import ScriptedProvider, call, text
from churn import agent

provider = ScriptedProvider([
    call("cancellations", {"plan": "Basic"}),
    text("Basic lost 108 subscribers in June."),
])
test_agent = agent.clone(model=provider)
test_agent.run_sync("How many Basic subscribers canceled in June?")

tool_result = provider.calls[1][-1]
assert tool_result.role == "tool"
assert tool_result.content == "108"
```

Run `python check_churn.py`. If both assertions pass, the script exits silently.

## Build your own agent app

Install the web extra with `pip install "lovia[web]"`. Choose one of the
following examples for `app.py` and run `python app.py`. Stop any running
`lovia web` first so port 5683 is free.

**Start the built-in assistant.** The CLI builds its app with `default_app()`.

```python
from lovia.web import default_app, serve

serve(default_app())
```

**Serve your own agent.** Put `app.py` next to `churn.py` and keep the
model environment variables from the Python example.

```python
from lovia.web import create_app, serve
from churn import agent

serve(create_app(agent))
```

Ask the same question about June cancellations in the chat page.
`create_app` returns a FastAPI app you can extend with your own routes.

**Extend the built-in assistant.** Import just the subscription lookup tool from
`churn.py`. The assistant uses its own model settings.

```python
from lovia.web import default_app, serve
from churn import cancellations

serve(default_app(customize=lambda a: a.clone(tools=[*a.tools, cancellations])))
```

| Goal | Entry point |
| --- | --- |
| Add tools to the built-in assistant and keep its settings, memory and workspaces | `default_app(customize=...)` |
| Customize the chat page for your agent | `create_app(agent, ui=ChatUI(...))` |
| Let users choose a model in the page | `create_app(agent.clone(model=None), settings_dir="settings")` |
| Serve the JSON and SSE API for your own front end | `create_app(agent, ui=False)` |

For a standalone starter project with an offline test, run `lovia web init myapp`.

## Documentation

| Goal | Guides |
| --- | --- |
| Get started | [Quickstart](https://cymoo.github.io/lovia/quickstart/) · [Cheatsheet](https://cymoo.github.io/lovia/cheatsheet/) · [Examples](https://github.com/cymoo/lovia/tree/main/examples) |
| Use the assistant | [Web UI](https://cymoo.github.io/lovia/web-ui/) · [Files and changes](https://cymoo.github.io/lovia/web-files/) · [Settings and CLI](https://cymoo.github.io/lovia/web-settings/) |
| Build an agent | [Tools](https://cymoo.github.io/lovia/tools/) · [Guardrails](https://cymoo.github.io/lovia/guardrails/) · [Sessions and checkpoints](https://cymoo.github.io/lovia/sessions-and-checkpoints/) · [Memory](https://cymoo.github.io/lovia/memory/) |
| Manage a run | [Subagents](https://cymoo.github.io/lovia/multi-agent/) · [Cancellation and steering](https://cymoo.github.io/lovia/cancellation/) · [Retries and budgets](https://cymoo.github.io/lovia/budgets/) |
| Build a web app | [Tutorial](https://cymoo.github.io/lovia/web-tutorial/) · [Web server](https://cymoo.github.io/lovia/web-server/) · [UI customization](https://cymoo.github.io/lovia/web-customizing/) · [HTTP API](https://cymoo.github.io/lovia/http-api/) |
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

CI runs the test suite on Python 3.10 through 3.14. Since 1.0, the
[stability policy](https://cymoo.github.io/lovia/stability/) calls for a compatibility shim for at least
one minor release and 30 days when a covered API is renamed or removed.
Check the [upgrade guide](https://cymoo.github.io/lovia/upgrading/) for migrations and exceptions,
including the [event renames in 1.3.0](https://cymoo.github.io/lovia/upgrading/#v130).

## Contributing

Read the [architecture overview](https://github.com/cymoo/lovia/blob/main/docs/architecture.md)
and [development guide](https://github.com/cymoo/lovia/blob/main/AGENTS.md).
To run the tests, use `pip install -e ".[dev]"` in a virtual environment
and run `python -m pytest` from the repository root.

## License

[MIT](https://github.com/cymoo/lovia/blob/main/LICENSE)
