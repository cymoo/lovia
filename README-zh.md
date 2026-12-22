# lovia

[![PyPI](https://img.shields.io/pypi/v/lovia)](https://pypi.org/project/lovia/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/lovia/)
[![CI](https://github.com/cymoo/lovia/actions/workflows/ci.yml/badge.svg)](https://github.com/cymoo/lovia/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/cymoo/lovia/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-cymoo.github.io%2Flovia-black)](https://cymoo.github.io/lovia/zh/)

[English](https://github.com/cymoo/lovia/blob/main/README.md) | **简体中文**

**从一个 Python 函数，到一个完整的 AI 助手。** lovia 是一个轻量的 Python Agent 框架，
支持多种模型服务。你可以把函数变成工具，在项目目录里运行本地助手，或围绕自己的 Agent
构建产品。三种用法共用同一个 Agent 循环。

[快速开始](https://cymoo.github.io/lovia/zh/quickstart/) ·
[完整文档](https://cymoo.github.io/lovia/zh/) ·
[速查表](https://cymoo.github.io/lovia/zh/cheatsheet/) ·
[示例](https://github.com/cymoo/lovia/blob/main/examples/README-zh.md)

**试用本地助手**（需要 Python 3.10+）。在你信任的项目目录里运行以下命令。

```bash
pip install "lovia[web]"
lovia web
```

打开[聊天页面](http://127.0.0.1:5683)，添加一个模型，试着问一句「这个项目的入口在哪里？怎么运行测试？」

![lovia web 在对话中展示性能分析图和代码修复，右侧列出后台任务和命令](https://raw.githubusercontent.com/cymoo/lovia/main/docs/images/web-ui.webp)

## 为什么选择 lovia？

- **轻量起步。** 核心只依赖 `httpx`、`pydantic` 和 `pyyaml`。可以切换兼容 OpenAI 或 Anthropic
  的端点，也可以[接入自己的模型服务](https://cymoo.github.io/lovia/zh/providers/)。
- **长任务随时能接手。** 工具执行前可以要求审批，运行中可以插话调整方向，
  中断后可以[从检查点恢复](https://cymoo.github.io/lovia/zh/sessions-and-checkpoints/)。
- **写一次，多处用。** 本地助手就用公开 API 搭建。你可以给它添加工具，给自己的 Agent
  配上聊天页面，或用 HTTP API 接入自己的前端。

## 构建你的第一个 Agent

用 Python 写 Agent 只需安装核心库。以 OpenAI 为例，把下面两个占位符换成你的 API 密钥和支持工具调用的模型名。

```bash
pip install lovia
export OPENAI_API_KEY="<your-api-key>"
export LOVIA_MODEL="<model-id>"
```

使用其他兼容 OpenAI 的服务时，还要把 `OPENAI_BASE_URL` 设为服务的 API 根地址。
使用 Anthropic 时，改用 `ANTHROPIC_API_KEY` 和 `LOVIA_MODEL="anthropic:<model-id>"`。
[查看模型配置](https://cymoo.github.io/lovia/zh/quickstart/#2-配置模型)

把以下代码保存为 `support.py`。查询工具返回示例数据，无需连接订单数据库。

```python
from lovia import Agent, model_from_env, tool


@tool
def get_order(order_id: str) -> str:
    """根据订单号查询订单状态。"""
    return f"订单 {order_id} 已发货，预计周四送达。"


agent = Agent(
    name="support",
    model=model_from_env(required=False),
    instructions="先查询订单，再简洁地回答用户。",
    tools=[get_order],
)

if __name__ == "__main__":
    print(agent.run_sync("我的订单 A-1042 到哪了？").output)
```

运行 `python support.py`，你会看到类似的回答：「你的订单 A-1042 已发货，预计周四送达。」

在异步代码里，从 `lovia` 导入 `Runner`，用 `await Runner.run(agent, prompt)` 获取结果，
或用 `async for` 遍历 `Runner.stream(agent, prompt)` 返回的事件流。

| 想做什么 | 从这里开始 |
| --- | --- |
| 校验输入和输出 | [工具](https://cymoo.github.io/lovia/zh/tools/) · [结构化输出](https://cymoo.github.io/lovia/zh/structured-output/) · [护栏](https://cymoo.github.io/lovia/zh/guardrails/) |
| 分派任务、调整运行方向 | [子 Agent](https://cymoo.github.io/lovia/zh/multi-agent/) · [取消与引导](https://cymoo.github.io/lovia/zh/cancellation/) |
| 管理长对话 | [会话](https://cymoo.github.io/lovia/zh/sessions-and-checkpoints/) · [上下文压缩](https://cymoo.github.io/lovia/zh/context/) · [记忆](https://cymoo.github.io/lovia/zh/memory/) |
| 控制工具权限和成本 | [审批](https://cymoo.github.io/lovia/zh/tools/#工具审批) · [工作区](https://cymoo.github.io/lovia/zh/workspace/) · [重试与预算](https://cymoo.github.io/lovia/zh/budgets/) |
| 扩展和测试 Agent | [插件](https://cymoo.github.io/lovia/zh/plugins/) · [离线测试](https://cymoo.github.io/lovia/zh/testing/) |

## 用 lovia web 处理项目任务

`lovia web` 默认在当前目录工作，也可以用 `lovia web ~/code/app` 指定项目。
每个对话都可以单独选择模型、目录和权限。

- **跨机器工作。** 在本机、SSH 主机或容器里编辑文件、运行命令、查看改动。
- **让任务在后台继续。** 只要服务还在运行，关掉标签页也能继续工作。后台任务完成后会在对话里汇报。
  你还可以安排定时任务、编辑助手的长期记忆。
- **连接其他工具。** 加载项目技能和 MCP 服务器，或通过[扩展](https://cymoo.github.io/lovia/zh/web-settings/#扩展)
  接入微信、Telegram 和消息通知。扩展以你的账户权限运行，请只安装信任的扩展。

**改动与权限。** 可以查看差异、恢复[已保存的文件版本](https://cymoo.github.io/lovia/zh/web-files/)。
Shell 命令造成的部分改动无法恢复。默认模式下，执行 `git push` 等命令前需要审批。
[命令规则](https://cymoo.github.io/lovia/zh/workspace/)不提供操作系统级的沙箱隔离。

**存储与访问。** `lovia web` 默认把设置和聊天记录保存在 `~/.lovia`，模型请求发往配置的服务。
监听本机回环地址时默认无需 token。监听其他地址时，如果没有提供 token，CLI 会自动生成一个。
[查看设置与 CLI](https://cymoo.github.io/lovia/zh/web-settings/)

## 构建你自己的 Agent 应用

运行 `pip install "lovia[web]"`，保留上面 Python 示例的模型配置。
在 `support.py` 旁边新建 `app.py`，写入以下代码。

```python
from lovia.web import create_app, serve
from support import agent

serve(create_app(agent))
```

运行 `python app.py`，就能在聊天页面里查询订单 A-1042。
`create_app` 返回一个 FastAPI 应用，可以直接添加自己的路由。

| 想做什么 | 入口 |
| --- | --- |
| 给内置助手加工具，保留设置、记忆和工作区 | `default_app(customize=...)` |
| 为自己的 Agent 定制聊天页面 | `create_app(agent, ui=ChatUI(...))` |
| 让用户在页面里选择模型 | `create_app(agent.clone(model=None), settings_dir="settings")` |
| 只为自己的前端提供 JSON 和 SSE API | `create_app(agent, ui=False)` |

如果想让内置助手也能查询订单，可以把 `app.py` 换成下面的写法。内置助手使用自己的模型设置。

```python
from lovia.web import default_app, serve
from support import get_order

serve(default_app(customize=lambda a: a.clone(tools=[*a.tools, get_order])))
```

想从独立项目开始，可以运行 `lovia web init myapp` 生成带离线测试的起步项目。
进一步了解[界面定制](https://cymoo.github.io/lovia/zh/web-customizing/)、
[Web 服务端](https://cymoo.github.io/lovia/zh/web-server/)、
[HTTP API](https://cymoo.github.io/lovia/zh/http-api/) 和
[生产部署](https://cymoo.github.io/lovia/zh/deployment/)。

## 安装

需要 Python 3.10 或更新版本。按需选择安装项。

| 需求 | 命令 |
| --- | --- |
| 核心库 | `pip install lovia` |
| MCP | `pip install "lovia[mcp]"` |
| 用 `web_fetch` 读取 PDF | `pip install "lovia[pdf]"` |
| Web 应用（含 MCP 和 PDF） | `pip install "lovia[web]"` |

要运行[示例脚本](https://github.com/cymoo/lovia/blob/main/examples/README-zh.md)，
请克隆仓库，在仓库根目录运行 `pip install -e ".[examples,web]"`。

## 稳定性与兼容性

lovia 从 1.0 起进入稳定版。[稳定性承诺](https://cymoo.github.io/lovia/zh/stability/)说明了公开 API 的范围和弃用期限。
破坏性改动请查阅[升级指南](https://cymoo.github.io/lovia/zh/upgrading/)。

## 参与贡献

先读[架构概览](https://github.com/cymoo/lovia/blob/main/docs/architecture.md)和
[开发指南](https://github.com/cymoo/lovia/blob/main/AGENTS.md)。
在虚拟环境中进入仓库根目录，运行 `pip install -e ".[dev]"` 安装开发依赖，再运行 `python -m pytest`。

## 许可证

[MIT](https://github.com/cymoo/lovia/blob/main/LICENSE)
