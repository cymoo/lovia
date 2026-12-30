# lovia

lovia is a lightweight Python agent framework with a built-in local assistant,
`lovia web`. Use the assistant directly or build an application with the same public APIs.

[Use the local assistant](web-ui.md){ .md-button .md-button--primary }
[Write your first agent](quickstart.md){ .md-button }
[Build a web app](web-tutorial.md){ .md-button }

## Work in a project

Run these commands in a project directory you trust. You'll need Python 3.10 or newer.

```bash
pip install "lovia[web]"
lovia web
```

Open [the chat page](http://127.0.0.1:5683) and [add a model](web-settings.md).
Start in read-only mode and ask the assistant to read the project overview.
[Adjust the permissions](web-ui.md) when you want it to edit files or run commands.

![The assistant plots subscription churn and writes a report while the side panel tracks two tasks](../images/web-ui.webp#gh-light-mode-only)
![The assistant plots subscription churn and writes a report while the side panel tracks two tasks](../images/web-ui-dark.webp#gh-dark-mode-only)

*Demo with sample data. Review the chart and report in the chat and follow background tasks on the right.*

- [Inspect files and changes](web-files.md) and learn which versions you can restore.
- [Configure skills, MCP and extensions](web-settings.md) to connect your existing tools.
- [Explore workspaces](workspace.md) and file and command permissions locally, over SSH or in a container.

## Develop an agent in Python

Install the library with `pip install lovia`. The [quickstart](quickstart.md) walks
you through model setup and your first run. Then use [`@tool`](tools.md) to call
your own Python functions. For short recipes, see the [cheatsheet](cheatsheet.md).

| Question | Recommended reading |
| --- | --- |
| How do I connect a model or gateway? | [Model configuration](quickstart.md#2-configure-a-model) · [Providers and models](providers.md) |
| How do I require approval for a tool call? | [Tool approvals](tools.md#tool-approval) · [Built-in tools](built-in-tools.md) |
| How do I save conversations or resume an interrupted run? | [Sessions and checkpoints](sessions-and-checkpoints.md) · [Context management](context.md) |
| How can agents work together? | [Multi-agent](multi-agent.md) · [Plugins](plugins.md) |
| How do I verify results and diagnose problems? | [Offline testing](testing.md) · [Observability](observability.md) |

## Add an agent to your application

Start with the [web app tutorial](web-tutorial.md) or choose a [server entry point](web-server.md#three-ways-in)
based on what you already have.

- **Extend the built-in assistant.** Add tools with `default_app(customize=...)` or [write an extension](web-writing-extensions.md) for new pages, tools or [chat bridges](web-bridges.md).
- **Serve your Python agent.** Get a chat page with `create_app(agent)`, then [customize its appearance](web-customizing.md) or [extend the page](web-extensions.md).
- **Keep your front end.** Serve the [HTTP API](http-api.md) with `create_app(agent, ui=False)` and read the [deployment guide](deployment.md) before going live.

## Further reading

Explore [core concepts](concepts.md) or follow a run through the [architecture overview](../architecture.md).

The examples are ordered by difficulty and run independently:
[all examples](../../examples/README.md), starting with
[`01_hello.py`](../../examples/01_hello.py).

The [benchmark](benchmark.md) compares the `lovia web` assistant with
mini-swe-agent, OpenCode and Pi on 20 terminal tasks.

!!! note "Version"

    This site follows `main` and may be newer than your installed package. Run
    `python -c "import lovia; print(lovia.__version__)"` to check your local version.

中文文档：[docs/zh](../zh/README.md)。
