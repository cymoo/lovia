# 可安装扩展：从 Settings 给 `lovia web` 加页面和 IM 接入

> 状态：设计稿，**实验性**（可能只留在分支上）· 2026-12-11 · 范围：`lovia/web`（不改 core）
>
> 行号指向 v0.9.441（`bf7f0442`）。文中标“已探针验证”的结论，都在当前代码上用脚本跑过；标“按代码阅读”的没有实测。

## 结论

**扩展是一个普通的 Python 包**，用 entry point 声明自己，返回一个五字段的 dataclass。lovia 不为它发明新的行为接口，只做“装到哪、怎么加载”：

| 扩展要做的事 | 用的是哪个已有的接口 | 新增 |
| --- | --- | --- |
| 加页面 | 页面脚本里 `lovia.registerView(id, { nav, render })`（[web-extensions.md](../en/web-extensions.md#views)） | 无 |
| 页面取数据、保存扩展自己的设置 | 扩展自带一个 FastAPI `APIRouter`，页面用 `lovia.fetch('/ext/<id>/…')` 调 | 挂载点 `/ext/<id>/` |
| IM 收消息、回消息、答审批 | 一个 `lifespan` 里的后台任务；和助手说话走 **HTTP API**：`POST /api/chat/stream` 读进度和审批请求，`POST /api/chat/approve` 回答（[http-api.md](../en/http-api.md)） | 一个连本机回环地址、已带鉴权的 `httpx.AsyncClient` |

也就是说：**页面的契约是 `window.lovia`，服务端的契约是 HTTP API**，两者都已经是文档化的公开接口。扩展机制本身只有一个新模块 `lovia/web/extensions.py`（约 280 行）、`__main__.py` 里约 20 行接线、`app.py` 里 2 行，以及 Settings 的一个标签页（JS 约 220 行）。

三条立场，后文展开：

1. **装到独立目录，不动 lovia 自己的环境**：`pip install --target <home>/extensions/<id>/site`，卸载就是删目录。
2. **重启生效**：安装、更新、卸载都只改磁盘，下次启动加载。不做热加载。
3. **不设沙箱，也不假装有**：扩展以 lovia 的身份运行，安装时明说。谁能改 Settings，谁就能装——这和今天添加一个 stdio MCP server 是同一级别的信任。

**已定（Neo，2026-12-11）**：这份设计是独立起草的一版与另一版（进程外桥接 + 清单）融合的结果。定下的几条：

- 采用进程内形态（§2 的 A）。另一版的进程外桥接 IM 更好，但页面扩展要后端时就得让 lovia 反向代理并管子进程，新增的面更大。
- `ctx.api` **连本机回环地址**，不用 `ASGITransport`：能读流式响应，IM 在 v1 就能看进度、在 IM 里答审批、收到主动推送（§3.1、§5.4）。
- 带 token 的服务也能从 Settings 安装，和 MCP 走同一个守卫（§7）。
- 基线加一条写入拒绝，保护 `~/.lovia/extensions`（§7）。
- 实验阶段不锁定 commit（§9）。

## 1. 现状核对

先看“能不能不做”。按 AGENTS.md 的“Decline before designing”，逐项核对已有接口：

| 需要 | 现状 | 结论 |
| --- | --- | --- |
| 在侧栏加一个页面 | `registerView` + `nav` 已完整：路由、侧栏项、选中态、深链接都由 lovia 管（[lovia.d.ts:174-185](../../lovia/web/static/lovia.d.ts#L174)） | 够用，不加东西 |
| 让页面加载一个脚本 | `ChatUI(scripts=[...])` 支持“应用上的路径”形式 `"/ext/x.js"`，不需要 `assets` 目录（[ui.py:210-216](../../lovia/web/ui.py#L210)）。脚本加载失败时页面弹提示并照常启动，超过 5 秒不再等 | 够用 |
| 后台常驻任务 | `default_app(lifespan=)`（[default.py:89](../../lovia/web/default.py#L89)）包在 lovia 自己的 lifespan 外面（[app.py:248](../../lovia/web/app.py#L248)）：先于第一个 run 启动，run 都收尾之后才退出 | 够用 |
| 从服务端代码发起一轮对话并拿到回答 | `POST /api/chat` 是阻塞的一轮：`{message, session_id}` → `{output, session_id, usage}`，`session_id` 可以由调用方指定（[chat.py:201](../../lovia/web/api/chat.py#L201)），不存在就新建 | 够用；属于 1.0 契约 |
| 自己加的路由受同一套鉴权保护 | 带 token 时文档让用户自己写 `Depends(require_token(...))`；**没有 token 的本机部署，防 DNS rebinding 的 Host 检查是 `create_app` 里的闭包**（[app.py:680](../../lovia/web/app.py#L680)），外面拿不到 | **缺口**：lovia 要替扩展把路由挂到自己的守卫后面 |
| 服务端代码调用本服务的 HTTP API | token 只存在 `app.state.lovia_serving`（私有），监听地址只有 CLI 知道 | **缺口**：给扩展一个已鉴权、指向本服务的客户端 |
| 不写 Python 胶水就能装上 | 今天要写一个 `myserver:app`，再 `lovia web --app myserver:app` | **缺口**：这就是本设计要补的 |

另外一个事实：**IM 接入今天就能在进程外做**——一个独立程序拿着 token 调 HTTP API 即可，lovia 一行不用改。本设计给 IM 增加的只是“在 Settings 里装上、随 `lovia web` 启停、和页面共用一个包”。

## 2. 方案对比

| 方案 | 评价 |
| --- | --- |
| **A. 进程内 Python 包，装到独立目录，重启生效** | 两个能力都能做；全部复用已有接口；卸载干净。代价：没有隔离，扩展崩了能拖垮进程 |
| B. 进程外 sidecar（像 MCP 那样配一条 `command`，走 HTTP API） | 依赖和崩溃都隔离，IM 很合适。但页面要么由 lovia 反向代理 sidecar 的静态文件和路由，要么另起端口（远程访问时到不了）；还要管子进程的启停、日志、重启。新增的面比 A 大 |
| C. `pip install` 进 lovia 自己的环境 + entry point 发现 | 代码最少。但会改动 `uv tool` / `pipx` 管理的环境，可能升降 lovia 自己的依赖，卸载留下一堆依赖；任何带这个 entry point 的包都会被自动加载 |
| D. 纯 JS 扩展（填一个脚本 URL） | 只能做页面，而且页面没有后端；IM 做不了。不满足需求 |
| E. 在 A 上做热加载 | 加可以做到，但 Python 模块卸不干净，更新和卸载仍然要重启；状态机变复杂，收益只是省一次重启。有了“立即重启”（§6.4）之后，它剩下的好处只有安装时不打断正在跑的对话，更不值 |

选 A。B 留作以后需要隔离时的方向（见 §9）。

别的工具怎么做，只列影响了选择的几条：

- **Home Assistant（HACS）**：从 GitHub 仓库装自定义集成，进程内运行，装完要重启，依赖按清单 pip 安装。形态和 A 基本一样，说明“GitHub → 进程内 → 重启”是用户能接受的。
- **VS Code**：扩展拥有扩展宿主进程的全部权限，没有沙箱，靠来源和用户确认。和本设计的信任立场一致。
- **ComfyUI 的 custom nodes**：`git clone` 加 `pip install` 进主环境，出现过依赖互相破坏和供应链事故。教训是：不动主环境，不做自动更新，不做市场。
- **MCP**（lovia 已有）：进程外、协议约束。“加工具”这件事它已经覆盖，所以扩展不再管工具（§9）。

## 3. 扩展是什么

### 3.1 作者写的东西

```text
lovia-hello/
├── pyproject.toml
└── lovia_hello/
    ├── __init__.py
    └── static/
        └── hello.js
```

```toml
# pyproject.toml
[project]
name = "lovia-hello"
version = "0.1.0"
dependencies = []            # 第三方依赖写这里；不要写 lovia

[project.entry-points."lovia.web.extensions"]
hello = "lovia_hello:extension"   # 名字就是扩展 id
```

entry point 指向一个函数，接收上下文，返回 `Extension`：

```text
# lovia/web/extensions.py（子模块，按 stability.md 不属于 1.0 契约）

@dataclass(frozen=True)
class Extension:
    static: Path | None = None        # 目录，公开服务于 /ext/<id>/static/
    scripts: Sequence[str] = ()       # static 里的 ES module，页面启动前加载
    styles: Sequence[str] = ()        # static 里的样式表，head 里链接（#854 补上）
    router: APIRouter | None = None   # 挂在 /ext/<id>/，在 lovia 的鉴权守卫之后
    lifespan: Lifespan | None = None  # 和 FastAPI(lifespan=) 同形：随服务启停
    customize: Customize | None = None  # default_app(customize=) 的同一个类型：Agent -> Agent
    needs_setup: Callable[[], bool] | None = None  # 还要用户在它的页面里设置（§8，1.5.0 补上）

@dataclass(frozen=True)
class ExtensionContext:
    data: Path                        # 扩展自己的目录，更新时保留
    api: httpx.AsyncClient            # 经本机回环地址调用本服务的 HTTP API，已带鉴权
    def model(self, role: Literal["chat", "aux"] = "aux") -> Provider: ...  # 本服务配置的模型（#856 补上）

def extension(ctx: ExtensionContext) -> Extension: ...   # 作者实现
```

每个字段各自对应一个已有接口：`static` / `scripts` / `styles` 对应 `ChatUI(scripts=, styles=)`，`router` 对应 `app.include_router`，`lifespan` 对应 `default_app(lifespan=)`，`customize` 对应 `default_app(customize=)`。没有新的概念。

- **`customize`**（Neo 2026-12-11 定进 v1）：给助手加工具、插件、提示片段。和 MCP 的区别是工具在进程内，能用 `ctx.data` 和 `ctx.api`——比如 IM 扩展给助手一个 `send_telegram`，定时任务跑完就能主动通知。lovia 把各扩展的 `customize` 按加载顺序串成一个交给 `default_app`；每次在 Settings 保存后 `ConfigRuntime.build` 都会重跑（[runtime.py:195](../../lovia/web/config/runtime.py#L195)），后台子 agent `lovia.sub` 也经过它。**单个扩展抛错或返回的 agent 不可用（如工具重名）时，只跳过它、标成 `error`**，不让保存失败。它加的工具不受 workspace 权限策略约束，要审批由工具自己声明。

- **id**：entry point 的名字，`[a-z0-9][a-z0-9-]*`，`lovia` 开头的保留——和视图 id 同一条规则。一个发行包在这个组里只能有一个 entry point。
- **`ctx.api`**：一个普通的 `httpx.AsyncClient`，连 CLI 自己监听的地址，约 10 行：
  - `base_url`：`http://127.0.0.1:<port>`；`--host` 是通配地址时连回环（`0.0.0.0` → `127.0.0.1`，`::` → `::1`），是具体地址时连那个地址。不带 `--root-path` 前缀：代理本来就会剥掉它，uvicorn 收到不带前缀的路径照常路由。
  - 带 token 时加 `Authorization: Bearer <token>`；不带 token 时 `Host` 是本机，守卫放行。
  - `trust_env=False`：lovia 默认读系统代理，不能让回环请求被代理接走。
  - `transport=httpx.AsyncHTTPTransport(retries=5)`：lifespan 先于 uvicorn 开始监听，后台任务的头几个请求可能连不上；httpcore 的连接重试自带指数退避（已用测试确认：lifespan 启动阶段发出的请求能等到监听开始）。
  - `timeout=httpx.Timeout(None, connect=10)`：只限制连接，不限制读取。httpx 默认 5 秒读超时，会掐断一轮对话和空闲的 `GET /api/events`。
  - lifespan 退出时关闭。

  不用 `httpx.ASGITransport` 的原因：它等响应结束才返回，**不能流式读取**（`GET /api/events` 永远不返回，已探针验证），IM 就只剩一问一答、审批一律被拒。回环连接的代价只是多占一个本机连接。实现时要测：`--root-path`、`--host 0.0.0.0`、带 token 三种情况。
- **`ctx.data`**：`<home>/extensions/<id>/data/`。扩展的设置（比如 bot token）自己存在这里，lovia 的 `config.json` 不为扩展加任何字段。
- **`ctx.model(role="aux")`**（#856，Neo 2026-12-12 定）：扩展自己要调一次模型（翻译、摘要、分类）时用。之前只有两条路，都不好：经 `ctx.api` 发 `POST /api/chat` 会在侧栏建一个真对话，带着助手的全部提示和工具，又慢又贵；自己读 `config.json` 建 provider 要重写一遍模型解析（角色、`config.env`、代理、`extra_body`），直接碰 API key，配置格式一变就坏。
  - 返回的就是服务端已经建好的 `Provider`，直接交给扩展自己的 `Agent(model=...)`。`"aux"` 走生成标题的同一条路：`deps.title_model`（辅助模型；没设、设成 Off 或不可用时为 `None`），为 `None` 时用默认 agent 的模型；`"chat"` 直接是默认 agent 的模型（经过各扩展的 `customize` 之后的那个）。
  - **每次调用时解析**：`ModelRuntime.apply` 保存时会替换 `deps.title_model` 和 `deps.agents`，所以下一次调用就用上新模型，不用重启。被替换的 provider 会在 1 秒宽限后关闭，和标题一样；所以文档让扩展每次用时再取，不要在 `build` 里取了存着。保存恰好撞上一次正在进行的长调用时，那次调用可能失败——和标题生成承担同样的风险，不为此在 `_provider_in_use` 里另记扩展的调用。
  - `build` 里调用（应用还没挂载）、或还没配置模型（首次启动的设置页）时抛 `UserError`，带 `hint`。
  - 不记用量、不进运行记录，和生成标题一样。
  - 只有 `lovia web`（`default_app` + Settings）加载扩展，所以模型总是来自 Settings。不暴露任意角色名（`ctx.model("titles")` 之类）：只有这两个角色有已建好的 provider。

### 3.2 lovia 加的东西

```text
<home>/extensions/
└── hello/
    ├── extension.json   # {"source": "...", "installed_at": ..., "site": "site-1797158742-e29a0e"}
    ├── site-1797158742-e29a0e/   # pip install --target：扩展和它的依赖
    └── data/            # ctx.data
```

目录就是注册表：`<home>/extensions/<id>/` 存在即已安装。每次安装、更新都装进一个**新的** `site-<时间>-<随机>/`，装好后不再改动；`extension.json` 的 `site` 记当前是哪一个（2026-12-13，§6.2）。没有 `site` 字段的（之前装的、手工放的）就是旧的 `site/`。下文说的 `site/` 都指当前这一个。**不改 `config.json` 的 schema**，分支上装过扩展的 home 切回 main 不受影响。

启动时（只在 `lovia web` 的默认应用路径，[`__main__.py:726`](../../lovia/web/__main__.py#L726)）：

1. 对每个扩展目录：把 `site/` **追加**到 `sys.path` 末尾，用 `importlib.metadata.distributions(path=[site])` 找到它的 entry point，加载并调用 `extension(ctx)`。任何一步抛错：记下错误，跳过这个扩展，服务照常启动。
2. 把结果合成已有参数交给 `default_app`：`ui=ChatUI(scripts=["/ext/hello/static/hello.js", …])`、`lifespan=`（逐个包一层：某个扩展的 lifespan 启动失败只记错，不影响别的）。
3. app 建好之后：挂载每个 `static`（公开，和 `/ui/` 一样），`include_router(ext.router, prefix="/ext/<id>", dependencies=[守卫])`，再挂上管理路由（§6）。守卫就是 API 路由用的那一个——带 token 时是 token 检查，否则是本机 Host 检查；为此 `create_app` 把它存到 `_Serving` 上（[app.py:671-697](../../lovia/web/app.py#L671)，2 行）。

`default_app()` 的签名不变，自己写代码嵌入 `default_app` / `create_app` 的人不受影响——他们本来就能在代码里组合这些参数。

### 3.3 新增代码

| 文件 | 内容 | 规模 |
| --- | --- | --- |
| `lovia/web/extensions.py`（新） | 两个 dataclass；发现与加载；合成 scripts / lifespan / customize；挂载；安装、更新、卸载；管理路由 | ~300 行 |
| `lovia/web/__main__.py` | `--no-extensions`；加载并把结果传给 `default_app`；把监听地址交给 `ctx.api`；启动横幅里报加载失败 | ~30 行 |
| `lovia/web/app.py` | 把守卫存到 `_Serving` | 2 行 |
| `lovia/workspace/rules.py` | 基线里加一条 `~/.lovia/extensions` 的写入拒绝（§7） | 1 行 |
| `static/js/extensions/`（新）、`settings.js`、i18n | Settings → Extensions 标签页 | ~220 行 JS + 约 20 条文案 ×2 |
| `tests/web/test_extensions.py`（新） | 手写一个 `site/` 目录（包 + `.dist-info/entry_points.txt`）做加载测试，不依赖网络；安装器对 pip 命令行做单测 | ~200 行 |
| `examples/extensions/` | `hello`（页面）和 `telegram`（IM）两个最小扩展 | ~150 行 |

core 不改，`workspace/` 只加 §7 的那一条规则，没有新的硬依赖（`httpx` 本来就是核心依赖）。

## 4. 能力一：页面

```text
# lovia_hello/__init__.py
from pathlib import Path
from fastapi import APIRouter
from lovia.web.extensions import Extension

router = APIRouter()

@router.get("/stats")
async def stats() -> dict[str, int]:
    return {"visits": 42}

def extension(ctx):
    return Extension(
        static=Path(__file__).parent / "static",
        scripts=["hello.js"],
        router=router,
    )
```

```js
// lovia_hello/static/hello.js
const { lovia } = window;

lovia.registerView('hello', {
  title: 'Hello',
  nav: { icon: 'list' },
  async render(el) {
    const res = await lovia.fetch('/ext/hello/stats');
    const { visits } = await res.json();
    el.textContent = `Visits: ${visits}`;
  },
});
```

走一遍：页面启动前导入 `/ext/hello/static/hello.js` → 注册视图，侧栏出现 “Hello” → 点击后 lovia 打开视图 → `lovia.fetch` 自动带上路径前缀和登录处理 → 请求经过 lovia 的守卫到达扩展的路由。子路径部署、深链接、手机抽屉都是 `registerView` 已经处理好的。

约定（不强制，也强制不了——脚本有页面的全部权限）：视图 id、i18n key、CSS 类名都以扩展 id 开头。样式由脚本自己插一个 `<link>`（`lovia.url('/ext/hello/static/hello.css')`），不为它加字段。

## 5. 能力二：IM 接入

### 5.1 形态

IM 扩展是一个 lifespan 里的循环：**主动连出去**收消息（Telegram 长轮询、Slack Socket Mode、飞书的长连接事件订阅），每条消息交给助手，把回答发回去。交给助手有两种做法：

- **阻塞**：`ctx.api.post("/api/chat")`，拿 `output` 发回去。最短，§5.2 的例子用它；要审批的调用会被拒绝。
- **流式**：`ctx.api.stream("POST", "/api/chat/stream")`，边读边更新 IM 里的那条消息，审批请求变成 IM 里的按钮（§5.4）。真实的 IM 扩展用这种。

只支持“连出去”的接入方式，是因为它正好是本机 `lovia web` 唯一能用的方式（没有公网地址），而且不需要开放任何不带鉴权的路由。需要公网回调的 webhook 方式不在 v1 里（§9）。

### 5.2 最小例子（Telegram，只用 `httpx`）

```text
# lovia_telegram/__init__.py
import asyncio, hashlib, json
from contextlib import asynccontextmanager, suppress
import httpx
from lovia.web.extensions import Extension

def extension(ctx):
    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(poll(ctx))
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return Extension(lifespan=lifespan)

async def poll(ctx):
    cfg = json.loads((ctx.data / "config.json").read_text())   # {"token": "...", "allow": [12345]}
    base = f"https://api.telegram.org/bot{cfg['token']}/"
    async with httpx.AsyncClient(base_url=base, timeout=70) as tg:
        offset = 0
        while True:
            res = await tg.get("getUpdates", params={"offset": offset, "timeout": 50})
            for update in res.json()["result"]:
                offset = update["update_id"] + 1
                msg = update.get("message") or {}
                chat = msg.get("chat", {}).get("id")
                if chat not in cfg["allow"] or not msg.get("text"):
                    continue                                    # 默认拒绝
                sid = hashlib.md5(f"telegram:{chat}".encode()).hexdigest()
                turn = await ctx.api.post(
                    "/api/chat",
                    json={"message": msg["text"], "session_id": sid, "workspace_mode": "readonly"},
                    timeout=None,
                )
                text = turn.json()["output"] if turn.is_success else "出错了，稍后再试"
                await tg.post("sendMessage", json={"chat_id": chat, "text": text})
```

真实的扩展还要加：出错后退避重连、按会话并发、Markdown 转成 IM 的格式、一个填 token 和白名单的设置页（§4 的做法，写进 `ctx.data`）。这些都是扩展自己的事。

### 5.3 语义：都来自 `POST /api/chat` 已有的行为

| 问题 | 答案 | 依据 |
| --- | --- | --- |
| IM 会话对应哪个 chat | 扩展用 IM 会话 id 算出一个固定的 32 位十六进制 `session_id`，不用自己存映射 | 服务端接受调用方给的 id，不存在就新建（[chat.py:201](../../lovia/web/api/chat.py#L201)，已探针验证） |
| 这些 chat 在网页里看得到吗 | 看得到，就是普通 chat：侧栏里有，能在网页上接着聊、看工具卡片 | 同一个 store |
| 上一条还没答完，又来一条 | 409 `run_active`；扩展按会话排队，或改用 `/api/chat/inject` | http-api.md “Blocking turns” |
| 工具要审批怎么办 | 阻塞的一轮没有客户端可问，要审批的调用直接被拒绝（例子因此用 `readonly`）；流式的一轮在 IM 里问（§5.4） | http-api.md “Blocking turns” |
| 服务关闭时 | lovia 先把 run 收尾（阻塞调用得到 409 `run_cancelled`，流式的读到流结束），然后扩展的 lifespan 才退出 | `_around(outer, inner)`（[app.py:248](../../lovia/web/app.py#L248)） |
| 看得到“正在输入”、中间进度吗 | 流式时能：文本增量和工具步骤都在流里 | §5.4 |
| 助手能主动往 IM 发消息吗（定时任务的结果等） | 能：订阅 `GET /api/events`，见 §5.4 | §5.4 |

**谁能通过 IM 和助手说话，由扩展的白名单决定，lovia 管不了。** 文档要写明：白名单上的每个人都等于拿到了这台服务的 token，能答审批的人尤其如此。例子默认拒绝。

### 5.4 流式：进度、审批、主动推送

全部用已有的 HTTP API，lovia 不为 IM 加任何东西：

| IM 里看到的 | 扩展做什么 | 用到的接口 |
| --- | --- | --- |
| 回答边生成边出现 | 读 `POST /api/chat/stream` 的文本增量，节流后（如每秒一次）编辑 IM 里同一条消息；`done` 时做最后一次编辑 | 流的帧（[http-api.md](../en/http-api.md)） |
| “正在运行 `pytest`…” | 工具步骤的帧映射成一行状态 | 同上 |
| 一条审批消息，带“允许 / 拒绝”按钮 | 读到 `approval_required` 帧就发出去；用户点按钮后调 `POST /api/chat/approve {session_id, call_id, decision}`。流一直挂着，回答完会接着流回来 | `/api/chat/approve` |
| 审批没人答、服务重启过 | 部署设了 `suspend_after` 时 run 会挂起；按钮仍然有效，`resumed: true` 时用 `POST /api/chat/reconnect` 接回流 | 同上 |
| 回答途中又发一条 | 调 `POST /api/chat/inject`，当作插话 | `/api/chat/inject` |
| 定时任务、子任务报告等不是 IM 发起的回答 | 订阅 `GET /api/events`；收到 `run_finished` 且 `session_id` 是 IM 会话对应的 chat、`source` 不是扩展自己时，取 chat 最后一条回答发到 IM | `/api/events`、`GET /api/sessions/{id}` |

扩展要在 `ctx.data` 里记下 `session_id` → IM 会话的反查表，主动推送靠它。审批按钮的回调里带上 `session_id` 和 `call_id`，不用另存。

## 6. 依赖、生命周期、安装 / 更新 / 卸载

### 6.1 依赖

```text
pip install --target <home>/extensions/.staging-<随机>/site --constraint <当前环境的版本清单> -- <source>
```

- **安装器**：当前解释器有 pip 就用 `python -m pip`；没有（uv 建的虚拟环境不带 pip，[update.py:84](../../lovia/web/update.py#L84) 已经在处理这个情况，本仓库的 `.venv` 就是）就用 `uv pip install --python <解释器> --target …`；两个都没有，报错并给出提示。已探针验证：`uv pip install --target` 装出的目录能用 `distributions(path=[…])` 找到 entry point。
- **不动主环境**：`--target` 把扩展和它的全部依赖装进扩展自己的目录。和 lovia 共有的依赖（如 `httpx`）会在那里多一份副本，但 `site/` 排在 `sys.path` 末尾，实际导入的是主环境的那份（已探针验证）。
- **`--constraint`**：把主环境已装的版本作为约束传进去。这样扩展要求的版本和 lovia 的冲突时，**安装当场失败并说明原因**，而不是装上之后悄悄用了另一个版本。
- **已知局限**：两个扩展要求同一个第三方库的不同版本时，先加载的赢。实验阶段接受。
- **`source` 可以是**（`resolve_source` 改写成交给安装器的形式；已经改写过的原样返回）：

  | 形式 | 交给安装器的 |
  | --- | --- |
  | `https://github.com/<owner>/<repo>`，可带 `@<ref>` 或 `/tree/<ref>` | `https://github.com/<owner>/<repo>/archive/<ref 或 HEAD>.zip`，不需要装 git |
  | `https://github.com/<owner>/<repo>/tree/<ref>/<path>`（浏览器地址栏里复制的子目录地址） | `…/archive/<ref>.zip#subdirectory=<path>`。pip 26.3 和 `uv pip install --target`（uv 0.11）都认归档 URL 上的 `#subdirectory=`（已探针验证）。`<ref>` 取第一段，所以带 `/` 的分支名要写成 `@<ref>` 形式 |
  | 本机路径：项目目录、`.zip` / `.tar.gz`（sdist，或像 GitHub 归档那样只有一个顶层目录的仓库压缩包）、`.whl` | 绝对路径。路径是 `lovia web` 所在机器上的；不支持从浏览器上传 |
  | 其他：PyPI 包名、`git+ssh://…` 等 pip 认识的单个需求 | 原样 |

  以 `-` 开头或含空白的一律拒绝，并放在 `--` 之后，防止被当成 pip 选项。看起来是路径（含 `/`、以 `.` 或 `~` 开头、或以归档后缀结尾）但不存在的，当场报错，不交给安装器。uv 不认**本地**归档上的 `#subdirectory=`（已探针验证），这个形式我们不生成。
- 装完后在 staging 目录里找 entry point：没有就报“这不是一个 lovia 扩展”并删掉；有就按它的名字原子改名为 `<home>/extensions/<id>/`。

### 6.2 生命周期

| 时刻 | 发生什么 |
| --- | --- |
| 启动 | 加载每个扩展，调用 `extension(ctx)`，进入它的 lifespan。失败的记下错误并跳过 |
| Settings 里保存任何设置 | 热替换 agent 时重跑各扩展的 `customize`（出错的跳过并标 `error`）；路由、页面、后台任务都不动 |
| 扩展自己的设置变了 | 扩展自己的路由写 `ctx.data`，自己决定要不要重启内部循环 |
| 安装 / 更新 / 卸载 | 只改磁盘，而且**从不动运行中的进程正在用的文件**（它可能延迟 import）：更新装进一个新的 `site-…/`，搬进扩展目录后再原子地改写 `extension.json` 指向它；卸载只打 `.removed` 标记。下次启动加载 `extension.json` 指的那个，**启动时不做任何替换**，加载后顺手删掉其余的 `site*`；打了标记的目录先删标记以外的内容，都删光了才删标记和目录。删不掉的（Windows 上被别的进程占着的 `.pyd`、杀毒软件）不报错、留给以后的启动：旧 `site-…/` 不会再被加载，删了一半也无害；带标记的扩展一直不算已安装。Settings 提示“重启 `lovia web` 后生效”，提示条上有“立即重启”（§6.4） |
| 关闭 | run 收尾之后，退出各扩展的 lifespan |
| 扩展把启动搞坏了 | `lovia web --no-extensions`：一个也不加载，Settings 里也不能安装 |

失败报告：加载或 lifespan 启动抛错 → 该扩展的状态为 `error`，Settings 里显示错误信息，日志里有完整堆栈，启动横幅加一行。页面脚本加载失败沿用已有的提示。扩展后台任务运行中崩了，是扩展自己的事（建议它在自己的页面上显示状态）；lovia 不做监督和自动重启。

### 6.3 管理路由（UI-internal）

| 路由 | 作用 |
| --- | --- |
| `GET /api/extensions` | `{boot, job, extensions}`。`boot`：这个进程自己的标识，变了就是重启过。`job`：正在进行的安装 / 更新，或上一个的结局（§6.5）。`extensions`：`[{id, version, source, status, enabled, restart, error, needs_setup}]`；`status`：`running` / `error` / `pending`（启动之后装了、更新了、开了或关了）/ `disabled` / `removed`（下次启动时删）；`restart`：重启会不会改变正在运行的东西 |
| `POST /api/extensions/resolve` `{source}` | `{source}`：改写后、将要交给安装器的来源。什么都不下载；确认框显示的就是它 |
| `POST /api/extensions` `{source}` | 安装，答 `202` 和 job，在后台进行（§6.5）。一次只有一个（已有一个在跑时答 409 `extension_busy`），超时 10 分钟。一个已卸载、但本进程还在跑的扩展，要重启后才能再装 |
| `POST /api/extensions/{id}/update` | 同上，答 `202` 和 job。用 `extension.json` 里记的 `source` 重装到一个新的 `site-…/`，下次启动加载它；保留 `data/` |
| `POST /api/extensions/cancel?job=` | 取消这个 job（已经结束就什么也不做，免得误停另一个标签页刚开始的）；安装器连同它启动的进程一起结束后才答 |
| `POST /api/extensions/{id}/enable` `/disable` | 目录里去掉或放上 `.disabled`，下次启动照它决定加不加载；答那一行 |
| `DELETE /api/extensions/{id}` | 放上 `.removed`，下次启动删除整个目录，包括 `data/`；答那一行。不存在答 404 `extension_not_found` |
| `POST /api/extensions/{id}/restore` | 去掉 `.removed`。只对这个进程卸载的有效：启动时没删干净的残留不算，也不列出来 |
| `POST /api/extensions/restart` | 答 `202`，随后服务收尾并重新启动自己（§6.4）。有安装在跑时答 409 `extension_busy`。不检查有没有待生效的改动：加载失败的扩展也用它重试 |

`/api/info` 的 `features.extensions` 说有没有这些路由；没有（`--no-extensions`，或代码里没挂）就不显示这个标签页。

没有自动更新。

这样 Windows 上“删除正被加载的原生模块会失败”也不再是特例：装好的文件从不原地替换，删除都是“能删多少删多少，剩下的以后再删”，没有哪一步失败会留下一个加载不了的扩展。

明确不处理（难触发、无害）：Windows 上卸载一个带原生模块的扩展、“立即重启”、然后马上再装它——旧文件还被等待中的第一个进程占着，目录删不完，安装答“already installed”。完整重启一次 `lovia web` 再装即可。

### 6.4 立即重启（2026-12-13）

不做热加载，做“页面触发的自我重启”：服务走一遍和 Ctrl+C 相同的收尾，再用**原来的命令行**重新启动自己；加载路径仍然只有“启动时加载”一条。

```text
POST /api/extensions/restart → 202
  └─ _Restart()：asked = True，server.should_exit = True     （uvicorn 处理 Ctrl+C 设的同一个标志）
       └─ 停止监听、结束连接 → lifespan 退出（run 留检查点，扩展、MCP、后台命令、store 关闭）
            └─ _listen() 正常返回 → main() 在本来要 return 0 的位置重新启动自己
```

| | 做法 |
| --- | --- |
| macOS / Linux | `os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], 启动时的环境)`。**PID 不变**：终端前台、systemd、Docker 的 PID 1、`uv run` 看到的都还是同一个进程。exec 之前 flush `stdout` / `stderr` |
| Windows | 那里的 `execv` 是“另起一个、自己退出”，不能用。第一个进程收尾后忽略 Ctrl+C / Ctrl+Break、等着一个子进程；子进程再被要求重启时以退出码 75 退出，由它重新拉起。不管重启多少次，只多这一个闲着的进程 |
| 环境 | 用 `main()` 入口拍下的那份，不用当前的：运行中 lovia 自己会改 `LOVIA_HTTP_TRUST_ENV`、`LOVIA_PROVIDER_TIMEOUT` |
| token | 非回环地址上自动生成的那个经 `LOVIA_WEB_RESTART={"token": …}` 带过去（新进程在 `main()` 开头 pop 掉），页面存的 token 不作废。和 `--reload` 同一个解法 |
| 重启途中 Ctrl+C / SIGTERM | uvicorn 在 `serve` 返回后重新抛出信号，进程直接退出，不重启。“停”赢过“重启” |
| 端口 | 旧进程先关监听，新进程重新 bind；不传递 socket |

**哪里有。** `/api/info` 的 `features.restart` 说有没有（2026-12-15 加：代码里挂上扩展的应用有管理路由，但没有重启）：`lovia web`（含 `--readonly` / `--no-workspace`——那里能卸载，卸载要重启；重启跑的是同一条命令行，不是新命令）。`--no-extensions`、`--app`、代码里的 `default_app()` / `create_app()` 没有：进程不是 `lovia web` 起的，lovia 不知道怎么重新起它（`Extensions(restart=None)` 不注册这条路由）。

**运行中的对话**就是优雅关闭再启动的既有语义：主 run 留检查点，页面重连后继续；停在审批卡上的照旧挂着；后台子任务和后台命令停止、不恢复。所以有 run 在跑时页面先确认。

**页面**（只动那条提示）：`GET /api/runs` 有在跑的 → 确认框；`POST` 之后提示变成“正在重启…”、面板禁用；每 500 ms 读一次列表，**`boot` 变了**即是新进程（原来看“没有 `pending` / `removed` 了”：没有待生效的改动时，旧进程的第一个回答就满足，所以“重启重试”会在旧进程上刷新页面）；然后记一个 `sessionStorage` 标记并刷新页面（扩展的页面脚本只在页面启动时加载），启动后回到 Settings → Extensions。60 秒没等到 → 指向终端和 `--no-extensions` 的失败文案。

明确不处理：传递监听 socket 消掉约 1 秒空档；其他标签页自动刷新；等空闲了自动重启；重启前预检、起不来时回滚（`--no-extensions` 是出路）；`--port 0`；通用的 `POST /api/restart`。

### 6.5 安装是后台任务，能取消（2026-12-20）

起因：一个用户从自托管的 git 仓库安装，对方接受连接却不回答，页面一直“正在安装”，别的扩展也装不了，重启服务后依然如此。

- 原来安装占着一个请求，等 `uv → git → git-remote-http` 结束，上限 10 分钟，没有取消。这期间其他安装和“立即重启”都答 409。
- 服务被 `kill`（SIGKILL、进程管理器）时，`uv` 和 `git` 变成孤儿进程，继续占着 uv 给这个仓库加的缓存锁。重启后再装同一个来源，会在这把锁上无声地等下去，又把其他安装挡住。（锁的行为在 macOS、uv 0.11.1 上验证过；“那个用户遇到的就是这一种”是推断。）

| | 做法 |
| --- | --- |
| 请求 | 安装和更新立即答 `202`，工作是 `Extensions` 持有的一个 asyncio 任务。没有请求等着它，所以关闭服务不等它，反向代理的超时也碰不到它；刷新页面、另一个标签页都能从列表的 `job` 接着看 |
| 取消 | 取消任务。安装器在自己的进程组里启动，取消、超时、关闭服务（lifespan 退出时第一个做）都结束整个组；`.staging-…` 照常删掉 |
| 没有回答的 git | `GIT_TERMINAL_PROMPT=0`；`GIT_HTTP_LOW_SPEED_LIMIT` / `_TIME`：http(s) 上 60 秒没有数据就放弃。用户自己设过的优先。ssh 没有对应的，只有取消和 10 分钟上限；它自己的会话里没有终端，问不了密码和主机指纹 |
| 为什么失败 | `job.code`：`auth` / `network` / `not_found` / `timeout` / `installed` / `not_extension` / `failed`，在服务端从安装器的输出判断（`_why`），页面给出一句话，输出的最后几行收在“详细信息”里。认不出的就是 `failed` |

排队在页面上：一次一个是服务端的规则，页面记着还没开始的那些（`static/js/extensions/changes.js`），关掉设置不影响，刷新页面会丢掉它们：存下来的话，浏览器几天后恢复标签页时会突然开始安装。

不处理：服务自己被 SIGKILL 时仍会留下孤儿安装器（http 的一分钟后自己放弃）；不记 pid 文件。

## 7. 信任与安全

**扩展能做什么：一切。** Python 部分在服务进程里运行，能读 `config.json` 里的 API key、全部聊天记录、这个账号能读的所有文件；JS 部分有页面的全部权限，能以当前用户的身份调用任何 API。不做权限清单，不做沙箱——进程内的 Python 没有办法被约束，写一份权限清单只会让人误以为有保障。

**安装时给用户看什么**：将要交给 pip 的完整来源（改写后的地址），加上一句固定的话——“扩展以 lovia 的身份运行：能读你的文件、API key 和聊天记录。只安装你信任的来源。”确认之后才开始下载。确认必须在下载之前，因为源码包在安装阶段就会执行构建脚本。

**谁可以安装**（已定）：和其他 Settings 写操作一样，过 API 的守卫。考虑过的备选：只允许“本机、无守卫、`Host` 和 `Origin` 都是本机”（桌面操作的那条规则），其余部署由有 shell 的人用 CLI 子命令安装——更保守，但和 MCP 不一致。

| 部署 | 能否从 Settings 安装 | 理由 |
| --- | --- | --- |
| 本机、无 token | 能（请求的 `Host` 必须是本机） | 就是这台机器的主人 |
| 带 token 的服务 | 能 | 这不是新增的权限：持有 token 的人今天已经能在 Settings → MCP 里添加一条 stdio `command`，那同样是以服务账号执行任意代码（`POST /api/config/mcp` 只过 `guard_write`，[config.py:362](../../lovia/web/api/config.py#L362)、[:869](../../lovia/web/api/config.py#L869)） |
| `--readonly` / `--no-workspace` | 不能安装、更新；已装的照常加载，可以卸载 | 起初定为“能”。#847 改为：这两个参数下设置页不启动任何新命令，stdio MCP 和扩展一视同仁（v0.9.443） |
| `--no-extensions` | 不能，也不加载 | 部署方的总开关 |
| `--app`、代码里的 `default_app()` / `create_app()` | 默认没有；`default_app()` 照 `lovia web` 的三步（`Extensions(...).load()`、`app_options()`、`mount()`）自己挂上才有，没有立即重启（[web-writing-extensions.md](../en/web-writing-extensions.md#in-an-app-of-your-own)） | 他们在代码里组合；多用户部署不该让任意登录用户装代码，所以要部署方自己打开 |

顺带发现的**已有**问题——`--readonly --token` 的部署，持 token 的人仍能通过添加 stdio MCP server 执行任意命令——记为 #847，已按上表修复。

**扩展目录不能被助手自己改写。** `<home>/extensions/` 里的代码下次启动时会在权限策略之外运行；`trusted` 模式下助手可以写工作区之外的路径，而基线只保护 `~/.lovia/config.*`（[rules.py:201](../../lovia/workspace/rules.py#L201)）。一次提示注入就可能让助手往里面写一个文件，实现“重启后持久化”。**已定**：基线里加一条 `~/.lovia/extensions` 的写入拒绝（1 行，在 stdlib-only 的 workspace 引擎里，且和 `config.*` 一样只认默认 home）。shell 命令仍然绕得过去——那条防线本来就是建议性的。

其余：

- 扩展的路由都在守卫之后；v1 不提供不带鉴权的路由。静态文件公开，和 `/ui/` 一致，所以别把密钥放进 `static/`。
- 扩展的路由用的是普通 `APIRoute`，不是 lovia 的 `GuardedRoute`：被拒绝的请求的 body 会先被读进来。扩展想要可以自己设 `route_class`。
- 更新只在用户点“更新”时发生，装的是来源当时的内容；v1 不锁定 commit，不校验签名（§9）。
- `ctx.api` 带着 token：扩展的代码能拿它做任何 API 能做的事。这不是新增的权限——扩展本来就在进程里，读得到 token。

## 8. Settings 界面（草图之前的几句话）

Settings 里多一个 **Extensions** 标签页（2026-12-20 重排），从上到下：

- 有待生效的改动时一行提示：“重启 lovia web 后生效”，行尾“立即重启”（§6.4）。设置关着时，侧栏的设置旁边有“待重启”标签。
- **已安装**。每行：名字、版本、一句说明；右边是“打开”、“更新”、开关和菜单（更新、卸载）。正常运行的不写状态，开关就是状态；只有要说明的才有标签：重启后生效 / 加载失败 / 已卸载 / 需要设置。加载失败的原因完整显示，旁边“重启重试”。卸载不先确认，行上可以撤销，直到重启。
- **官方扩展**，还没装的。简介后面“了解更多”，指向 `catalog.json` 里的 `homepage`（按语言，只收 `https://`）；装好后在菜单里。第三方扩展没有：包元数据里有 Project-URL，等有人要再说。
- **从其他来源安装**：一个输入框。它的每次安装在输入框下面有自己的一行。
- 安装前的确认框：来源一行，§7 那句警告，“安装 / 取消”。进行中的和等待中的都在自己那一行上，都能取消；失败留在那一行，直到重试或关掉；设置关着时用一条通知说。

扩展自己的设置不在这里，在它自己的页面里。

**需要设置**（2026-12-20）：Telegram、微信、通知装好后要先在自己的页面里设置，之前那一行和正常运行的没有区别。现在由扩展回答 `needs_setup()`，答“是”时有标签，“打开”变成“去设置”。

- 它不是新的 `status`：扩展在正常运行，`status` 决定的是要不要重启。只问正在运行、没有出错的。
- 只有是或否，缺什么由扩展自己的页面说。只认 `bool`：协程之类的返回值永远为真，标签会一直在。抛错或返回别的，记一次日志，当作否，不算加载失败——提示出错不该让扩展不能用。
- 同步、从内存回答：每次读列表都在事件循环上调用。不轮询，打开标签页时读一次就够。
- “现在做不了事，等用户来设置”才算。会自己重试的（断网、对方限流）不算；不再重试、必须用户重新设置的（运行中 token 被拒）算。
- 没选：页面侧的 `registerView({needsSetup})`（服务端才知道，而且视图还没打开）；带原因的字符串（同一句话写在两处）。

## 9. 明确不做

| 不做 | 原因 |
| --- | --- |
| 热加载 | 见 §2 的 E |
| ~~进程内重启按钮~~ | 2026-12-13 做了（§6.4）。当初的理由“`os.execv` 在 Windows、容器、进程管理器下各有问题”只有 Windows 成立：exec 不换 PID，容器和进程管理器看不出区别；有问题的是“fork 一个新的再退出” |
| 权限清单、沙箱、签名、市场、自动更新 | 做不到名副其实的，就不做。设置里的"官方扩展"不是市场：只列 lovia-extensions 里的几个（它的 `catalog.json`，服务端打开标签页时去取、留一天，取不到就不显示；新增扩展不用 lovia 发版），和 lovia 同一作者，安装走同样的确认 |
| 不带鉴权的 webhook 路由 | 本机部署收不到公网回调；Telegram、Slack、飞书都有连出去的方式 |
| 安装时锁定 commit | 实验阶段不做：要把 `@ref` 解析成 SHA（GitHub API 或 `git ls-remote`）并在列表里显示。合进 main 前再议，到时记进 `extension.json` 即可 |
| 扩展之间的依赖、加载顺序 | 按目录名顺序加载，互不依赖 |
| `config.json` 里的扩展配置 schema、Settings 里自动生成的扩展表单 | 扩展自己的页面和 `ctx.data` 已经够 |
| 进程外扩展（方案 B） | 等真的需要隔离时再做；到时 IM 类扩展可以原样搬过去，因为它们只依赖 HTTP API |
| 启用 / 停用开关、版本检查 | `--no-extensions`、卸载、手动更新已覆盖 |
| 对 `default_app()` 嵌入方开放（`default_app(extensions=)`） | 他们用代码组合，三行就够（文档里有示例）；需要时再加一个参数 |

## 10. 需要 Neo 决定的问题

已定（见开头）：带 token 的服务能从 Settings 安装；`ctx.api` 连回环地址、能流式；基线保护 `<home>/extensions`；实验阶段不锁定 commit；`customize` 进 v1（§3.1）。

还开着的：

1. **重启怎么做？** 建议：v1 只提示用户重启。没有重启按钮，这个功能在体验上是不完整的；要不要现在就做一个，或者接受“装完去终端 Ctrl-C 再起”。**2026-12-13 定：做，见 §6.4。**
2. **名字。** “extension”和页面的“extension scripts”是同一族概念（扩展里就装着扩展脚本），而 core 的 `Plugin` 已被占用，所以选了 `Extension`。entry point 组名 `lovia.web.extensions`、路由前缀 `/ext/<id>/`、目录 `<home>/extensions/` 是否合适。
3. **IM chat 的默认权限。** 阻塞的例子用 `readonly`；流式时能在 IM 里答审批，可以用部署的默认模式。要不要由 lovia 规定（比如文档里要求），还是完全交给扩展。
4. **如果合并进 main**：`lovia.web.extensions` 作为子模块天然不在 1.0 契约里；还需要在 `stability.md` 的“Not covered”里点名、同步两份 README，并把管理路由列为 UI-internal。只留在分支上则都不需要。

## 11. 实现记录（分支 `exp/web-installable-extensions`）

第 1–3 条按建议实现：只提示重启、名字照旧、IM 权限交给扩展。和正文不一样的地方：

| 正文 | 实现 | 原因 |
| --- | --- | --- |
| 四条管理路由 | 多一条 `POST /api/extensions/resolve`（§6.3） | 确认框要在下载前显示改写后的来源；改写规则只留在服务端一处，不在 JS 里再写一遍 |
| `ctx.api` 没提超时 | 不限读取，连接 10 秒（§3.1） | httpx 默认 5 秒读超时会掐断流 |
| 来源只列了仓库地址和 pip 需求 | 加了 `/tree/<ref>/<path>` 子目录地址，并写明本机归档（§6.1） | Neo 2026-12-11 追加 |
| “一次只跑一个” | 第二个请求直接答 409，不排队 | 页面在操作进行中本来就禁用按钮；排队要多一套等待状态 |
| `customize` 返回“不可用的 agent（如工具重名）” | 检查三样：是同名的 `Agent`、工具名不重复、插件名不重复 | 插件重名会让每一轮 run 在启动时失败（`runtime/loop.py`） |
| `extension.json` 总是存在 | 没有它的目录（手工放进去的）照常加载，只是没有“更新” | 目录就是注册表 |
| `extensions.py` 约 300 行 | 约 680 行（含文档字符串） | 状态计算、更新时换 `site/`、Windows 待删除标记、约束文件，各占几十行 |
| pip 命令行 | 多了 `--no-input --disable-pip-version-check` | 服务进程里没有终端可以回答 |
| 更新“替换 `site/`”、卸载“删除整个目录” | 更新装到 `site.next/`、卸载打标记，都在下次启动生效（§6.2） | 审查发现：运行中替换 `site/`，进程里后续的延迟 import 会读到新代码，新旧混用。Neo 2026-12-11 定 |
| 更新装到 `site.next/`，下次启动删掉 `site/` 再换上 | 2026-12-13：每次安装 / 更新一个新的 `site-…/`，`extension.json` 记当前的；启动时不替换，只尽力删旧的；卸载时标记最后删（§3.2、§6.2） | “立即重启”之后，Windows 上第一个进程一直占着它加载过的 `.pyd`：`rmtree(site, ignore_errors=True)` 删掉一半、`os.replace` 失败，扩展就坏了；卸载则可能先删掉标记再卡住，目录变回“已安装但加载不了”。任何占用（杀毒软件、同一个 home 上的第二个 `lovia web`、换到一半崩溃）都一样。Neo 定 |
| 管理路由的错误码 | 新增 `extension_not_found`（404）、`extension_busy`（409），两份 http-api.md 同步 | 起初借用 `file_not_found` / `file_changing`，语义不贴 |
| 写入拒绝规则“在基线里” | 放在 `PROTECTED_CONFIG` 末尾，`deny`、只管写 | `CREDENTIAL_PATHS` 是读写都拒绝，扩展目录要能读 |
| 只提示重启，没有按钮（§9、§10 第 1 条） | 2026-12-13 加了“立即重启”（§6.4），Windows 一起做，`--readonly` / `--no-workspace` 也有，刷新后回到 Extensions | 没有它，这个功能在体验上不完整；exec 的顾虑逐条核对后只剩 Windows |
| 没有“启用 / 停用”开关（§6.3 原文：排查问题用 `--no-extensions`，不想要就卸载） | 2026-12-20 加了开关 | Neo 定：卸载会删数据，`--no-extensions` 会关掉全部，两样都代替不了“先不用这一个”。`--readonly` / `--no-workspace` 下也能开关，和 MCP 的开关一致：装进来的时候已经被允许过 |
| 安装占着一个请求，卸载前先确认，卸载没加载过的随即删 | 2026-12-20：安装是后台任务（§6.5）；卸载只打标记，行上可以撤销 | 见 §6.5；撤销比确认少打断一次，也真的能挽回 |
| 页面代码在 `settings/` 和 `core/api.js` 里，`main.js` 请求一次列表来判断有没有 | 都在 `static/js/extensions/`；`main.js` 调一次 `initExtensions()`，`settings.js` 引一个 `buildExtensionsPane`，有没有看 `features.extensions` | 和其他功能只剩这两个接点 |

没有实测的：Windows 上的“立即重启”只由 CI 的真实进程测试（`tests/web/test_restart_process.py`）覆盖，`lovia.exe` 下的 `sys.orig_argv` 没有单独验证。那里第一个进程一直活着、占着它加载过的原生模块（`.pyd`）：更新不再受影响（新的 `site-…/` 直接加载，旧的以后再删），卸载的目录要到完整重启后才删干净，只剩 §6.3 末尾那一种不处理的情况。文件被占用时的行为只在单元测试里模拟过（让删除对某个文件失败），没有在真的 Windows 上跑过；pip（而不是 uv）装本地归档只在探针里跑过，测试套件在本仓库的 `.venv`（没有 pip）里走的是 uv。
