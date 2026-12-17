# lovia

**同一个 Agent 循环，三种用法。** lovia 可以作为库导入，可以作为浏览器里开箱即用的助手直接运行，
也可以把这个助手拆开，搭建你自己的产品。每一层都建在下一层之上。核心只依赖 `httpx`、`pydantic`
和 `pyyaml`，其余能力都按需安装。

| 把 lovia 用作… | 你得到什么 | 从这里开始 |
| --- | --- | --- |
| **库** | 普通 Python 里的 Agent 循环：工具、流式输出、Session、审批、上下文管理 | [快速开始](quickstart.md) |
| **开箱即用的助手** | `lovia web`：在你的项目目录里工作的本地助手，带文件、shell、记忆、Skills 和 MCP | [使用 lovia web](web-ui.md) |
| **自定义产品的底座** | 把这个助手当工具箱：加工具、换品牌、加视图，或者只保留 API | [搭建你自己的 harness](web-tutorial.md) |

## 作为库

```bash
pip install lovia
```

先在[快速开始：配置模型](quickstart.md#2-配置模型)中设置端点，再把下面的 `<model>`
换成端点提供的模型名。

```python
from lovia import Agent

agent = Agent(
    name="assistant",
    instructions="用清楚、具体的语言回答。",
    model="<model>",
)

print(agent.run_sync("天空为什么是蓝色的？").output)
```

[完成首次运行 →](quickstart.md){ .md-button .md-button--primary }
[速查表 →](cheatsheet.md){ .md-button }

## 开箱即用的助手

```bash
pip install "lovia[web]"
lovia web
```

打开 `http://127.0.0.1:5683`，添加一个模型，它就在你启动时所在的目录里工作：改文件、跑命令、
搜索网页、记住你说过的事，而且它的修改可以撤销。

![lovia web 界面](https://raw.githubusercontent.com/cymoo/lovia/main/docs/images/web-ui.webp)

[使用 lovia web →](web-ui.md){ .md-button .md-button--primary }
[在它之上构建 →](web-tutorial.md){ .md-button }

## 从你的目标开始

| 我想要… | 先看 | 再深入 |
| --- | --- | --- |
| 跑通第一个 Agent | [快速开始](quickstart.md) | [核心概念](concepts.md) |
| 一页看完所有功能 | [速查表](cheatsheet.md) | 各功能的完整指南 |
| 接入模型或网关 | [配置模型](quickstart.md#2-配置模型) | [Provider 与模型](providers.md) |
| 让模型调用代码 | [工具](tools.md) | [内置工具](built-in-tools.md) |
| 读取文件、执行命令 | [工作区](workspace.md) | [工具审批](tools.md#工具审批) |
| 保存对话或恢复任务 | [Session 与 Checkpoint](sessions-and-checkpoints.md) | [上下文管理](context.md) |
| 组合多个 Agent | [多 Agent](multi-agent.md) | [插件](plugins.md) |
| 使用开箱即用的助手 | [使用 lovia web](web-ui.md) | [文件与改动](web-files.md) · [设置与 CLI](web-settings.md) |
| 用聊天页面提供自己的 Agent | [Web 服务端](web-server.md) | [定制页面](web-customizing.md) · [HTTP API](http-api.md) |
| 在 lovia web 之上做自己的 harness | [搭建你自己的 harness](web-tutorial.md) | [三个入口](web-server.md#三个入口) · [扩展页面](web-extensions.md) |
| 给 lovia web 加页面、工具或聊天应用 | [编写扩展](web-writing-extensions.md) | [扩展页面](web-extensions.md) · [聊天桥](web-bridges.md) |
| 测试 Agent 行为 | [测试](testing.md) | [可观测性](observability.md) |

示例按难度排列，每个文件都可以单独运行：[全部示例](../../examples/README-zh.md)，
从 [`01_hello.py`](../../examples/01_hello.py) 开始。

!!! note "版本说明"

    本站对应 `main` 分支，可能比已安装的版本更新。运行
    `python -c "import lovia; print(lovia.__version__)"` 可以查看本地版本。

English documentation: [docs/en](../en/README.md).
