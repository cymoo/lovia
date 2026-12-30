# lovia

lovia 是一个轻量、可扩展的 Python Agent 框架，内置本地 AI 助手 `lovia web`。
你可以直接使用助手，也可以用构建它的公开 API 开发自己的应用。

[使用本地助手](web-ui.md){ .md-button .md-button--primary }
[编写第一个 Agent](quickstart.md){ .md-button }
[搭建 Web 应用](web-tutorial.md){ .md-button }

## 在项目里使用助手

在信任的项目目录里运行以下命令（需要 Python 3.10 或更新版本）。

```bash
pip install "lovia[web]"
lovia web
```

打开 [聊天页面](http://127.0.0.1:5683)，[添加模型](web-settings.md)。第一次使用时可以先选「仅可查看」，
让助手读一下项目说明。需要它编辑文件或运行命令时，再根据任务[调整权限](web-ui.md#每个对话的权限模式)。

![助手绘制用户流失趋势、生成报告，右侧显示两项后台任务](../images/web-ui-zh.webp#gh-light-mode-only)
![助手绘制用户流失趋势、生成报告，右侧显示两项后台任务](../images/web-ui-zh-dark.webp#gh-dark-mode-only)

*示例使用模拟数据。对话中可以查看图表和报告，右侧可以跟踪后台任务。*

- [查看文件与改动](web-files.md)，了解哪些文件可以恢复到之前的版本。
- [配置技能、MCP 和扩展](web-settings.md)，让助手使用项目已有的工具。
- [管理工作区](workspace.md)，了解本地、SSH 和容器环境中的文件与命令权限。

## 用 Python 开发 Agent

运行 `pip install lovia` 安装核心库。跟着[快速开始](quickstart.md)配置模型、运行第一个 Agent，
再用 [`@tool`](tools.md) 接入自己的 Python 函数。已有使用经验可以直接查[速查表](cheatsheet.md)。

| 要解决的问题 | 推荐阅读 |
| --- | --- |
| 如何选择模型，接入本地服务或网关？ | [配置模型](quickstart.md#2-配置模型) · [Provider 与模型](providers.md) |
| 如何让工具调用先经过审批？ | [工具审批](tools.md#工具审批) · [内置工具](built-in-tools.md) |
| 如何保存对话、恢复中断的运行？ | [Session 与 Checkpoint](sessions-and-checkpoints.md) · [上下文管理](context.md) |
| 如何让多个 Agent 协作？ | [多 Agent](multi-agent.md) · [插件](plugins.md) |
| 如何验证运行结果、排查问题？ | [离线测试](testing.md) · [可观测性](observability.md) |

## 将 Agent 接入应用

从[搭建 Web 应用](web-tutorial.md)开始，或按你已有的代码选择[服务端入口](web-server.md#三个入口)。

- **保留内置助手。** 用 `default_app(customize=...)` 添加工具，或[编写扩展](web-writing-extensions.md)来增加页面、工具或[聊天渠道](web-bridges.md)。
- **已有 Python Agent。** 用 `create_app(agent)` 提供聊天界面，再[定制外观](web-customizing.md)或[扩展页面](web-extensions.md)。
- **已有前端。** 用 `create_app(agent, ui=False)` 提供 [HTTP API](http-api.md)，上线前阅读[部署指南](deployment.md)。

## 深入了解

从[核心概念](concepts.md)了解 Agent 和运行过程，或阅读[架构概览](../architecture.md)跟踪一次模型调用。

示例按难度排列，每个文件都可以单独运行：[全部示例](../../examples/README-zh.md)，
从 [`01_hello.py`](../../examples/01_hello.py) 开始。

[评测](benchmark.md)用 20 道终端任务，对比了 `lovia web` 的助手与 mini-swe-agent、OpenCode 和 Pi。

!!! note "版本说明"

    本站对应 `main` 分支，可能比已安装的版本更新。运行
    `python -c "import lovia; print(lovia.__version__)"` 可以查看本地版本。

English documentation: [docs/en](../en/README.md).
