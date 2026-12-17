# lovia

**One agent loop, three ways to use it.** Import lovia as a library, run it as
a ready-made assistant in your browser, or take that assistant apart to build
your own. Each layer is built on the one below. The core depends only on
`httpx`, `pydantic` and `pyyaml`; everything else is opt-in.

| Use lovia as… | What you get | Start with |
| --- | --- | --- |
| **A library** | An agent loop in ordinary Python: tools, streaming, sessions, approvals, context management | [Quickstart](quickstart.md) |
| **A ready-made assistant** | `lovia web`: a local assistant that works in your project folders, with files, shell, memory, skills and MCP | [Using lovia web](web-ui.md) |
| **The base for your own** | That assistant as a toolkit: add tools, brand the page, add views, or keep only the API | [Build your own harness](web-tutorial.md) |

## A library

```bash
pip install lovia
```

Configure an endpoint in [Quickstart: configure a model](quickstart.md#2-configure-a-model),
then replace `<model>` below with a model name exposed by that endpoint.

```python
from lovia import Agent

agent = Agent(
    name="assistant",
    instructions="Answer clearly and concretely.",
    model="<model>",
)

print(agent.run_sync("Why is the sky blue?").output)
```

[Complete your first run →](quickstart.md){ .md-button .md-button--primary }
[Cheatsheet →](cheatsheet.md){ .md-button }

## A ready-made assistant

```bash
pip install "lovia[web]"
lovia web
```

Open `http://127.0.0.1:5683`, add a model, and it works in the folder you
started from: it edits files, runs commands, searches the web and keeps a
memory, and its edits can be undone.

![The lovia web UI](https://raw.githubusercontent.com/cymoo/lovia/main/docs/images/web-ui.webp)

[Using lovia web →](web-ui.md){ .md-button .md-button--primary }
[Build on it →](web-tutorial.md){ .md-button }

## Start from your goal

| I want to… | Start with | Then explore |
| --- | --- | --- |
| Run my first agent | [Quickstart](quickstart.md) | [Core concepts](concepts.md) |
| See every feature on one page | [Cheatsheet](cheatsheet.md) | Each feature's full guide |
| Connect a model or gateway | [Configure a model](quickstart.md#2-configure-a-model) | [Providers & models](providers.md) |
| Let the model call code | [Tools](tools.md) | [Built-in tools](built-in-tools.md) |
| Read files or run commands | [Workspace](workspace.md) | [Tool approvals](tools.md#tool-approval) |
| Preserve conversations or resume work | [Sessions & checkpoints](sessions-and-checkpoints.md) | [Context management](context.md) |
| Compose multiple agents | [Multi-agent](multi-agent.md) | [Plugins](plugins.md) |
| Use the ready-made assistant | [Using lovia web](web-ui.md) | [Files and changes](web-files.md) · [Settings and CLI](web-settings.md) |
| Serve my own agent in a chat page | [Web server](web-server.md) | [Customizing the page](web-customizing.md) · [HTTP API](http-api.md) |
| Build my own harness on lovia web | [Build your own harness](web-tutorial.md) | [Three ways in](web-server.md#three-ways-in) · [Extending the page](web-extensions.md) |
| Add a page, tools or a chat app to lovia web | [Writing an extension](web-writing-extensions.md) | [Extending the page](web-extensions.md) · [Chat bridges](web-bridges.md) |
| Test agent behavior | [Testing](testing.md) | [Observability](observability.md) |

The examples are ordered by difficulty and run independently:
[all examples](../../examples/README.md), starting with
[`01_hello.py`](../../examples/01_hello.py).

!!! note "Version"

    This site follows `main` and may be newer than your installed package. Run
    `python -c "import lovia; print(lovia.__version__)"` to check your local version.

中文文档：[docs/zh](../zh/README.md)。
