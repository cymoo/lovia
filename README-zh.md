# lovia

[![PyPI](https://img.shields.io/pypi/v/lovia)](https://pypi.org/project/lovia/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)](https://pypi.org/project/lovia/)
[![CI](https://github.com/cymoo/lovia/actions/workflows/ci.yml/badge.svg)](https://github.com/cymoo/lovia/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/cymoo/lovia/blob/main/LICENSE)
[![Docs](https://img.shields.io/badge/docs-cymoo.github.io%2Flovia-black)](https://cymoo.github.io/lovia/zh/)

[English](https://github.com/cymoo/lovia/blob/main/README.md) | **简体中文**

**同一个 Agent 循环，三种用法。** lovia 是一个 Python Agent 框架：可以作为库导入，
可以作为浏览器里开箱即用的助手直接运行，也可以拆开来搭建你自己的产品。每一层都建在下一层
之上，从一个脚本走到一个产品，不用换框架。核心只依赖 `httpx`、`pydantic` 和 `pyyaml`，
其余能力都按需安装。

| 把 lovia 用作… | 你得到什么 | 从这里开始 |
| --- | --- | --- |
| [**库**](#作为库) | 用普通 Python 写的 Agent 循环：工具、流式输出、会话、审批、上下文管理 | `pip install lovia` |
| [**开箱即用的 harness**](#作为开箱即用的-harnesslovia-web) | 一个本地助手，直接在你的项目目录里干活：文件、shell、记忆、skills、MCP | `pip install "lovia[web]"`，然后 `lovia web` |
| [**自定义 harness 的底座**](#作为自定义-harness-的底座) | 把这个助手当作工具箱：加工具、换品牌、加视图，或者只用它的 API | `lovia[web]`，然后 `default_app()` 或 `create_app()` |

## 作为库

```bash
pip install lovia
export OPENAI_BASE_URL=https://your-endpoint/v1  # 任何 OpenAI 兼容端点
export OPENAI_API_KEY=...
```

```python
from lovia import Agent, tool


@tool
def get_order(order_id: str) -> str:
    """根据订单号查询订单状态。"""
    return f"订单 {order_id}：两天前已发货，预计周四送达。"


agent = Agent(
    name="support",
    instructions="回答前先查询订单，用一两句话回复。",
    model="glm-5.3",  # 你的端点提供的模型
    tools=[get_order],
)

print(agent.run_sync("我的订单 A-1042 到哪了？").output)
```

异步代码里用 `await Runner.run(agent, ...)`，需要类型化事件流就用 `Runner.stream(...)`。
使用 Anthropic 时，设置 `ANTHROPIC_API_KEY` 并写 `model="anthropic:<model>"`
（见[配置模型](https://cymoo.github.io/lovia/zh/quickstart/#2-配置模型)）。

循环之上的能力，每一项都只需几行代码：

- [**工具**](https://cymoo.github.io/lovia/zh/tools/)来自带类型的函数，并发执行，结果可以原样作为回答
  （[`return_direct`](https://cymoo.github.io/lovia/zh/tools/#结果直接作为回答return_direct)），
  运行中还能[报告进度](https://cymoo.github.io/lovia/zh/tools/#报告进度)；
  [**结构化输出**](https://cymoo.github.io/lovia/zh/structured-output/)直接校验成 Pydantic 模型。
- [**多 Agent**](https://cymoo.github.io/lovia/zh/multi-agent/)：在后台运行、做完汇报、
  必要时中途给父 Agent 发消息、还能被追问的子 Agent——从零开始，或从当前对话 fork 出来，
  每个任务用适合它的模型。
- [**审批**](https://cymoo.github.io/lovia/zh/tools/#工具审批)：敏感工具的调用可以由任意 UI
  决定，也可以挂起运行，等有人回来再答；在网页界面里，会先问 agent 的 `approval_handler`，
  它可以不出卡片直接批准一次调用。
- [**Session 与 Checkpoint**](https://cymoo.github.io/lovia/zh/sessions-and-checkpoints/)：
  对话持久化，崩溃的运行从中断处续跑；可能已经执行过的调用不会重复，除非工具声明了幂等。
- [**上下文压缩**](https://cymoo.github.io/lovia/zh/context/)：从不改写 transcript，
  让 provider 的提示词缓存持续命中。
- [**工作区**](https://cymoo.github.io/lovia/zh/workspace/)：文件和 shell 工具由同一套
  路径与命令策略管理，可以在本地、SSH 主机或容器里。
- [**插件**](https://cymoo.github.io/lovia/zh/plugins/)：Skills、MCP、Todo 和长期记忆，
  用的就是你也能用的那套扩展机制。
- [**护栏**](https://cymoo.github.io/lovia/zh/guardrails/)、
  [**重试与预算**](https://cymoo.github.io/lovia/zh/budgets/)、
  [**取消与运行中引导**](https://cymoo.github.io/lovia/zh/cancellation/)，
  以及[**离线测试**](https://cymoo.github.io/lovia/zh/testing/)。

**→ [速查表](https://cymoo.github.io/lovia/zh/cheatsheet/)**：每个功能一段代码 ·
[快速开始](https://cymoo.github.io/lovia/zh/quickstart/) ·
[示例](https://github.com/cymoo/lovia/tree/main/examples)：按编号排列、可直接运行的脚本

## 作为开箱即用的 harness：`lovia web`

```bash
pip install "lovia[web]"
lovia web
```

打开 `http://127.0.0.1:5683`，添加一个模型，它就在你启动的目录里开始干活
（`lovia web ~/code/app` 可以换一个目录）。

![lovia web 界面](https://raw.githubusercontent.com/cymoo/lovia/main/docs/images/web-ui.webp)

*对话里是画出来的性能分析图和它写的修复；右侧是仍在后台运行的两个任务和两条命令。*

- **不只会说，真的动手。** 改文件、跑命令、搜网页、维护计划。独立的工作交给后台子 Agent；
  子 Agent 汇报回来、或长命令跑完时，对话会自己接着往下做。
- **它的修改可以撤回。** 它改过的文件会留下每条消息之前的版本：对比一下，一键还原。不可撤回的命令
  先询问并说明原因；危险命令在任何权限模式下都会被拒绝。
- **多个项目，在哪都行。** 对话按工作区分组，每个都有自己的目录、模型和权限——在本机、
  SSH 主机上或容器里。
- **关掉标签页，运行照旧。** 运行中随时插话引导、分支对话、定时运行、维护一份可编辑的记忆，
  还能按说过的话找到任何一段对话。
- **扩展。** 在设置 → 扩展里一键安装官方扩展：在微信或 Telegram 里和助手对话、
  回答好了或助手在等你时手机收到通知、把各个对话里的待办收到一页。其他扩展可以从 PyPI、
  GitHub 或本地路径安装；扩展以 lovia 自己的身份运行，只装你信任的。

所有数据都放在 `~/.lovia` 里，从不放进你的仓库。在 `127.0.0.1` 上无需认证；绑定其他地址
时必须使用 token。

**→ [使用 lovia web](https://cymoo.github.io/lovia/zh/web-ui/)** ·
[文件与改动](https://cymoo.github.io/lovia/zh/web-files/) ·
[设置与 CLI](https://cymoo.github.io/lovia/zh/web-settings/)

## 作为自定义 harness 的底座

`lovia web` 由一组公开的部件组装而成。按需要选择深度：

| 你想要 | 用法 | 保留什么 |
| --- | --- | --- |
| 同一个助手，再加上你的工具 | `default_app(customize=...)` | `lovia web` 的全部：设置页、记忆、工作区、定时任务 |
| 你自己的 Agent，放进换了品牌、加了扩展的聊天页面 | `create_app(agent, ui=ChatUI(...))` | 聊天页面：流式输出、审批、历史、文件 |
| 你自己的 Agent，模型在页面里选 | `create_app(agent, settings_dir=...)` | 聊天页面，加上“设置 → 模型”和模型按钮 |
| 你自己的前端 | `create_app(agent, ui=False)` | 页面背后的 JSON + SSE API（`/api/docs`） |

**同一个助手，再加上你的工具。** `default_app()` 构建的正是 `lovia web` 启动的应用，
`customize` 把它构建的每个 Agent 交给你扩展：

```python
from lovia import tool
from lovia.web import default_app, serve


@tool
def order_status(order_id: str) -> str:
    """查询订单。"""
    return "shipped"


serve(default_app(customize=lambda agent: agent.clone(tools=[*agent.tools, order_status])))
```

**你的 Agent，你的页面。** `create_app(agent)` 原样托管你构建的 Agent。它返回一个
FastAPI 应用，你自己的路由可以直接挂在旁边：

```python
from lovia.web import ChatUI, create_app, serve

app = create_app(
    agent,
    title="Acme",
    auth=my_auth,          # 任意 FastAPI 依赖
    run_deps=my_run_deps,  # 谁在提问、页面上选了什么 -> ctx.deps
    ui=ChatUI(assets="ui", styles=["theme.css"], logo="logo.svg", scripts=["acme.js"]),
)
serve(app)
```

`lovia web init myapp` 生成这样一个起步项目：托管一个带工具的 Agent 的 `app.py`、
可离线运行的 `test_app.py`，以及 `ui/` 目录。

- **能渲染 UI 的工具结果。** 工具返回 `ui_result(kind, props)` 即可。内置表格、ECharts
  图表和沙箱 HTML 页面。
- **可脚本化的页面。** 你的脚本通过 `window.lovia` 注册渲染器、工具卡片、斜杠命令，
  以及聊天旁边的整页视图。模板 block、设计 token 和 `data-i18n` 键分别用来改页面的结构、
  外观和文案。`lovia web init-ui ui` 生成脚手架目录。
- **可运行的示例。** 示例 `26`–`27` 和 `31`–`35` 覆盖托管、组件、品牌定制和扩展脚本。
  [lovia-react](https://github.com/cymoo/lovia-react) 演示了用 React 视图扩展内置聊天页面。

**你自己的前端。** `create_app(agent, ui=False)` 只提供 API，可以单独运行，也可以用
`app.mount(...)` 挂进你自己的 FastAPI 应用。

**→ [Web 服务端指南](https://cymoo.github.io/lovia/zh/web-server/)** ·
[搭建你自己的 harness](https://cymoo.github.io/lovia/zh/web-tutorial/) ·
[HTTP API](https://cymoo.github.io/lovia/zh/http-api/) ·
[生产部署](https://cymoo.github.io/lovia/zh/deployment/)

## 设计原则

- **简洁。** 不可变的 `Agent`、无状态的 `Runner`、`@tool`，以及作为唯一扩展轴的插件。
  每个部件的心智模型都不超过一屏。
- **轻量。** 只有三个硬依赖。MCP、Web 应用和 PDF 读取都是 extra，用到时才导入。
- **读得懂。** 模型调用、工具执行、重试和持久化都在一个显式的循环里。遇到意外行为，
  顺着一条链查下去就行。
- **可扩展，但克制。** 扩展点都是 dataclass、Protocol 和装饰器，从不靠继承。能在应用层
  用几行代码搞定的，就不做进框架。

## 安装

lovia 需要 Python 3.10 或更新版本。

| 需求 | 安装 |
| --- | --- |
| 核心库 | `pip install lovia` |
| MCP | `pip install "lovia[mcp]"` |
| `web_fetch` 读取 PDF | `pip install "lovia[pdf]"` |
| Web 应用（含 MCP 和 PDF） | `pip install "lovia[web]"` |
| 可运行示例 | `pip install "lovia[examples,web]"` |

## 项目状态

lovia 从 1.0 起进入稳定版。[稳定性](https://cymoo.github.io/lovia/zh/stability/)承诺范围内的
内容，重命名或移除前都会保留弃用兼容层至少一个次版本，且不少于 30 天；每次破坏性改动都列在
[升级指南](https://cymoo.github.io/lovia/zh/upgrading/)里。

## 许可证

[MIT](https://github.com/cymoo/lovia/blob/main/LICENSE)
