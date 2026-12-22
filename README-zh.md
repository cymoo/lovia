# lovia

[![PyPI](https://img.shields.io/pypi/v/lovia)](https://pypi.org/project/lovia/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/lovia/)
[![CI](https://github.com/cymoo/lovia/actions/workflows/ci.yml/badge.svg)](https://github.com/cymoo/lovia/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/cymoo/lovia/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-cymoo.github.io%2Flovia-black)](https://cymoo.github.io/lovia/zh/)

[English](https://github.com/cymoo/lovia/blob/main/README.md) | **简体中文**

**lovia 是一个轻量、可扩展的 Python Agent 框架，自带本地 AI 助手。**

在浏览器里打开 `lovia web`，就能让助手分析数据、修改代码、运行测试。
我们用 lovia 的公开 API 构建了这个助手。你可以用同一套 API 给它添加工具，为自己的 Agent
配上聊天界面，或通过 HTTP 提供服务。

[快速开始](https://cymoo.github.io/lovia/zh/quickstart/) ·
[完整文档](https://cymoo.github.io/lovia/zh/) ·
[速查表](https://cymoo.github.io/lovia/zh/cheatsheet/) ·
[示例](https://github.com/cymoo/lovia/blob/main/examples/README-zh.md)

**试用本地助手**（需要 Python 3.10+）。在你信任的项目目录里运行以下命令。

```bash
pip install "lovia[web]"
lovia web
```

打开[聊天页面](http://127.0.0.1:5683)，添加一个模型。可以先问「读一下 README，告诉我怎么运行这个项目的测试。」

![lovia web 展示半年内两个套餐的用户流失趋势、生成的 report.md 和两项后台任务](https://raw.githubusercontent.com/cymoo/lovia/main/docs/images/web-ui-zh.webp)

*演示使用模拟数据。助手读取 CSV、绘制图表并生成报告，两个子 Agent 在后台核对退款记录、按注册月份对比流失率。*

## 为什么选择 lovia？

- **直接扩展内置助手。** 你可以直接给 `lovia web` 添加业务工具。
  如果已经写好了自己的 Agent，可以复用内置的聊天界面，也可以只提供 HTTP API，接入自己的前端。
- **轻量的 Python API。** 核心只依赖 `httpx`、`pydantic` 和 `pyyaml`。
  给带类型注解的函数加上 `@tool`，Agent 就能调用它。需要[结构化输出](https://cymoo.github.io/lovia/zh/structured-output/)时，
  用 Pydantic 模型定义并校验结果。Web、MCP 和 PDF 支持都按需安装。
- **长任务可以分工，也能中途调整。** 把独立的工作交给[后台子 Agent](https://cymoo.github.io/lovia/zh/multi-agent/)，
  运行期间可以继续补充指令。对话变长时，[上下文压缩](https://cymoo.github.io/lovia/zh/context/)会精简发给模型的内容，保留原始对话记录。
- **工具审批与故障恢复。** 可以要求发送邮件前先[审批](https://cymoo.github.io/lovia/zh/tools/#工具审批)，也可以为一次运行设置[预算](https://cymoo.github.io/lovia/zh/budgets/)。
  配置[检查点](https://cymoo.github.io/lovia/zh/sessions-and-checkpoints/)后，进程重启后可以从中断处继续。
  如果无法确定某次调用是否已经执行，框架只会自动重试标记为幂等的工具。
- **自由选择模型和工具。** 通过兼容 OpenAI 或 Anthropic 的 API 连接云端服务、本地模型或自建网关，
  也可以[实现自己的 Provider](https://cymoo.github.io/lovia/zh/providers/)。工作区、记忆和 MCP 都通过[插件接口](https://cymoo.github.io/lovia/zh/plugins/)接入，
  你可以用同一套接口扩展 Agent。
- **执行过程可追踪、可测试。** 无状态的 `Runner` 通过[同一个循环](https://github.com/cymoo/lovia/blob/main/docs/architecture.md)
  协调模型调用、工具执行和重试。你可以订阅类型化事件跟踪进度，也可以用 `ScriptedProvider` 模拟模型响应，离线测试真实工具。

## 用 lovia web 处理项目任务

`lovia web` 默认在当前目录工作，也可以用 `lovia web ~/code/app` 指定项目。
每个对话都可以单独选择模型、目录和权限。

- **文件与命令。** 在本机、SSH 主机或容器里编辑文件、运行命令、查看改动。
- **后台任务。** 关掉标签页后，任务仍会在服务端继续运行。后台任务完成后会在对话里汇报。
  你还可以安排定时任务、编辑助手的长期记忆。
- **技能与扩展。** 加载项目技能和 MCP 服务器，或通过[扩展](https://cymoo.github.io/lovia/zh/web-settings/#扩展)
  接入微信、Telegram 和消息通知。扩展以你的账户权限运行，请只安装信任的扩展。

**改动与权限。** 可以查看差异、恢复[已保存的文件版本](https://cymoo.github.io/lovia/zh/web-files/)。
Shell 命令造成的部分改动无法恢复。默认模式下，执行 `git push` 等命令前需要审批。
[命令规则](https://cymoo.github.io/lovia/zh/workspace/)不提供操作系统级的沙箱隔离。

**存储与访问。** `lovia web` 默认把设置和聊天记录保存在 `~/.lovia`，模型请求发往配置的服务。
监听本机回环地址时默认无需 token。监听其他地址时，如果没有提供 token，CLI 会自动生成一个。
[查看设置与 CLI](https://cymoo.github.io/lovia/zh/web-settings/)

## 构建你的第一个 Agent

运行 `pip install lovia` 安装核心库。没有 API 密钥也可以试用。保存下方的 `churn.py`，直接跳到[离线测试](#离线测试工具调用)。

使用 OpenAI 时，把下面两个占位符换成你的 API 密钥和支持工具调用的模型名。

```bash
export OPENAI_API_KEY="<your-api-key>"
export LOVIA_MODEL="<model-id>"
```

使用其他兼容 OpenAI 的服务时，还要把 `OPENAI_BASE_URL` 设为服务的 API 根地址。
使用 Anthropic 时，改用 `ANTHROPIC_API_KEY` 和 `LOVIA_MODEL="anthropic:<model-id>"`。
[查看模型配置](https://cymoo.github.io/lovia/zh/quickstart/#2-配置模型)

### 让 Agent 查询订阅数据

把下面的代码保存为 `churn.py`。工具返回截图中两个套餐 6 月的流失人数。
在实际应用中，可以把这两条示例数据换成数据库查询。

```python
from typing import Literal

from lovia import Agent, model_from_env, tool


@tool
def cancellations(plan: Literal["Basic", "Pro"]) -> int:
    """查询指定套餐在 6 月流失的用户数。"""
    return {"Basic": 108, "Pro": 36}[plan]


agent = Agent(
    name="analyst",
    model=model_from_env(required=False),
    instructions="分别查询 Basic（基础版）和 Pro（专业版）的流失人数，再计算占比，列出算式。",
    tools=[cancellations],
)

if __name__ == "__main__":
    print(agent.run_sync("6 月流失的用户中，基础版用户占多少？").output)
```

运行 `python churn.py`，你会看到类似的回答：「6 月基础版流失 108 人，专业版流失 36 人。
基础版占比为 108 ÷ (108 + 36) = **75%**。」

### 流式输出

将下面的代码保存到同一目录的 `stream.py`，运行 `python stream.py` 逐段显示回答。
[完整示例](https://github.com/cymoo/lovia/blob/main/examples/03_streaming.py)还演示了重试时如何处理已输出的内容。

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
    asyncio.run(reply("6 月流失的用户中，基础版用户占多少？"))
```

### 离线测试工具调用

安装核心库后，即使没有配置模型或 API 密钥，也可以运行这个示例。把它保存为 `churn.py` 同目录下的
`check_churn.py`。由 `ScriptedProvider` 模拟两轮模型响应，测试会检查真实工具返回给模型的数据。

```python
from lovia.testing import ScriptedProvider, call, text
from churn import agent

provider = ScriptedProvider([
    call("cancellations", {"plan": "Basic"}),
    text("基础版 6 月流失了 108 名用户。"),
])
test_agent = agent.clone(model=provider)
test_agent.run_sync("基础版 6 月流失了多少名用户？")

tool_result = provider.calls[1][-1]
assert tool_result.role == "tool"
assert tool_result.content == "108"
```

运行 `python check_churn.py`。两项断言都通过时，脚本会正常退出，没有额外输出。

## 构建你自己的 Agent 应用

运行 `pip install "lovia[web]"` 安装 Web 组件。任选下面一种写法保存为 `app.py`，运行 `python app.py`。
如果已经启动了 `lovia web`，先停止它，腾出默认端口 5683。

**启动内置助手。** 命令行里的 `lovia web` 也用 `default_app()` 创建应用。

```python
from lovia.web import default_app, serve

serve(default_app())
```

**托管自己的 Agent。** 把 `app.py` 放在 `churn.py` 旁边，保留上面 Python 示例的模型环境变量。

```python
from lovia.web import create_app, serve
from churn import agent

serve(create_app(agent))
```

在聊天页面里再问一次「6 月流失的用户中，基础版用户占多少？」
`create_app` 返回一个 FastAPI 应用，可以直接添加自己的路由。

**扩展内置助手。** 只从 `churn.py` 导入订阅查询工具，保留内置助手自己的模型设置。

```python
from lovia.web import default_app, serve
from churn import cancellations

serve(default_app(customize=lambda a: a.clone(tools=[*a.tools, cancellations])))
```

| 想做什么 | 入口 |
| --- | --- |
| 给内置助手加工具，保留设置、记忆和工作区 | `default_app(customize=...)` |
| 为自己的 Agent 定制聊天页面 | `create_app(agent, ui=ChatUI(...))` |
| 让用户在页面里选择模型 | `create_app(agent.clone(model=None), settings_dir="settings")` |
| 只为自己的前端提供 JSON 和 SSE API | `create_app(agent, ui=False)` |

想从独立项目开始，可以运行 `lovia web init myapp` 生成带离线测试的起步项目。

## 文档导航

| 想做什么 | 推荐阅读 |
| --- | --- |
| 快速上手 | [快速开始](https://cymoo.github.io/lovia/zh/quickstart/) · [速查表](https://cymoo.github.io/lovia/zh/cheatsheet/) · [示例](https://github.com/cymoo/lovia/blob/main/examples/README-zh.md) |
| 使用本地助手 | [Web 界面](https://cymoo.github.io/lovia/zh/web-ui/) · [文件与改动](https://cymoo.github.io/lovia/zh/web-files/) · [设置与 CLI](https://cymoo.github.io/lovia/zh/web-settings/) |
| 编写 Agent | [工具](https://cymoo.github.io/lovia/zh/tools/) · [护栏](https://cymoo.github.io/lovia/zh/guardrails/) · [会话与检查点](https://cymoo.github.io/lovia/zh/sessions-and-checkpoints/) · [记忆](https://cymoo.github.io/lovia/zh/memory/) |
| 管理运行过程 | [子 Agent](https://cymoo.github.io/lovia/zh/multi-agent/) · [取消与引导](https://cymoo.github.io/lovia/zh/cancellation/) · [重试与预算](https://cymoo.github.io/lovia/zh/budgets/) |
| 构建 Web 应用 | [教程](https://cymoo.github.io/lovia/zh/web-tutorial/) · [Web 服务端](https://cymoo.github.io/lovia/zh/web-server/) · [界面定制](https://cymoo.github.io/lovia/zh/web-customizing/) · [HTTP API](https://cymoo.github.io/lovia/zh/http-api/) |
| 测试与部署 | [离线测试](https://cymoo.github.io/lovia/zh/testing/) · [可观测性](https://cymoo.github.io/lovia/zh/observability/) · [生产部署](https://cymoo.github.io/lovia/zh/deployment/) |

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

CI 在 Python 3.10 至 3.14 上运行测试。自 1.0 起，[稳定性政策](https://cymoo.github.io/lovia/zh/stability/)规定，
重命名或移除承诺范围内的 API 时，弃用兼容层至少保留一个次版本，且不少于 30 天。
迁移方法和历史例外见[升级指南](https://cymoo.github.io/lovia/zh/upgrading/)，包括 [1.3.0 的事件更名](https://cymoo.github.io/lovia/zh/upgrading/#v130)。

## 参与贡献

先读[架构概览](https://github.com/cymoo/lovia/blob/main/docs/architecture.md)和
[开发指南](https://github.com/cymoo/lovia/blob/main/AGENTS.md)。
在虚拟环境中进入仓库根目录，运行 `pip install -e ".[dev]"` 安装开发依赖，再运行 `python -m pytest`。

## 许可证

[MIT](https://github.com/cymoo/lovia/blob/main/LICENSE)
