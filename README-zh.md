# lovia

[![PyPI](https://img.shields.io/pypi/v/lovia)](https://pypi.org/project/lovia/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/lovia/)
[![CI](https://github.com/cymoo/lovia/actions/workflows/ci.yml/badge.svg)](https://github.com/cymoo/lovia/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/cymoo/lovia/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-cymoo.github.io%2Flovia-black)](https://cymoo.github.io/lovia/zh/)

[English](https://github.com/cymoo/lovia/blob/main/README.md) | **简体中文**

**lovia 是一个轻量、可扩展的 Python Agent 框架，自带本地 AI 助手。**

你可以用 Python 编写自己的 Agent，也可以运行 `lovia web`，让助手分析数据、编辑文件、执行命令。
内置助手基于 lovia 的公开 API 构建。你可以用同一套接口扩展助手，为自己的 Agent 配上聊天界面，
或将它接入现有应用。

核心只依赖 `httpx`、`pydantic` 和 `pyyaml`。通过兼容 OpenAI 或 Anthropic 的 API，可以连接云端服务或本地模型。

[快速开始](https://cymoo.github.io/lovia/zh/quickstart/) ·
[完整文档](https://cymoo.github.io/lovia/zh/) ·
[速查表](https://cymoo.github.io/lovia/zh/cheatsheet/) ·
[示例](https://github.com/cymoo/lovia/blob/main/examples/README-zh.md)

| 从这里开始 | 安装（Python 3.10+） | 下一步 |
| --- | --- | --- |
| [用 Python 编写 Agent](#构建你的第一个-agent) | `pip install lovia` | 让 Agent 调用自己的函数 |
| [使用本地 AI 助手](#用-lovia-web-处理项目任务) | `pip install "lovia[web]"` | 在信任的项目目录里运行 `lovia web` |
| [构建自己的 Agent 应用](#构建自己的-agent-应用) | `pip install "lovia[web]"` | 复用聊天界面、扩展助手或接入现有系统 |

![lovia web 展示半年内两个套餐的用户流失趋势、生成的 report.md 和两项后台任务](https://raw.githubusercontent.com/cymoo/lovia/main/docs/images/web-ui-zh.webp)

*演示使用模拟数据。助手读取 CSV、绘制图表并生成报告，两个子 Agent 在后台核对退款记录、按注册月份对比流失率。*

## 为什么选择 lovia？

**内置助手与应用定制。** 可以给 `lovia web` 添加业务工具。
如果已经写好了自己的 Agent，可以复用内置的聊天界面，也可以只提供 HTTP API，接入自己的前端。

**简洁的 Python API。** 用 `@tool` 将带类型注解的函数注册为工具，用 Pydantic 模型校验[结构化输出](https://cymoo.github.io/lovia/zh/structured-output/)。
你可以直接用 Python 编写业务逻辑，无需继承框架基类或预先定义工作流。

**多 Agent 协作与长任务。** 把独立的工作交给[后台子 Agent](https://cymoo.github.io/lovia/zh/multi-agent/)，
运行期间可以继续补充指令。对话变长时，[上下文压缩](https://cymoo.github.io/lovia/zh/context/)会精简发给模型的内容，保留原始对话记录。

**工具审批与故障恢复。** 可以要求发送邮件前先[审批](https://cymoo.github.io/lovia/zh/tools/#工具审批)，也可以为一次运行设置[预算](https://cymoo.github.io/lovia/zh/budgets/)。
[Session 与 Checkpoint](https://cymoo.github.io/lovia/zh/sessions-and-checkpoints/) 分别保存对话历史和单次运行的进度。
配置持久化检查点后，进程重启时可以恢复未完成的任务。如果邮件可能已经发出，恢复时框架不会自动重发，除非发信工具被标记为幂等。

**模型与扩展机制。** 接入其他模型协议时，可以[实现自己的 Provider](https://cymoo.github.io/lovia/zh/providers/)。
工作区、记忆、Skills 和 MCP 都通过[插件接口](https://cymoo.github.io/lovia/zh/plugins/)接入，你可以用同一套接口扩展 Agent。

**透明的运行机制。** 模型调用、工具执行、重试和持久化都由[同一个运行循环](https://github.com/cymoo/lovia/blob/main/docs/architecture.md)协调。
你可以订阅类型化事件了解进度，借助[追踪记录](https://cymoo.github.io/lovia/zh/observability/)排查问题，也可以在测试中用预设的模型响应复现执行过程。

## 构建你的第一个 Agent

运行 `pip install lovia` 安装核心库。下面用截图里的 6 月数据，让 Agent 算出基础版用户占当月流失用户的比例。
[查看完整示例和运行说明](https://github.com/cymoo/lovia/blob/main/examples/subscription_analysis/README-zh.md)。

这个 Python 示例从环境变量读取模型配置，不会使用你在 `lovia web` 设置页里添加的模型。
使用 OpenAI 时，把下面两个占位符换成你的 API 密钥和支持工具调用的模型名。

```bash
export OPENAI_API_KEY="<your-api-key>"
export LOVIA_MODEL="<model-id>"
```

使用其他兼容 OpenAI 的服务时，还要把 `OPENAI_BASE_URL` 设为服务的 API 根地址。
使用 Anthropic 时，改用 `ANTHROPIC_API_KEY` 和 `LOVIA_MODEL="anthropic:<model-id>"`。
[查看模型配置](https://cymoo.github.io/lovia/zh/quickstart/#2-配置模型)

把下面的代码保存为 `churn.py`。接入实际数据时，可以把字典查询换成数据库查询。

```python
from typing import Literal

from lovia import Agent, model_from_env, tool


@tool
def cancellations(plan: Literal["Basic", "Pro"]) -> int:
    """查询指定套餐在 6 月流失的用户数。"""
    return {"Basic": 108, "Pro": 36}[plan]


agent = Agent(
    name="analyst",
    model=model_from_env(required=False),  # 未配置模型时也能单独导入工具。
    instructions="先查询 Basic（基础版）和 Pro（专业版）的人数，再计算占比。",
    tools=[cancellations],
)
question = "6 月流失的用户中，基础版用户占多少？"

if __name__ == "__main__":
    print(agent.run_sync(question).output)
```

运行 `python churn.py`，你会看到类似的回答。

> 6 月共流失 144 名用户，其中基础版 108 人，专业版 36 人。基础版占比为 **75%**（108 ÷ 144）。

lovia 的 API 以异步调用为主。普通脚本可以用 `run_sync()`，异步函数里可以用
[`agent.stream()`](https://github.com/cymoo/lovia/blob/main/examples/subscription_analysis/stream.py) 逐段显示回答，
或用 [`await agent.run()`](https://github.com/cymoo/lovia/blob/main/examples/subscription_analysis/async_run.py) 等待完整结果。

```python
result = await agent.run(question)
print(result.output)
```

## 构建自己的 Agent 应用

运行 `pip install "lovia[web]"` 安装 Web 组件，沿用上面的模型配置。
要给分析 Agent 配上聊天界面，在 `churn.py` 旁边新建 `app.py`，写入以下代码。

```python
from churn import agent
from lovia.web import serve

serve(agent)
```

运行 `python app.py`，打开[聊天页面](http://127.0.0.1:5683)，再问一次「6 月流失的用户中，基础版用户占多少？」
这个应用默认把聊天记录保存在当前目录下的 `.lovia/analyst.db`。

如果需要自定义标题或添加路由，可以用 `create_app` 创建 FastAPI 应用。
把 `serve(agent)` 换成下面几行即可。

```python
from lovia.web import create_app

app = create_app(agent, title="订阅分析助手")
serve(app)
```

`create_app(agent)` 为你写的 Agent 提供聊天界面和 HTTP API，默认沿用 Agent 的模型。
`default_app()` 创建完整的 `lovia web` 助手，沿用设置页里的模型。你可以只导入 `cancellations` 工具，
通过 `customize` 把它加到助手里，保留原有的工作区和记忆。

| 想做什么 | 入口 |
| --- | --- |
| 启动完整的内置助手 | `serve(default_app())` |
| [给内置助手添加订阅查询工具](https://github.com/cymoo/lovia/blob/main/examples/subscription_analysis/assistant.py) | `default_app(customize=...)` |
| 为自己的 Agent 定制聊天页面 | `create_app(agent, ui=ChatUI(...))` |
| 在浏览器里选择模型 | `create_app(agent.clone(model=None), settings_dir="settings")` |
| 只为自己的前端提供 JSON 和 SSE API | `create_app(agent, ui=False)` |

想从独立项目开始，可以运行 `lovia web init myapp` 生成起步项目。

## 用 lovia web 处理项目任务

在信任的项目目录里运行 `lovia web`，或用 `lovia web ~/code/app` 指定项目。
打开[聊天页面](http://127.0.0.1:5683)，添加一个模型。需要换端口时，可以运行 `lovia web --port 8000`。

每个对话都可以单独选择模型、目录和权限。助手会读取项目中的 `AGENTS.md`，并加载 `.agents/skills` 下的技能。

- **文件与命令。** 在本机、SSH 主机或容器里编辑文件、运行命令、查看改动。
- **后台任务。** 关掉标签页后，任务仍会在服务端继续运行。后台任务完成后会在对话里汇报。
  你还可以安排定时任务、编辑助手的长期记忆。
- **MCP 与扩展。** 连接已有的 MCP 服务器，或通过[扩展](https://cymoo.github.io/lovia/zh/web-settings/#扩展)
  接入微信、Telegram 和消息通知。扩展以你的账户权限运行，请只安装信任的扩展。

**改动与权限。** 可以查看差异、恢复[已保存的文件版本](https://cymoo.github.io/lovia/zh/web-files/)。
Shell 命令造成的部分改动无法恢复。默认模式下，执行 `git push` 等命令前需要审批。
[命令规则](https://cymoo.github.io/lovia/zh/workspace/)不提供操作系统级的沙箱隔离。

**存储与访问。** `lovia web` 默认把设置和聊天记录保存在 `~/.lovia`，模型请求发往配置的服务。
监听本机回环地址时默认无需 token。监听其他地址时，如果没有提供 token，CLI 会自动生成一个。
[查看设置与 CLI](https://cymoo.github.io/lovia/zh/web-settings/)

## 文档导航

| 想做什么 | 推荐阅读 |
| --- | --- |
| 快速上手 | [快速开始](https://cymoo.github.io/lovia/zh/quickstart/) · [速查表](https://cymoo.github.io/lovia/zh/cheatsheet/) · [示例](https://github.com/cymoo/lovia/blob/main/examples/README-zh.md) |
| 使用本地助手 | [Web 界面](https://cymoo.github.io/lovia/zh/web-ui/) · [文件与改动](https://cymoo.github.io/lovia/zh/web-files/) · [设置与 CLI](https://cymoo.github.io/lovia/zh/web-settings/) |
| 编写 Agent | [工具](https://cymoo.github.io/lovia/zh/tools/) · [护栏](https://cymoo.github.io/lovia/zh/guardrails/) · [会话与检查点](https://cymoo.github.io/lovia/zh/sessions-and-checkpoints/) · [记忆](https://cymoo.github.io/lovia/zh/memory/) |
| 管理运行过程 | [子 Agent](https://cymoo.github.io/lovia/zh/multi-agent/) · [取消与引导](https://cymoo.github.io/lovia/zh/cancellation/) · [重试与预算](https://cymoo.github.io/lovia/zh/budgets/) |
| 构建自己的 Agent 应用 | [教程](https://cymoo.github.io/lovia/zh/web-tutorial/) · [Web 服务端](https://cymoo.github.io/lovia/zh/web-server/) · [界面定制](https://cymoo.github.io/lovia/zh/web-customizing/) · [HTTP API](https://cymoo.github.io/lovia/zh/http-api/) |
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

CI 覆盖 Python 3.10 至 3.14。根据自 1.0 起实施的[稳定性政策](https://cymoo.github.io/lovia/zh/stability/)，
重命名或移除承诺范围内的 API 时，原则上保留至少一个次版本且不少于 30 天的兼容期。
破坏性改动、例外及迁移方法见[升级指南](https://cymoo.github.io/lovia/zh/upgrading/)。

## 参与贡献

先读[架构概览](https://github.com/cymoo/lovia/blob/main/docs/architecture.md)和
[开发指南](https://github.com/cymoo/lovia/blob/main/AGENTS.md)。
在虚拟环境中进入仓库根目录，运行 `pip install -e ".[dev]"` 安装开发依赖，再运行 `python -m pytest`。

## 许可证

[MIT](https://github.com/cymoo/lovia/blob/main/LICENSE)
