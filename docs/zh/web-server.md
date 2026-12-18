# Web 服务端

Web 包基于 FastAPI。`create_app()` 构建 ASGI 应用，所有服务选项都在这里配置；
`serve()` 负责用 uvicorn 运行它。

```bash
pip install "lovia[web]"
```

```python
from lovia import Agent
from lovia.web import create_app, serve

agent = Agent(name="assistant", model="<model>")
serve(create_app(agent, db_path="lovia.db"), host="127.0.0.1", port=5683)
```

`lovia web init myapp` 生成一个围绕 `create_app` 的起步项目：`app.py` 托管一个带工具的
Agent，`test_app.py` 离线测试它（见[测试 Web 应用](testing.md#测试-web-应用)），`ui/` 是
[页面定制目录](web-customizing.md)。用 `LOVIA_MODEL=<model> lovia web --app app:app --reload` 运行。

本页讲托管本身：三个入口、`create_app()` 的选项，以及服务端运行的各项功能。Web 指南的其余部分：

- [搭建你自己的 harness](web-tutorial.md)：教程，从 `lovia web init` 到一个有测试的应用。
- [定制页面](web-customizing.md)：`ui/` 目录、模板 block、设计变量、`data-part`、文案。
- [扩展页面](web-extensions.md)：`window.lovia`，包括脚本、事件、工具卡片、命令、视图、UI 组件。
- [认证与安全](web-security.md)：`token` 和 `auth=`、路径前缀、安全检查、CSP。

## 三个入口

构建应用的函数有两个，对应三种需求：

- **`create_app(agent)`：原样托管你写的 Agent。** 默认值跟随 core，不替你做决定；页面只显示这个 Agent 用得上的部分。
  本页后面讲的都是它。
- **`create_app(agent, settings_dir=...)`：托管你写的 Agent，模型由使用它的人在“设置 → 模型”里配。**
  页面多出这一页、模型按钮和首次配置引导，助手的其它设置一概没有（见[模型在设置里配](#模型在设置里配)）。
- **`default_app(...)`：`lovia web` 启动的那个应用**——现成的助手，在浏览器里配置，保存在 home 目录里。
  命令行只是它的一层包装，所以 `lovia web` 能做的它都能做；命令行参数表达不了的，用 `customize`。

```python
from lovia import tool
from lovia.web import default_app, serve


@tool
def order_status(order_id: str) -> str:
    """查询订单。"""
    return "shipped"


def customize(agent):
    return agent.clone(tools=[*agent.tools, order_status])


serve(default_app(workspace=".", customize=customize))
```

| | `default_app()` / `lovia web` | `create_app(agent, settings_dir=)` | `create_app(agent)` |
| --- | --- | --- | --- |
| Agent | 按 `config.json` 构建：技能、记忆、待办、网页搜索、定时任务、后台子 Agent、工作区 | 你自己的，跑在设置里配的模型上 | 你自己的 |
| 设置页（模型、助手、技能、MCP、联网搜索）、模型按钮、首次配置引导 | 有 | 只有模型页、模型按钮和首次配置引导 | 没有，在代码里配置 |
| 项目的 `AGENTS.md` 和 `.agents/skills`，按对话加载 | 有 | 用 `WorkspaceSwitch(agent_for=)` | 用 `WorkspaceSwitch(agent_for=)` |
| 权限模式按钮 | 启动参数允许的每一种 | 传 `workspaces=WorkspaceSwitch()` | 传 `workspaces=WorkspaceSwitch()` |
| 最大轮数 / 追问建议 / 审批超时 | `500` / 开 / 60 秒 | `200` / 关 / 不超时 | `200` / 关 / 不超时 |
| 聊天记录 | `<home>/lovia.db` | `./.lovia/<agent>.db` | `./.lovia/<agent>.db` |

`default_app(*, home="~/.lovia", workspace=".", readonly=False, lock_workspace=False, db_path=None,
originals=True, customize=None, ...)`：前五个就是命令行的开关（`--home`、`DIR`（`None` 即 `--no-workspace`）、`--readonly`、
`--lock-workspace`、`--db`）。`originals=False` 不保存对话改过的文件之前的版本。`extension_skills` 由
[`Extensions.app_options()`](web-writing-extensions.md#在自己的应用里) 给出。其余的——`title`、`budget`、`max_background_runs`、`token`、`auth`、`desktop`、`ui`、`cors_origins`、`lifespan`、`run_deps`、
`tracer`——就是 `create_app` 的同名选项；在设置页保存不会改动它们。

`customize(agent)` 会拿到配置构建出的每个 Agent——助手和它的后台子 Agent 都一样——并返回要托管的那个，
名字不能变。启动时调用一次，之后每次在设置页保存都会再调用。用它加工具、插件、hook 或指令片段；基础的 `instructions`、
工作区和 `Skills` 插件每个对话都会重新生成（指令来自设置页和项目的 `AGENTS.md`），所以替换其中任何一个都会被拒绝，抛
`UserError`：指令用 `agent.with_instructions(fn)` 追加，技能目录在设置 → 技能里添加。

有些东西不想给助手交出去的任务，就问这次运行，而不是问 Agent：fork 跑的就是助手本身。`is_task_run()` 在后台任务对话里的运行中为真
（子 Agent 的任务，新开的或 fork 的，包括发给它的消息、继续它的后续消息和恢复），在用户自己的对话里、以及不是服务启动的运行里为假。
在插件的 `setup` 里调用它：

```python
from lovia import PluginInstance
from lovia.web import is_task_run


class Capture:
    name = "capture"

    async def setup(self, ctx):
        if is_task_run():  # 任务收到的话不是用户的待办
            return PluginInstance()
        return PluginInstance(tools=[capture_todo])


def customize(agent):
    return agent.clone(plugins=[*agent.plugins, Capture()])
```

插件少给的东西会改变 fork 的提示，fork 就用不上父对话已缓存的那部分。在意这一点的话，保留工具和指令，
改用 `PluginInstance(tool_guardrails=...)` 里的[工具护栏](guardrails.md#工具护栏)拒绝调用。

不要在这里改 Agent 的 `model`。模型归**设置 → 模型**管：对话自己选的模型、子 Agent 的模型、压缩窗口都按那里的模型档案来算，
hook 里换进来的模型它们都不知道。想在代码里固定模型，就自己构建 Agent，用 `create_app` 托管。

`lovia web --app mymodule:app` 可以托管以上任一种方式构建的应用，所以定制过的 `default_app` 仍然能用命令行的
`--host`、`--port` 和日志参数。开发时加上 `--reload`，代码一改服务就会重启（见 [CLI 选项](web-settings.md#cli-选项)）。

## 从命令行加载自定义 Agent

创建 `app.py`：

```python
from lovia import Agent

assistant = Agent(
    name="assistant",
    instructions="清晰回答，并在有助于提高准确性时使用工具。",
    model="<model>",
)
```

然后运行：

```bash
lovia web --app app:assistant
```

`--app MODULE:ATTR` 接受一个 Agent、`{name: agent}` 映射，或由 `create_app()` 构建的应用
（也可以是返回其中任意一种的无参工厂函数）。应用会按构建时的配置原样运行，沿用自定义的认证、
存储和 UI 选项；CLI 仍负责 host、port、日志和启动信息。原本会传给 `create_app()` 的选项
（`--token`、`--db`、`--title` 等）会被忽略并给出警告。Python 部署和 ASGI 集成详见
[`create_app()` 与 `serve()`](#create_app-与-serve)。

想保留 `lovia web` 的全部功能，再加点自己的东西——一个工具、一个插件、自己的鉴权——就在代码里用
[`default_app()`](#三个入口) 构建同一个应用，再托管它。想托管自己的 Agent，
又让使用它的人在这里选择和配置模型，就构建时不给模型，并传
[`create_app(agent, settings_dir=...)`](#模型在设置里配)。

界面支持 GitHub 风格 Markdown、代码高亮、Mermaid 和内嵌图片。默认 Agent 已知道这些能力；
自定义 Agent 不会自动获得相关提示。如果希望模型主动使用这些格式，可以加入 `SURFACE_NOTE`：

```python
from lovia.web import SURFACE_NOTE

assistant = Agent(
    name="assistant",
    instructions="清晰回答。\n\n" + SURFACE_NOTE,
    model="<model>",
)
```

## 模型在设置里配

构建 Agent 时不给模型，再指定一个存放设置的目录：

```python
from lovia import Agent, tool
from lovia.web import create_app, serve


@tool
def lookup(key: str) -> str:
    """按键查值。"""
    return key


agent = Agent(name="data-analyst", instructions="根据数据回答。", tools=[lookup])
serve(create_app(agent, settings_dir="~/.my-app"))
```

`settings_dir` 是一个目录，其中的 `config.json` 保存模型连接和它们的 API 密钥，格式与 `lovia web` 的
[home](web-settings.md#home-目录) 相同。目录不存在时会自动创建，保护方式也和那个 home 一样：只有属主可访问，
放一个忽略全部内容的 `.gitignore`；仓库根目录，或 `.gitignore` 没有忽略全部内容的目录，会被拒绝。

页面显示“设置 → 模型”、输入框里的[模型按钮](web-settings.md#模型配置与切换)，没配置模型时显示首次配置引导。
助手的设置一概不显示：没有助手、技能、MCP、联网搜索、语音输入这几页，“通用”里只剩浏览器自己的偏好。

- **每次运行都用已配置的模型**：对话自己选的，否则用默认的。在设置里保存后，同样的 Agent 换到新模型上继续服务，
  你的代码不会再跑一遍；指令、工具、插件、hook 和工作区都保持你构建时的样子。托管多个 Agent 时，它们都用默认模型。
- **随模型而定的部分。** Agent 的 `Compaction`（默认的上下文策略）会换成按模型档案上下文窗口设定的那个；
  其它类型的策略，以及 `create_app(context_policy=)`，保持原样。构建时没有模型的子 Agent 跑在所在对话的模型上。
  标题用担任辅助角色的模型，没有就用默认模型。
  视觉角色的 `describe_image` 工具，只有每个托管的 Agent 都有本地工作区时才会挂上。
- **留在代码里的**：`max_turns=`，以及语音输入 `transcribe=`。
- **启动时以 `UserError` 拒绝**：自带模型的 Agent；`title_model=`；位于某个 Agent
  本地工作区里的 `settings_dir`（那里的工具能读到密钥）。

这个文件里有些内容这种方式不读。顶层的系统代理不读：模型自己的系统代理留在“跟随全局”时，按服务启动时的设置走
（`LOVIA_HTTP_TRUST_ENV`，没设就走本机代理）。`assistant.max_turns` 也不读，`assistant`、`search`、`skills`、
`mcp`、`voice` 的其余内容同样不读，保存时原样写回。模型的“给助手的说明”不起作用。

`lovia web --home` 可以用同一个目录，两边共用一套密钥。代价是两边会改动彼此的默认模型，而且一方保存后，
另一方要等自己下次保存或重启才看到，不是实时的。

`config.json` 里的密钥是明文：让它远离 Agent 工作的地方（见[安全检查](web-security.md#安全检查)）。

从环境变量配模型迁移过来：去掉 `model=model_from_env()`，再传 `settings_dir=`。

## `create_app()` 与 `serve()`

`serve(target, *, host="127.0.0.1", port=5683, allowed_hosts=(), **uvicorn_kwargs)` 运行由 `create_app()`
构建的应用；直接传入 Agent（或 `{name: agent}` 映射）时，则按默认选项构建应用，
`serve(agent)` 是最快的启动方式。`log_level`、`ssl_certfile`、`root_path`
（[部署在代理后面时](web-security.md#部署在路径前缀下)）等选项会原样传给 uvicorn。应用只在当前这一个进程里运行：
需要 `reload`、`workers` 或其他 ASGI 服务器时，不必经过 `serve()`。
在回环地址上，既没有 `token` 也没有 `auth` 的应用和 `lovia web` 一样，只应答本机自己的地址和它自己的页面
（[详情](web-security.md#本机上的-lovia-web)）。

`create_app(agent_or_agents, ...)` 的选项：

| 选项 | 默认值 | 说明 |
| --- | --- | --- |
| `agent_or_agents` | 必填 | 一个 Agent 或 `{name: agent}` 映射；第一个是默认 Agent，请求没指明时用它 |
| `db_path` / `store` / `session` | `./.lovia/<agent>.db` | Transcript 和聊天元数据存储 |
| `max_turns` / `budget` / `retry` / `context_policy` | `200` / `None` / `None` / `None` | 应用于每个托管 Run 的设置；`max_turns` 也可以是 `{name: n}` 映射，每个 Agent 一个（没列出的用 `200`）。后台子 Agent 任务的 `Subagents` 插件设了自己的 `max_turns` / `budget` 就用插件的，没设就用这里的 |
| `tracer` | `None` | 托管 Run 的 Span 记录器 |
| `titles` / `title_model` | `True` / Agent 模型 | 在后台生成对话标题 |
| `followups` | `False` | 告诉每个对话的 Agent：回答末尾可以附上几个问题，用户点一下就发出（见下文） |
| `settings_dir` | `None` | 一个目录，其中的 `config.json` 保存“设置 → 模型”配置的模型；Agent 构建时不给模型，也不接受 `title_model`（见[模型在设置里配](#模型在设置里配)） |
| `transcribe` | `None` | [语音输入](#语音输入)用的语音转文字（实验性） |
| `suspend_after` | `None` | 审批卡片超过指定秒数无人回答时暂停运行：保留 checkpoint、释放槽位，回答卡片后续跑 |
| `question_channel` | `None` | 构造 `ask_human` 工具时用的那个 `HumanChannel`；它的提问会以卡片形式出现在对话里（见[来自 Agent 的提问](web-ui.md#来自-agent-的提问)） |
| `elicitations` | `None` | 你的 MCP 服务器拿到 `ask` 的那个 `Elicitations`；它们在调用中途问用户的问题会以卡片形式出现在对话里（见[下文](#来自-mcp-服务器的提问)） |
| `max_background_runs` | `8` | 并发托管 Run；达到上限后，新请求返回 429 |
| `scheduler_poll` | `1.0` | 检查到期[定时任务](#定时任务)的间隔秒数 |
| `wire_subagents` | `True` | 让保持默认执行模式的 `Subagents` Plugin 的任务由服务端托管（见[后台子 Agent](web-ui.md#后台子-agent)）；`False` 时所有 Plugin 保持原样 |
| `workspaces` | `None` | 一个 `WorkspaceSwitch`：每个对话自选目录和权限模式（见[下文](#每个对话的目录和权限模式)） |
| `ui` | `True` | 设为 `False` 时只提供 API；传入 `ChatUI` 可定制内置页面（见下文） |
| `cors_origins` | `None` | 允许跨域访问的浏览器 Origin；不设置时不发送 CORS 响应头 |
| `token` / `auth` | `None` | 使用 Bearer token 保护业务 API，或传入自定义 FastAPI 依赖（见[认证](web-security.md#认证)） |
| `desktop` | `None` | [在 Finder 中显示 / 用编辑器打开](web-files.md#文件与转到文件)，作用于服务端所在的机器：`None` 时应用既没有 `token` 也没有 `auth`（本机 loopback 上的个人应用）才提供，`False` 一律不提供。`True` 与 `token` 或 `auth` 同时传入会被拒绝 |
| `lifespan` | `None` | 你自己资源的生命周期，写法同 `FastAPI(lifespan=...)`（见下文） |
| `run_deps` | `None` | 用页面上下文和请求中的身份，为每次运行构造 `RunContext.deps`（见[运行依赖](#运行依赖)） |
| `title` | `"lovia"` | 页面标题，也是 API 报告的标题 |
| `config_runtime` | `None` | 内部参数：“设置”页的配置接口，由 `default_app()` 传入。不要设置它；需要由“设置”页配置的应用，调用 [`default_app()`](#三个入口) |

`create_app` 自己占用了应用的 FastAPI `lifespan`，用来启停调度器、收尾仍在运行的 Run。
工具要用的资源（数据库连接池、HTTP 客户端）想随应用一起打开和关闭，就把你自己的
lifespan 传给 `lifespan=`。它包在 lovia 的外层：资源在第一个 Run 之前就绪，并且等运行中的
Run 都收尾之后才关闭。你 yield 的 state 会照常出现在 `request.state` 上。

```python
from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app):
    await db.connect()
    yield
    await db.close()

app = create_app(agent, lifespan=lifespan)
```

`ChatUI` 的选项（用于 `ui=ChatUI(...)`）：

| 选项 | 默认值 | 说明 |
| --- | --- | --- |
| `welcome_title` / `welcome_description` | lovia 默认文案（随用户语言） | 欢迎区（空白聊天页）的文案；说明可以是若干短句组成的列表。在这里设的值是一个字符串，所有语言下都显示它；要按语言给文案，就不设这两项，改设 `messages[lang]["welcome.title"]` / `["welcome.description"]`（见[文案与语言](web-customizing.md#文案与语言)） |
| `welcome_examples` | `()` | 欢迎区上的示例问题；点击后填入输入框，但不会自动发送 |
| `login_url` | `None` | 使用 `auth=` 时未登录用户的跳转地址（见[认证](web-security.md#认证)） |
| `assets` | `None` | 你的 UI 目录：`index.html` 覆盖模板、样式表、图片、脚本（见[定制页面](web-customizing.md)） |
| `scripts` | `()` | 页面启动前导入的 JS 模块，例如组件渲染器（见[扩展脚本](web-extensions.md#扩展脚本)） |
| `styles` | `()` | 在内置样式表之后加载的样式表 |
| `logo` / `favicon` | `None` | 替换侧栏标题的图片 / 标签页图标（设了 `favicon`，标题旁 lovia 的图标也不再显示） |
| `messages` | `{}` | 按语言提供的界面文案：覆盖内置文案、新增语言、给自己模板里的元素用（见[文案与语言](web-customizing.md#文案与语言)） |
| `default_lang` | `None` | 用户还没在设置里选过语言时使用的语言；`None` 表示跟随浏览器 |

```python
from lovia.web import ChatUI, create_app

app = create_app(
    agent,
    title="Acme",
    ui=ChatUI(welcome_title="问问 Acme", welcome_examples=["总结今天的工单"]),
)
```

Transcript、聊天元数据和 Run 检查点共用同一个 SQLite 文件，并以 **WAL 模式**打开，
使界面的读取不必排在检查点写入之后。已有的数据库会在首次打开时完成迁移。
`<name>.db-wal` 和 `<name>.db-shm` 两个伴随文件只在有连接打开时存在，最后一个连接
关闭时会把 WAL 折回主库 —— 因此从运行中的服务器复制需要三个文件都带上，而已停止的
服务器仍然只留下一个文件。若文件系统不支持共享内存（部分网络挂载），SQLite 会拒绝
WAL 并记录一条警告，同时保留原有的 journal 模式；也可以直接传
`store=ChatStore.sqlite(path, wal=False)` 显式关闭。

端点契约与 `ChatStore` 接口见 [HTTP API](http-api.md)。

### 自定义 Agent 的提问

自定义 Agent 需要把同一个 `HumanChannel` 同时交给 Tool 和 Web 应用：

```python
from lovia import Agent
from lovia.tools import HumanChannel, ask_human
from lovia.web import create_app, serve

channel = HumanChannel()
agent = Agent(name="bot", model="<model>", tools=[ask_human(channel)])
serve(create_app(agent, question_channel=channel, suspend_after=60))
```

卡片的表现见[来自 Agent 的提问](web-ui.md#来自-agent-的提问)。

### 来自 MCP 服务器的提问

MCP 服务器可以在工具调用中途[向用户提问](mcp.md#向用户提问的服务器)。把同一个 `Elicitations`
的 `ask` 交给服务器，把它本身交给应用：

```python
from lovia import Agent
from lovia.plugins.mcp import MCP, MCPServerStdio
from lovia.web import Elicitations, create_app, serve

desk = Elicitations(timeout=600)
tests = MCPServerStdio(name="tests", command="tests-mcp", elicitation=desk.ask)
agent = Agent(name="bot", model="<model>", plugins=[MCP(tests)])
serve(create_app(agent, elicitations=desk))
```

`timeout` 是一个请求等多少秒，到时就告诉服务器 `cancel`；默认 `None`，一直等到它的工具调用结束。
这里没有暂停，也不保存任何东西：没人回答的请求，时间到了或运行结束了，就结束了。
卡片的表现见[来自 MCP 服务器的提问](web-ui.md#来自-mcp-服务器的提问)。

## 每个对话的目录和权限模式

传入 `WorkspaceSwitch` 后，每个对话在自己的目录里、按自己的权限模式工作：页面列出可选的目录，并在输入框里显示模式切换按钮；
每次运行都按对话的目录和模式重建 Agent 的工作区。

```python
from lovia.web import WorkspaceSwitch, create_app

app = create_app(agent, workspaces=WorkspaceSwitch())  # 任意目录，三种模式都可选
app = create_app(agent, workspaces=WorkspaceSwitch(roots=["/srv/repos"]))  # 只能是这些目录之下
app = create_app(agent, workspaces=WorkspaceSwitch(roots=None))  # 只用 Agent 自己的目录，只切模式
app = create_app(
    agent,
    workspaces=WorkspaceSwitch(modes=("readonly", "coding"), default_mode="coding"),
)  # 不提供“完全权限”
```

- `roots` 是对话可以工作的目录：`"any"`（默认）、一个列表（这些目录及其子目录），或 `None`（只有 Agent 自己的目录）。
  Agent 自己的目录始终允许。
- `modes` 是对话可选的模式，默认三种都有，必须包含 `"readonly"`。不希望使用者自己关掉审批时，去掉 `"trusted"`。对话保存的模式不在其中时，按它下方最宽的可用模式运行——
  只收紧，不放宽。
- `default_mode` 是页面给新对话预选的模式。从未选过模式的对话沿用 Agent 自带的 policy（自定义规则原样保留），只是换到对话的目录。
- `build(agent, root, mode)` 返回某个 Agent 的对话在某个目录和模式下的 `LocalWorkspace`。默认用 `Workspace.local` 的预设，沿用 Agent 工作区的
  `env`、`limits`、`executor`、`inherit_env` 和 shell 超时，但不带自定义 policy 的规则；要在切换后保留它们，就传入 `build`。
  `agent` 用来区分各个 Agent 自己的规则。
- `agent_for(agent, root)` 返回在 `root` 里工作时的 Agent，负责项目相关的其余部分，比如读该目录的 `AGENTS.md`
  作为指令、加载它的技能。每次运行都调用，在设置工作区之前（它设置的工作区会被替换），不做缓存。子代理任务的
  运行也会经过它，用的是子代理自己的名字：自克隆（不带目录的 `Subagents()`）是去掉 `Subagents`、`Memory`、`Scheduling` 插件的注册 Agent（子任务不安排定时运行，它的对话也不是用户记忆），名字是
  `<name>-sub`，所以按 `agent.name` 分支的钩子要单独为它做决定。
- `general` 是不属于任何项目的对话用的通用目录：始终在列表里、始终允许，第一次用到时才创建。`lovia web` 用的是
  `~/.lovia/workspace`。
- `remotes` 让对话可以在[另一台机器](workspace.md#远程工作区)上工作，和 `roots` 对应：`None`（默认）表示不行；
  一个"名字 → `RemoteHost`"的映射表示只能用这几台；`"any"` 表示服务端账号能连到的任何 SSH 主机和运行中的容器。

```python
from lovia.workspace import RemoteHost

app = create_app(agent, workspaces=WorkspaceSwitch(remotes={"box": RemoteHost.ssh("box")}))
```

远程对话的 `workspace_root` 写成 URL 的样子：声明过的主机是 `remote://box/srv/project`，`"any"` 之下是
`ssh://box/srv/project`、`docker://dev@api/app` 或 `docker+ssh://box/dev@api/app`（`box` 的 Docker 上的这个容器）。
各处都用这个字符串指代它：侧栏按它分组，
记住的授权也挂在它下面。它按对话模式对应的 policy 运行，在主机那一端执行。`agent_for` 拿到的是本机上的一个目录，
所以远程对话不调用它，而是调用 `agent_for_remote(agent, ref)`，`ref` 带有位置的 `host_name` 和 `root`；
如果你提供的 Agent 本身已经带着某个本地项目的指令或技能，就在这里去掉。`lovia web` 是这样做的，并换上主机上的
`AGENTS.md`：钩子本身什么都不读，只把 `instructions` 设成一个异步函数，由它在本次运行第一次渲染提示词时经
`ctx.workspace` 在主机上查找并读取（和本机对话在那里会加载的是[同一批文件](web-ui.md#项目指令)）。
文件面板读的也是主机上的文件：页面在同一条连接上另开一个只读 session；对话的附件则在每次运行前和每条消息发出时复制到主机上——不在根目录里，而是在一个只有该账号能进入的临时目录。
主机连不上时返回 502 `workspace_unreachable`，带附件的消息不会被去掉附件发出去。
工作区带有 shell `executor` 的 Agent 则完全不能开远程对话（409 `workspace_not_allowed`）：沙箱留在本机，
命令到了主机上就不受它约束了。把远程位置加进
列表（`POST /api/workspaces`）时会到主机上确认目录存在；直接在其中开对话则不会，目录不在的话会体现为运行的第一个错误。

`"any"` 等于服务端账号的全部触及范围（它的 SSH 密钥、它的 Docker），所以只适合只有所有者能用的服务。
`lovia web` 在对话可以选目录的地方都启用它，不看绑定地址：持有 token、能在这里跑 shell 的人本来就能执行
`ssh`。`--lock-workspace` 和 `--no-workspace` 会关闭它。

对话的目录在创建时确定（第一条消息的 `workspace_root`，不带则用 Agent 自己的目录），之后不再改变；每次运行前都按 `roots`
校验，服务端不再允许的目录会被拒绝（409 `workspace_not_allowed`），不会被换掉。文件面板和从它添加的工作区文件附件都在对话的目录里
（还没发送的草稿用 `?root=` 指明自己的目录）；上传的附件跟着对话存，和聊天记录放在一起。

对话的模式立即生效：进行中的运行从下一次工具调用起按新模式判定，对话的子任务也一起切换。运行开始时拿到的工具不变，
所以从只读开始的运行要到下次运行才有文件编辑和 shell；`build`
钩子按模式返回的配置不止策略不同时，也要到下次运行才生效。运行创建的子任务、派生对话和定时任务，都在这次运行的目录里、
按它当前的模式工作。不传 `workspaces=`（默认）时，所有对话都使用各自 Agent 的工作区；保存在其他目录的对话（之前的服务端启用过切换，或 Agent 的根目录换过）会被拒绝（`workspace_not_allowed`），不会在这里运行。早于目录绑定的旧对话返回
`workspace_root: null`。对话可以在其他目录工作时（`roots` 不为 `None`），在用 `POST /api/sessions/associate`
关联之前，给它发消息会被拒绝（409 `workspace_unassociated`），页面会先让用户选目录；没有客户端的运行（定时任务、子任务报告）
以及目录固定的服务端，仍在 Agent 自己的目录里运行它。请求和会话里的
`workspace_root`、`workspace_mode` 以及 `/api/workspaces` 列表见 [HTTP API](http-api.md)。

## 附件

在用 `create_app` 构建的应用里——比如多用户应用：

- **存放位置跟着 `ChatStore` 走**：在它的数据库旁边的 `attachments/` 里。每个用户一个 store，附件就按用户
  隔离；删掉用户目录，附件一起删掉。要放到别处，用 `ChatStore(..., attachments_dir=...)`。
- **接口**：`POST /api/sessions/{id}/attachments` 和 `GET /api/sessions/{id}/attachments/{name}`
  （见 [HTTP API](http-api.md)）。新对话由页面在第一次上传前生成 32 位十六进制 id，发送时沿用它；页面只看得到
  文件名。
- **给 Agent 传工作区配置，不要传绑定好的 session。**`LocalWorkspace` 或 `RemoteWorkspace` 接收任意文件；
  绑定了你自己打开的 session 的 Agent 不接收上传，因为那一个 session 被所有对话共用。没有工作区的 Agent
  在模型能看图时接收图片并直接发给模型——`/api/agents` 会报告 `vision`，`"vendor:model"` 字符串也会先解析
  再判断。
- **每次运行都会加上附件目录的两条规则**——能读、不能写。你设的 `denied_paths`
  优先：如果它屏蔽了数据目录，工具就读不到附件（图片仍会直接发给模型）。自定义的工作区后端没有可加入规则的策略。
- **限制是整个进程共用的**（`LOVIA_MAX_UPLOAD_MB`、`LOVIA_UPLOAD_ALLOWED_EXT`），同一个服务器暂时没法按用户分别设置。

用户看到的是什么，见[文件与改动](web-files.md#附件)。

## 追问建议

```python
create_app(agent, followups=True)
```

每个对话的 Agent 会在指令末尾多收到一小段说明：回答结束时可以附上至多三个用户接下来可能问的问题，
写成指向 `#ask` 的 Markdown 链接：

```markdown
- [这个接口怎么加鉴权？](#ask)
```

页面把回答里的这种链接画成按钮，点一下就把链接文字作为用户的下一条消息发出，和手打的一样
（运行中则送进这次运行）。只由这种链接组成的列表（项之间空不空行都一样）画成一排按钮。其中一个明显是最好的
下一步时，模型会把它链接到 `#ask!`——`- [跑一下测试](#ask!)`——页面把这个按钮画得突出一级：描边更深，前面带一个箭头
（标了多个也只突出第一个）；在别处它仍是普通链接。链接就是回答的一部分，历史、复制和导出都原样保留；不会多调用一次模型。
子任务对话里的 Agent 不会收到这段说明：它的回答是交给父对话的报告。`create_app()` 默认关闭；
`lovia web` CLI 默认开启，可在设置 → 助手里关闭，下一条消息起生效。

想要别的建议方式？保持 `followups` 关闭，在 Agent 自己的 `instructions` 里写明何时输出
`[问题](#ask)` 链接即可，页面同样会把它们当作可点击的问题。

## 语音输入

!!! note "实验性"

    下面的路由和 Python 名字还可能调整（见[稳定性](stability.md#不作承诺)）。它在内置
    页面里的样子见[使用 lovia web](web-ui.md#语音输入)。

`transcribe` 把一段录音转成文字。客户端把音频文件发到
[`POST /api/transcribe`](http-api.md#端点)（页面发 WAV；聊天桥接可以直接发 OGG、MP3 或 M4A），
再把返回的文字放进输入框；服务端不保存录音，转写服务的密钥也不会到浏览器。默认关闭：录音会上传给第三方并产生费用。

```python
from lovia.web import create_app
from lovia.web.transcribe import openai_transcriber

create_app(agent, transcribe=openai_transcriber(
    base_url="https://api.openai.com/v1",
    api_key=os.environ["OPENAI_API_KEY"],
    model="gpt-transcribe",
    language="zh",  # 可选；不填则由模型自动识别
))
```

`openai_transcriber` 适用于任何提供 OpenAI 兼容 `/audio/transcriptions` 的服务，也适用于
在别的路径上接收同样上传的服务：把 `base_url` 写成完整的接口地址
（`https://api.deepseek.com/v1/tools/asr`），服务不分模型时省略 `model`。
一句话里混说多种语言时请填 `language`：不填的话，有些 Whisper 模型会把内容翻译掉，
而不是照原样转写。

接别的引擎时传入自己的函数。它收到一个 `TranscriptionRequest`（`audio` 是文件字节，`media_type` 是它的类型，
页面发来的是 `audio/wav`），
返回文字；抛出异常表示这段录音失败，客户端收到 502 `transcription_failed` 和你的报错。

```python
from lovia.web.transcribe import TranscriptionRequest

async def my_engine(request: TranscriptionRequest) -> str:
    return await recognise(request.audio)

create_app(agent, transcribe=my_engine)
```

`default_app` 没有 `transcribe` 参数：`lovia web` 读取 `config.json` 的 `voice` 段
（`connection` 填某个模型的 id，沿用它的地址和密钥；或者填 `base_url` 和 `api_key`；
另有 `model` 和 `language`）。

反向代理要放行这段录音：五分钟的语音约 10 MB，而 nginx 默认只收 1 MB，需要调大
`client_max_body_size`。

## 运行依赖

工具常常需要知道是谁在提问，以及用户在页面上选了什么——比如输入框旁下拉框里选的知识库。
`create_app(run_deps=fn)` 用这两样东西为每次运行构造
[`RunContext.deps`](agents.md#注入应用依赖)：

```python
from dataclasses import dataclass

from fastapi import HTTPException, Request
from lovia import RunContext, tool
from lovia.web import RunTrigger, create_app


async def auth(request: Request) -> None:
    request.state.user = await users.from_session_cookie(request)  # 你的身份体系


@dataclass
class Deps:
    user: str
    kb: str


def run_deps(trigger: RunTrigger) -> Deps:
    user = trigger.request.state.user if trigger.request else "scheduler"
    kb = trigger.client_context.get("kb", "docs")
    if kb not in KNOWLEDGE_BASES:
        raise HTTPException(400, f"unknown knowledge base {kb!r}")
    return Deps(user=user, kb=kb)


@tool
async def search(ctx: RunContext[Deps], query: str) -> str:
    """在用户的知识库里搜索。"""
    return await KNOWLEDGE_BASES[ctx.deps.kb].search(query, user=ctx.deps.user)


app = create_app(agent, auth=auth, run_deps=run_deps)
```

页面这一侧由扩展脚本通过 `lovia.provideContext(key, fn)` 提供；每次发送消息（或新建定时任务）
时都会读取一次 `fn()`：

```js
const kb = document.getElementById('acme-kb'); // composer_actions block 里的 <select>
window.lovia.provideContext('kb', () => kb.value);
```

`run_deps` 每次运行调用一次，可以是同步或异步函数，返回值就是这次运行的 `ctx.deps`，自动
续跑的每一段共用它。它在写入这次运行的任何数据之前执行，所以抛出 `HTTPException` 会拒绝这次运行，
且不留下任何痕迹：聊天消息会收到这个错误，不会新建对话，中断的运行仍可恢复；定时任务的这次触发
记为一次失败的运行，然后按计划等下一次。请让它尽快返回：每条消息都要等它返回后才开始运行。
`trigger` 包含：

| 字段 | 说明 |
| --- | --- |
| `client_context` | 页面提供的上下文（`provideContext` 的各个 key）：UI 状态。**它由浏览器控制，绝不要据此判断身份或权限。** 注意不是 `request.client`，后者是客户端的网络地址 |
| `request` | 发起这次运行的请求，`auth=` 已经执行过：身份在这里（`request.state`）。没有人发起的运行为 `None` |
| `source` | 运行的来源：`user`（一条消息，或重连时恢复的运行）、`schedule:<id>`、`subagent:<session>`（fork 的是 `subagent:<session>:fork`）、`subagent-report:<task>`、`subagent-message:<task>`（运行中任务的消息） |
| `resumed` | 是否是重连时从 checkpoint 恢复的运行 |
| `session_id`、`agent` | 所属对话，以及即将运行的 agent |

每次运行都有客户端上下文，包括没有人发起的那些：

- **重启后恢复。** checkpoint 不保存上下文，所以服务端把这次运行的 `client_context` 存在它的
  checkpoint 指针旁边，运行结束时清掉；恢复时取回它，`request` 是重连的那个请求。
- **定时任务。** 定时任务相当于一条延后发送的消息：在定时任务对话框里创建的，保存创建那一刻
  页面的上下文；agent 用 `schedule_run` 创建的，保存它所在运行的上下文。每次触发都用它，
  `request=None`。
- **子 agent 任务及其汇报**使用所属对话最近一次的上下文，`request=None`。

客户端上下文编码成 JSON 后上限 64 KB。不设置 `run_deps` 时，运行没有 deps（和 core 的
`Runner` 一样）；如果请求带了客户端上下文，服务端会记一条警告日志。

## 托管 Run 生命周期

聊天 Run（流式或阻塞式）都由服务端后台任务托管。SSE 连接断开后，Run 仍会继续执行，客户端
可以稍后重连；阻塞式 `/api/chat` 的客户端断开后，Run 同样会执行完毕并写入聊天。

- **用户取消**：把已完成 Turn 写入 Session，移除悬空 Tool 调用并清理 Checkpoint。
- **服务端关闭**：协作式取消 Run，但保留 Checkpoint，以便部署后重新连接并恢复。
- **容量**：由 `max_background_runs` 限制；满载时新请求返回 HTTP 429。
- **阻塞式 `/api/chat`**：等待 Run 结束并返回结果（[详见](http-api.md#阻塞式-turn)）。
  由于没有客户端可询问，需要审批的 Tool 调用交给 Agent 的 `approval_handler`，否则拒绝。

正在运行的 Run、审批状态和 SSE 订阅都保存在进程内，因此只能使用一个 Worker。SQLite 数据
可以跨重启保留，但持久化存储无法让这些进程内状态支持多 Worker。

## 定时任务

Web 包会持久化定时任务，支持三种触发方式：

| 触发器 | 值 |
| --- | --- |
| `at` | ISO-8601 时间戳或 Unix 时间戳 |
| `every` | 秒数间隔 |
| `cron` | 五段式 Cron 表达式，按服务器本地时间匹配；`lovia[web]` 已包含 `croniter` |

`Scheduling(store)` 提供需要审批的 `schedule_run` 工具。模型可以建议创建定时任务，
但只有用户批准工具调用后才会保存。`continue_session=True` 会把结果追加到同一对话；
如果该对话正有 Run 在执行，定时指令会直接注入当前 Run；删除该对话时，定时任务也会一并删除。设置
`continue_session=False` 后，每次触发都会创建新的 Session；如果上一次定时 Run 尚未结束，
本次触发会直接跳过，不会排队，并在任务的运行历史里留下一条 `skipped` 记录。这样新建的对话会链接回
它的定时任务（`origin.kind == "schedule"`，`origin.schedule_id`）。服务停机期间错过多个触发时刻时，
恢复后只补发一次。

定时任务可以有 `name`（工具也接受这个参数；没有名称时，界面显示指令的第一行）。通过 HTTP 创建的任务
可以指定新对话的工作位置：`workspace_root` 和 `workspace_mode`，校验规则与新建对话相同；
`schedule_run` 沿用发起调用的对话的设置。`POST /api/schedules/preview` 在保存前返回触发器接下来的
三次触发时间，以及服务器的 UTC 偏移，因为 cron 按服务器时钟匹配。

重复任务可以设置自然语言停止条件 `until`，例如“每分钟检查日志，直到出现 ready”。
每次运行完成任务后，模型都会收到检查该条件的指令；如果条件满足，它会调用
`cancel_schedule` 停用任务。这段检查指令只给模型看：对话界面、导出和 API 返回的消息里，只显示用户自己写的指令。使用 `until` 时还必须设置以下至少一项硬性上限，以免模型
没有识别出条件已经满足：

- `max_fires`：最多触发指定次数；
- `expires_at`：到期后不再触发。

插件还提供无需审批的 `list_schedules` 和 `cancel_schedule`。取消只会停用任务，不会删除记录。
停止条件通常由无人值守的定时运行自行处理，而这类运行中的
审批请求只会让运行暂停、直到有人回答，因此 `cancel_schedule` 不能依赖审批。

如果工作要立即开始、但放在单独的对话里，插件还提供 `start_session(instruction, title=None, workspace=None)`。
它新建一个顶层对话，立即用当前对话的 agent 执行 `instruction`，沿用发起调用的那次 Run 的上下文，
并返回 `{session_id, title, status}`。新对话会链接回发起它的对话（`origin.kind == "spawn"`），
但不归属于它：删除任一对话都不影响另一个，新对话的回答也不会回报给原对话。这个工具无需审批，
因为新对话立即可见，且受 `max_background_runs` 限制；达到上限时调用失败，不会留下空对话。

`workspace` 是本机某个目录的绝对路径：新对话在那里工作，而不是在当前对话的目录里，权限模式不变。
比如 agent 刚建好的 git worktree，或另一个项目。它需要
[`workspaces=`](#每个对话的目录和权限模式)，并且目录在允许范围内；远程位置、相对路径、
任务对话里的调用都会被拒绝。这种调用会先问一次，可以选“本对话内总是允许”，因为对话的文件工具
写自己的目录不需要询问；本机上 shell 本来就不询问的模式（完全访问）除外，它已经能到那个目录。
在其他主机或容器里工作的对话总是会问。

## 自省

`Introspection()` 给 agent 一组只读工具，用来回答关于它所在应用本身的问题，这样它不必去翻
lovia 的数据库：

| 工具 | 返回 |
| --- | --- |
| `list_workspaces()` | 页面上的工作区列表，带每个工作区的对话数（不含子任务和已归档的），并标出本对话所在的那个 |
| `list_chats(query="", workspace=None, archived=False, limit=20)` | 对话列表，置顶的在前，其余按最近活动排序：id、标题、工作区、最后活动时间。给了 `query` 时先列标题命中的对话，再列对话内容里提到它的，后者附一段所说的内容。`workspace` 可以是路径，也可以是列表里的名称 |
| `read_chat(chat_id, last=20, skip=0)` | 一个对话里保存下来的用户和助手文字：不含工具调用和结果，去掉定时任务附加的停止检查；还没结束的一轮（正在运行、等待审批、因重启中断）读到它进行到的地方；单条和总量都有上限，`skip` 向前翻页 |
| `lovia_status()` | 版本；本对话的工作区、模式和模型；在 `default_app` 下还有已配置的模型和本对话的模型设置；有设置页 → MCP 时，还有每个服务器在本对话中的开关状态、任一对话或设置页测试最近一次连接的结果（从不包含服务器自己的报错文字），以及项目 `.mcp.json` 里没有启动的服务器和原因（等待用户确认、已关闭、无法使用） |

`lovia web` 的助手默认带着它（后台子 Agent 不带）。自己的应用用
`Agent(..., plugins=[Introspection()])` 加上即可；它从 Run 上读取所在的应用，所以不需要参数。
这些工具能看到应用存储里的所有对话：只在这些对话都属于同一个人时才加。

## 目标

页面上的 [`/goal`](web-ui.md#目标) 靠的是 `Goal()`：一个 `update_goal(objective, status)` 工具，
一个把目标读回来的 `get_goal()`，加一个[输出护栏](guardrails.md#把-run-送回去)。记下的目标还是
`active` 时，护栏把答案送回去
（`complete`、`blocked`、`cancelled` 都算了结）。`waiting` 表示在等后台工作：对话的工作区里有后台命令
在跑，或有 detached 模式的 [`Subagents`](multi-agent.md) 子 Agent 在跑（它们结束时都会唤醒对话），
答案就算数，直到下一条消息或通知到来；两者都没有在跑时，按 `active` 处理。

```python
from lovia.web import Goal

agent = Agent(name="coder", model="<model>", plugins=[Goal()],
              output_continue_limit=15)
```

- **它不保存状态。** 目标就是 transcript 里最新一次成功的 `update_goal` 调用，所以 Session 的历史
  在，它就在；对话的分支也带着它。
- **调大 `output_continue_limit`。** 默认每次 Run 只允许三轮；`lovia web` 给助手的是 15。轮次用完时
  答案算通过（这个护栏不会让 Run 失败），下一次 Run 仍然受目标约束。
- **只约束用户发起的 Run，也只有它能改目标**：最新一条指令的 origin 是 `user` 才算，`agent`
  （fork 的任务）和 `scheduler` 不算；这样的 Run 仍然可以读目标。报告（`subagent`、进程退出）
  不影响判断。
- **是否完成由模型判断。** 想用自己的裁判，或者靠运行什么来检查，就自己写护栏：
  [做到目标达成为止](guardrails.md#常见写法)。

`lovia web` 的助手默认带着它（后台子 Agent 不带）；Agent 带着它，页面就提供 `/goal`
（`AgentInfo.goal`）。

## 延伸阅读

- [搭建你自己的 harness](web-tutorial.md)：从头到尾的教程
- [定制页面](web-customizing.md)和[扩展页面](web-extensions.md)：聊天页面
- [认证与安全](web-security.md)：交给别人用之前
- [使用 lovia web](web-ui.md)：内置浏览器体验
- [设置与 CLI](web-settings.md)：设置页和命令行选项
- [HTTP API](http-api.md)：端点、SSE 格式和 `ChatStore`
- [工具审批](tools.md#工具审批)：服务端审批流程
