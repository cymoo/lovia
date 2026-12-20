# 编写扩展

扩展给 `lovia web` 加东西：侧栏里的页面、给助手的工具，或接入一个聊天应用。这一页从一个空目录讲到一个可以交给别人安装的包。安装、更新和卸载见[设置与 CLI → 扩展](web-settings.md#扩展)。

助手也知道这些：`lovia web` 随包给它一个技能 `write-lovia-extension`（见[技能](web-settings.md#skills)），内容是同一套流程，从安装的 lovia 里读取。让它写一个扩展，它会写出项目、跑测试，再把目录或 wheel 交给你安装。

## 扩展是什么

一个 Python 包，在 entry point 组 `lovia.web.extensions` 里登记一个入口。`lovia web` 每次启动时导入它，用一个 `ExtensionContext` 调用它的函数；函数返回的 `Extension` 说明要加什么。没有别的新东西要学：页面用 [`window.lovia`](web-extensions.md)，工具是用 `Agent.clone()` 加上的 [`@tool`](tools.md)，数据走 [HTTP API](http-api.md)。

- **它以 lovia 自己的身份运行**，在 lovia 的进程里，能碰到 lovia 能碰到的文件、key 和聊天记录。没有沙箱：装它的人就是信任它。
- **启动时加载。** 安装、更新、卸载都在下次启动时生效。
- **助手碰不到它。** 它的安装和数据在 `<home>/extensions/<id>/`，助手的工具既不能读也不能写那里。要改它，在它的源码项目里改。

小一点的办法也许就够了。自己搭的应用要加页面脚本，用 [`ChatUI(scripts=)`](web-extensions.md#扩展脚本)；任何 MCP 客户端都能用的工具，写成 [MCP 服务器](mcp.md)，在设置里添加即可，不用往 lovia 的进程里放代码。

## 新建项目

```bash
lovia web init-extension notes          # 写到 notes/，id 就是目录名
lovia web init-extension . --id notes   # 或写进当前这个空目录
```

它生成一个独立的项目，只需要装着 `lovia[web]` 的环境：一个工具（`notes_add_note`）、一个路由（`/ext/notes/notes`）和侧栏里的一个页面（`view.js`、`view.css`），笔记用 SQLite 存在 `ctx.data` 里；一个在真实 `lovia web` 上、用脚本模型运行它的测试（见[测试扩展](#测试扩展)）；给页面的 `window.lovia` 提供类型的 `lovia.d.ts`；以及讲测试、预览和交付的 README。最后打印用当前这个 Python 跑测试的命令——也就是装着 lovia 的那个；用 `uv tool` 或 pipx 装的 lovia，往往和终端里的 `python` 不在同一个环境。

```text
notes/
├── pyproject.toml      包 lovia-notes、它的入口和 host extra
├── README.md
├── lovia.d.ts
├── src/lovia_notes/
│   ├── __init__.py
│   └── static/view.js, view.css
└── tests/test_extension.py
```

id 由小写字母和数字组成，单词之间用单个 `-` 连接，不以 `lovia` 开头：包名是 `lovia-<id>`，模块名是 `lovia_<id>`，工具、URL、视图和 CSS 类名都带上这个 id（id 以数字开头时，类名前面加 `ext-`）。目录里已有任何东西时拒绝生成。升级 lovia 后，`lovia web init-ui notes --types` 刷新 `lovia.d.ts`。

[`examples/extensions/reading-list`](https://github.com/cymoo/lovia/tree/main/examples/extensions/reading-list) 是另一个完整的例子：助手用工具保存链接，一个页面列出它们。

## 入口函数

entry point 的名字就是扩展的 id，它指向那个函数：

```toml
[project.entry-points."lovia.web.extensions"]
notes = "lovia_notes:extension"
```

```python
from lovia.web.extensions import Extension, ExtensionContext


def extension(ctx: ExtensionContext) -> Extension:
    return Extension()  # 字段都可选
```

一个包只有一个这样的入口。**这个函数可能被调用不止一次：**`lovia web` 每次启动都调用它；用 `--reload` 时，第一个进程先调用一次来检查应用，之后每次重启再调用一次。函数只构造 `Extension`，别的都不做——不打开连接、不启动任务、不迁移数据。持续运行的工作（外部连接、轮询、读 [`ctx.events()`](#跟随服务上的事件) 的任务）和启动时做一次的工作（数据迁移）都放进 `lifespan`：只有真正提供服务的进程会进入它，在第一次运行之前进入，最后一次运行结束之后退出。

## `Extension`

| 字段 | 加的是什么 |
| --- | --- |
| `static`、`scripts` | 在 `/ext/<id>/static/` 提供的目录，以及页面要加载的其中的 ES module——页面在这里调用 [`lovia.registerView`](web-extensions.md#视图)。以扩展自己的 id 注册的视图，会在设置 → 扩展里多一个**打开**，所以不常打开的页面（比如配置页）可以不在侧栏放链接（`nav`），或者用 `nav: { pinned: false }` 先待在侧栏的“更多”里 |
| `styles` | `static` 里的样式表，页面在 head 里链接，排在 lovia 自己的样式之后（多个扩展按 id 排序），视图不会先以无样式的样子出现 |
| `router` | 挂在 `/ext/<id>/` 的 FastAPI `APIRouter`，和 API 走同一道检查，被拒绝的请求不会读取请求体 |
| `lifespan` | 随服务运行（形状同 `FastAPI(lifespan=)`）：持续运行的东西，比如聊天应用的连接（见[聊天桥](#聊天桥)） |
| `customize` | 传入 agent、返回要服务的 agent，同 [`default_app(customize=)`](web-server.md#三个入口)：给助手加工具，后台子 Agent 也一样拿到；[`is_task_run()`](web-server.md#三个入口) 分辨任务的运行。启动时和每次在设置里保存后运行。做不到的改动会被拒绝，见[下文](#customize-能改什么) |
| `skills` | 包里的技能目录，扩展须是一个包目录而不是单个模块（`Path(__file__).parent / "skills"`，或者 `"skills"`，从包所在目录算起），每个目录下是 `<name>/SKILL.md` 子目录：成为助手的[技能](web-settings.md#skills)，排在所有其他目录之后 |
| `needs_setup` | `() -> bool`，给那些要用户先在扩展自己的页面里设置好（填 token、绑定账号）才能用的扩展：它返回 `True` 时，设置 → 扩展里那一行标着**需要设置**，**打开**变成**去设置**。每次读取列表时都在事件循环上调用，所以写成普通函数，直接从内存里回答。连接断开不算没设置好，在自己的页面里说明。lovia 1.5.0 起提供：在 [`host` extra](#声明需要的-lovia-版本) 里写明 |

页面用到的文件必须在 wheel 里：`scripts`、`styles` 里的每一项都得是 `static` 里的文件，`skills` 目录得在包里，否则扩展加载失败，那一行会写明是哪一项。源码里有、安装后却没有的文件，是构建时漏掉的 package data，去看 `pyproject.toml` 打包了哪些文件（脚手架列的是 `static/*` 和 `skills/**/*`）。

### `customize` 能改什么

`customize` 只往 agent 上加东西；lovia web 每个对话都要重建的部分不要动。每个扩展的 `customize` 拿到的是各自的列表，中途抛错不会留下半截修改；返回的 agent 遇到下面这些情况会被拒绝——那个扩展的一行写明原因，其余扩展照常：

- 替换了基础 `instructions`：它来自设置和项目的 `AGENTS.md`，要追加就用 `agent.with_instructions(fn)`；
- 替换、添加或移除了工作区插件；
- 添加、移除或替换了 `Skills` 插件：技能用 `skills` 字段提供；
- 两个工具或两个插件同名：给自己的加上扩展 id 作前缀。设置里的 MCP 服务器已经占用了插件名 `mcp`，自己的 `MCP(...)` 要传 `name=`；
- 替换了前面某个扩展设置的 `approval_handler`：一个 agent 只有一个。

### 自带的技能

扩展的技能放在它的安装目录里，助手的文件和 shell 工具读不到，所以对话的技能规则会告诉模型用 `read_skill_file` 读取这些技能的文件，要运行自带的脚本先用文件工具复制进工作区。只有工具大小上限以内的文本文件能这样复制，技能附带的文件请控制在这个范围内。

## `ExtensionContext`

| 成员 | 是什么 |
| --- | --- |
| `data` | 扩展自己的目录：更新时保留，卸载时删除。东西都放这里 |
| `api` | 已登录本服务 [HTTP API](http-api.md) 的 `httpx.AsyncClient`，走本机回环，能读流式响应；服务停止时关闭。只用于本服务：它带着本服务的凭据 |
| `model()` | 本服务配置的模型，见[下文](#扩展自己的模型调用) |
| `events()` | 服务上发生的事，见[下文](#跟随服务上的事件) |

之后才运行的代码（工具、路由、lifespan）在闭包里留住 `ctx`。

### 扩展自己的模型调用

扩展自己要调一次模型（翻译、摘要、分类）时，`ctx.model()` 给出生成对话标题用的模型（Settings → Models 里的辅助模型，没设就是对话模型）；`ctx.model("chat")` 给出助手用的模型。把它交给扩展自己的小 agent，侧栏里不会多出对话；和生成标题一样，这次调用不记到任何地方：

```python
async def summarize(text: str) -> str:
    agent = Agent(name="summary", instructions="One line.", model=ctx.model())
    return (await agent.run(text)).output
```

每次用时再调，不要在入口函数里调：在 Settings 里换了模型，不用重启就跟着换；还没配置模型时抛 `UserError`。

### 跟随服务上的事件

要对服务上发生的事做出反应（运行开始或结束，对话新建、改名或回退），在 `lifespan` 启动的任务里读 `ctx.events()`：[生命周期事件](http-api.md#生命周期事件)以 `(name, data)` 给出，断了会自己重连。断开期间发生的事不会补发，所以每次（重新）连上先给出 `("open", {})`，这时去读你要展示的数据；断开时给出 `("close", {})`。服务停止时结束：

```python
async def follow() -> None:
    async for name, data in ctx.events():
        if name == "open":
            await refresh()  # 不会补发：读一遍现状
        elif name == "run_finished":
            await announce(data["session_id"], data["status"])
```

## 页面

`scripts` 里的模块在聊天页面里运行，通过 `window.lovia` 使用页面——全部内容见[扩展页面](web-extensions.md)。扩展最常用的是：

- **视图**是替换聊天区域的一整页：`lovia.registerView('<id>', { title, nav, render })`。`nav` 在侧栏放一个链接（见[视图](web-extensions.md#视图)）。
- **`lovia.fetch(path)`** 调扩展自己的路由（`/ext/<id>/…`）和 API：它加上[路径前缀](web-security.md#部署在路径前缀下)，并把 `401` 交给页面的登录处理（token 输入框，或应用的 `login_url`）。裸的 `fetch('/api/…')` 也能用，只是在代理后面会缺前缀。浏览器自己加载的 URL（`<img src>`、链接）用 `lovia.url(path)` 加上前缀。
- **`lovia.on('lifecycle', …)`** 收服务的生命周期事件；收到 `event: 'open'` 时，重新读一遍视图要展示的数据（见[事件](web-extensions.md#事件)）。
- **外观**用 `--lv-` 设计 token 和[表单控件](web-extensions.md#表单控件)，视图就能跟着浅色、深色和设置 → 外观变化。
- **浮在页面上的元素**挂在 `document.body` 上，用 `position: fixed; z-index: var(--lv-z-float)`：在对话、视图和顶栏之上，在手机上的抽屉、对话框、菜单和提示之下。放进页面的某个区域里，这个变量就不起作用：那个区域有自己的层级。
- **浏览器存储**：`localStorage` 和 `sessionStorage` 的 key 以扩展的 id 加冒号开头（`notes:corner`）。以 `lovia-` 开头的 key 是页面自己的。

## 审批前先审一遍

要在[审批卡片](web-ui.md#审批)发出之前先审一遍，用 `customize` 给助手装上 `approval_handler`。它返回 `"allow"` 时这一次调用直接运行，返回 `"ask"` 时照常发卡片；它只批准，从不拒绝，也不记住授权：

```python
async def review(request: ApprovalRequired, run: RunContext[Any]) -> str:
    if request.call.name == "reports_preview":  # 你了解、没有副作用的工具
        return "allow"
    return "ask"


def extension(ctx: ExtensionContext) -> Extension:
    return Extension(customize=lambda agent: agent.clone(approval_handler=review))
```

用模型来审时，在闭包里留住入口函数拿到的 `ctx`，每次审核调用 `ctx.model()`（handler 拿到的 `RunContext` 没有 `model()`），交给一个不带工具的独立 Agent 判定。只给它看这次调用、提问的理由和用户自己说过的话，不给它看工具结果和助手的话：被注入的内容正是借这些替自己辩护。审核员写成 `async def`，限时 10 秒只对它成立；它只做判定、不要有副作用，网络调用自设超时。

## 聊天桥

让人在聊天应用（Telegram、微信、Slack……）里和助手对话的扩展，在 `lifespan` 或某个路由里接收那个应用的消息；其余的由 `lovia.web.bridge` 完成——每个对端一个对话，回答、审批和提问各送回一次，`/new` 和 `/stop`，文件。详见[聊天桥](web-bridges.md)。

## 对外的 HTTP

`ctx.api` 只用于本服务。调用其他服务时，建一个沿用 lovia 代理和 TLS 设置的 client：

```python
import httpx

from lovia import client_options


async def post(url: str, payload: dict) -> None:
    async with httpx.AsyncClient(timeout=15, **client_options()) as client:
        (await client.post(url, json=payload)).raise_for_status()
```

它设置了什么，见[网络](providers.md#网络超时代理tls)。

## 测试扩展

`lovia.web.testing.serve_extension()` 直接从扩展的项目目录（有 `pyproject.toml` 的那个）起一个真实的 `lovia web`，监听 `127.0.0.1`，背后是[脚本模型](testing.md)。不用安装，也不依赖 pytest：

```python
from pathlib import Path

from lovia.testing import ScriptedProvider, call, text
from lovia.web.testing import serve_extension

PROJECT = Path(__file__).parents[1]  # the directory with pyproject.toml


async def test_a_note_is_kept(tmp_path: Path) -> None:
    model = ScriptedProvider(
        [call("notes_add_note", {"text": "buy milk"}), text("Noted.")]
    )
    async with serve_extension(PROJECT, model=model, root=tmp_path) as web:
        res = await web.client.post("/api/chat", json={"message": "Note: buy milk"})
        assert res.json()["output"] == "Noted."
        notes = await web.client.get("/ext/notes/notes")
        assert notes.json() == ["buy milk"]
```

- **拿到什么。** `web.client` 是已登录这个服务的 `httpx.AsyncClient`：[HTTP API](http-api.md) 和扩展的 `/ext/<id>/` 都能调，流式响应也能读。`web.url` 是它的地址，给浏览器用；自己传 `token=`，页面就能用 `?token=` 登录。`web.workspace` 是助手工作的目录，`web.data` 是扩展的 `ctx.data`。
- **从源码加载。** 包从 `src/` 或 `pyproject.toml` 旁边导入；`pyproject.toml` 里要写明包名、版本和唯一的入口。如果会导入另一份同名的包（比如以前装过的），测试在执行它的任何代码之前就停下。命名空间包（没有 `__init__.py`）在别处还装有它的另一部分时也一样。
- **所有调用共用一个模型。** `model` 回答助手、选了别的模型的对话，以及 `ctx.model()`。对话不生成标题，脚本里每一轮都是对话的。不给 `model` 时，运行在第一次调用模型时失败：测页面和路由足够了。
- **独立的 home，离线。** 这个服务不读这台机器上 lovia 的任何东西：home、已安装的扩展、全局 skills、模型都不读，也不联网。助手的技能只有扩展自己的，没有 lovia 自带的 `write-lovia-extension`。扩展自己发出的外部请求由你替换。
- **重启。** `root`（默认是临时目录，结束时删除）放 home 和工作区；用同一个 `root` 再进入一次，服务就带着上次留下的东西重新启动。`prepare(data)` 在扩展的入口函数之前运行，用来放好它启动时要读的东西（比如账号）。
- **失败会抛出。** 扩展加载、挂载、定制助手或进入 lifespan 失败时，进入时就抛 `UserError`，写明是哪一步，原因串在后面。
- 一个进程同一时间只跑一个这样的服务：已有一个在跑时再进入一个，会抛 `UserError`。`unittest.IsolatedAsyncioTestCase` 和 pytest 一样能用。

[稳定性](#稳定性)覆盖的就是这些参数和字段；服务内部怎么搭起来的不在其中。

### 在浏览器里

要测页面，给服务一个 token，带着它打开 `web.url`；下面用 [Playwright](https://playwright.dev/python/) 的异步 API，写在同一个测试文件里：

```python
from playwright.async_api import async_playwright


async def test_the_page_lists_a_note(tmp_path: Path) -> None:
    model = ScriptedProvider(
        [call("notes_add_note", {"text": "buy milk"}), text("Noted.")]
    )
    async with serve_extension(PROJECT, model=model, root=tmp_path, token="t") as web:
        await web.client.post("/api/chat", json={"message": "Note: buy milk"})
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            page = await browser.new_page()
            await page.goto(f"{web.url}/?token=t&view=notes", wait_until="domcontentloaded")
            await page.get_by_text("buy milk", exact=True).wait_for()
            await browser.close()
```

`?token=` 让页面登录，`?view=<id>` 让页面一打开就是这个视图。等 `domcontentloaded`，再等你要找的元素——不要等 `networkidle`：页面一直开着事件流，网络永远不会空闲。Playwright 的同步 API 不能在异步测试里用。

## 从源码运行

```bash
lovia web --dev-extension ./notes --reload
```

直接从源码提供一个项目目录（有 `pyproject.toml` 的那个）里的扩展，配上你平时用的助手，方便亲手试。什么都不安装。

- **从源码加载。** 和[测试服务](#测试扩展)读法一样：包从 `src/` 或 `pyproject.toml` 旁边导入，包名、版本和唯一的入口写在那里。如果会导入另一份同名的包，启动在执行它的任何代码之前就停下。不安装它的依赖：缺哪个，它那一行会写明，并说怎样装进 lovia 所在的环境。
- **沿用你的设置，对话单独存。** 模型和 Settings 都是 home（`~/.lovia` 或 `--home`）里的：在 Settings 里保存，改的就是那份 `config.json`。对话、运行记录和定时任务存在 `<home>/dev-extensions/_chats/lovia.db`（`--db` 可以另指，但不能是 `<home>/lovia.db`，也不能是 `LOVIA_DB` 指的那个文件；不读 `LOVIA_DB`），所以不会打断已经在这个 home 上运行的 `lovia web`，它的定时任务也不会跑两遍；这里也看不到它的对话。`ctx.data` 是 `<home>/dev-extensions/<id>/`，不是同 id 的已安装扩展的数据；两个同 id 的项目共用这一份。
- **只有这一个扩展。** 不加载任何已安装的扩展，也不清理它们的任何东西。Settings → Extensions 只列出这个项目、它的版本，以及失败时的原因；不安装、不更新、不卸载，也没有「立即重启」。它照常监听自己的端口：平时那个占着默认端口时，加上 `--port`。它只监听本机回环地址：其他机器能访问到的 `--host`（或 `LOVIA_HOST`）会被拒绝。
- **`--reload` 会重启它**：项目里的 `.py` 文件或 `pyproject.toml` 一改就重启（`--reload-dir` 可以多监视几个目录），并重新读项目；重启会打断正在流式输出的回答，也会再调用一次入口函数（见[入口函数](#入口函数)）。JS 和 CSS 改了刷新页面即可。**它会执行保存在那里的任何改动：**能写这个目录的人，或在里面工作的助手，都能在 lovia 的进程里运行代码。
- 不能和 `--app`（或 `LOVIA_APP`）、`--no-extensions` 一起用。

## 打包交付

构建一个 wheel，把它或者项目目录装进**设置 → 扩展**（`lovia web` 所在机器上的路径）；发布到 PyPI 后可以按包名安装。装完重启 `lovia web`。

```bash
python -m pip wheel --no-deps -w dist .   # 或者：uv build
```

在保留安装或更新的结果之前，lovia 检查安装器暂存的内容：组里只有一个入口、id 合法，以及它运行在哪个 lovia 上（见下文）；不满足就拒绝并说明原因，什么都不保留。wheel 漏掉的页面文件或技能目录会让加载失败（见 [`Extension`](#extension)）：那个扩展的一行写明原因，服务的其余部分照常启动。

### 声明需要的 lovia 版本

扩展在一个名为 `host` 的 extra 里写明它运行在哪个 lovia 上：一条带版本范围的 `lovia`（或 `lovia[web]`）依赖：

```toml
[project]
dependencies = []  # 只写 lovia 没有的

[project.optional-dependencies]
host = ["lovia[web]>=0.9.491"]
```

- **在保留安装结果之前、导入之前检查。** 安装或更新时，在替换任何东西之前检查安装器暂存的结果；每次启动、从源码测试或预览时，在导入之前检查。不在范围内就拒绝，并说明范围、当前的 lovia 和怎么办。安装项目目录或 sdist 时要先构建，所以检查时它的构建后端已经运行过了。更新失败时，已安装的版本和它的 `data/` 原样保留；lovia 升级后不再兼容的扩展，启动时那一行显示错误，其他扩展照常启动。lovia 的预发行版只要落在范围里就算满足。
- **从不随扩展安装。** 安装时不会请求这个 extra，所以它不会带进另一份 lovia：lovia 以及它带来的包（`fastapi`、`httpx`、`pydantic`……）都由加载扩展的那个 `lovia web` 提供。`dependencies` 里只写 lovia 没有的。如果安装结果里仍然多出一份 lovia——写在 `dependencies` 里，或者来自某个依赖——安装会被拒绝。在扩展自己的开发环境里，`pip install -e ".[host]"` 能装上那个 lovia。
- **只写下限。** `init-extension` 写的是生成它的 lovia 版本；在更早的版本上跑通测试后可以放宽。`<1` 这样的上限会让扩展在那个版本发布当天就失效：只在确知某个版本不兼容时才加。
- **只认这种写法。** `host` extra 里只有一条，`lovia` 或 `lovia[web]` 加版本范围：留空、写成 URL、不写范围，或旁边还有别的包，都会被拒绝；带环境条件（`; python_version …`）的那条不算数。没有 `host` extra 的扩展不做检查。不认识这个约定的旧版 lovia 也不检查。

## 在自己的应用里

[`default_app()`](web-server.md#三个入口) 自己不加载扩展，是 `lovia web` 在它外面加载的。自己写代码提供 `default_app()` 的应用，照同样三步做：

```python
from lovia.web import default_app
from lovia.web.extensions import Extensions, api_base_url

HOME = "~/.lovia"
extensions = Extensions(HOME, base_url=api_base_url("127.0.0.1", 8000)).load()
app = default_app(**extensions.app_options(), home=HOME)
extensions.mount(app)  # 然后在 127.0.0.1:8000 上提供 app
```

- `base_url` 是服务监听的地址，`ctx.api` 调的就是它。带 token 时两边给同一个：`Extensions(…, token=TOKEN)`、`default_app(…, token=TOKEN)`。
- `app_options()` 是 `default_app` 的 `ui`、`lifespan`、`customize` 和 `extension_skills`（lovia 自己的技能目录，然后是扩展自带的，见[技能](web-settings.md#skills)）。自己也要传 `ui`、`lifespan` 或 `customize` 时，和它们合起来再传。
- Settings → Extensions 和 `lovia web` 里一样，只是没有**立即重启**：安装、更新或卸载之后，自己重启服务。`readonly=True` 或 `workspace=None` 时不安装、不更新，和 `--readonly`、`--no-workspace` 一样。home 和 `lovia web` 默认的是同一个，所以它装在那里的扩展这里也会加载。

这样加载扩展（`Extensions`、`api_base_url`）还在实验阶段，[稳定性](stability.md#不作承诺)不覆盖它。

## 稳定性

破坏性改动列在[升级指南](upgrading.md)里。lovia 在各版本间保持的名字见[稳定性](stability.md#承诺范围)——`Extension`、`ExtensionContext`、entry point 组、`/ext/<id>/`、`lovia.web.bridge`、`lovia.web.testing`，以及 `lovia web contract` 的 `extensions` 键——不保持的见[这里](stability.md#不作承诺)。

`lovia web contract` 以 JSON 输出这些名字，读的是已安装的 lovia：在测试里存一份快照，升级时比对。

## 另见

- [设置与 CLI → 扩展](web-settings.md#扩展)：安装、更新和卸载
- [设置与 CLI → 技能](web-settings.md#skills)：`write-lovia-extension`，给助手的这套流程
- [扩展页面](web-extensions.md)：`window.lovia` 的全部内容
- [聊天桥](web-bridges.md)：把聊天应用做成扩展
- [HTTP API](http-api.md)：`ctx.api` 和 `lovia.fetch` 调的接口
- [lovia-extensions](https://github.com/cymoo/lovia-extensions)：官方扩展，可以当例子看
