# 可安装扩展：1.0 前把作者这条路走通

> 状态：设计定稿，待 Neo 评审 · 2026-12-15 · 范围：`lovia/web`、workspace 的路径保护、core 的审批接缝、`lovia-extensions`、文档与内置 skill。
>
> 行号指向 lovia `036b914d`（v0.9.487）和 lovia-extensions `72928911`。下文用 `ext/` 指后一个仓库的根目录。
>
> 来历：起因是对 DeepSeek Harness 插件生态的调研（自动审批审核、写扩展的 skill、桌面控制）。先由三方（Claude、Fable、astra 6.2）各自独立审计扩展面，Neo 定了方向；本稿由 astra 6.3 独立起草，Fable 对照自己的审计评审，astra 6.3 再审合并方案，最后由 Claude 合成。与原稿不同的决定都已写进正文，末尾「评审记录」列出改了什么、为什么。
>
> 全文只做了代码阅读和只读探针，没有安装包或启动真实服务。标「已探针验证」的结论是实际运行的结果，其余现状判断来自代码阅读。新增的接口、命令和测试均为设计。

## 结论

**一个扩展，从空目录到可以交给别人安装，应当只需要装着 `lovia[web]` 的环境。** 不需要 clone lovia，不需要知道官方扩展仓库的存在，也不需要先把正在开发的代码装进自己的服务器。

这也是验收 AI 作者的标准。给 `lovia web` 里的助手一句「写一个能收藏回答、在侧栏查看收藏的扩展」，它能找到与当前版本匹配的接口，生成独立项目，跑真实服务上的离线测试，最后交给人一个目录。安装仍由人决定。

建议按以下顺序落地：

| 顺序 | 改动 | 对作者新增的东西 |
| --- | --- | --- |
| 1 | 保护默认和自定义 home 下的扩展代码与私有数据；扩展路由先鉴权再读 body | 无 |
| 2 | 把真实 web 服务的测试设施收回 lovia | `lovia.web.testing.serve_extension()` |
| 3 | 直接从项目目录加载，复用已有的进程重载；共用配置与模型，对话存独立数据库 | `lovia web --dev-extension DIR --reload` |
| 4 | 生成能独立运行、测试和打包的项目；在发行包里声明需要的 lovia 版本 | `lovia web init-extension ID`、一个约定的 `host` extra |
| 5 | 扩展贡献 skills，检查会被丢弃的定制和静态资源 | `Extension.skills` |
| 6 | 发审批卡之前询问助手的审批处理器 | `ApprovalRequired.review()`，沿用 `Agent.approval_handler` 和 `"ask"` |
| 7 | 统一连接事件名、公开出站 HTTP 配置、整理稳定性边界和机器可读的契约 | `open`/`close`、`lovia.client_options`、扩充 `lovia web contract` |
| 8 | 作者只有一个文档入口；把写扩展的工作流程随 lovia 一起发布 | `/write-lovia-extension` |

保留[上一轮的设计](web-installable-extensions.md)里最重要的决定：普通 Python 包、一个 entry point、进程内运行、安装到独立目录、重启生效。页面仍用 `window.lovia`，服务端仍用 HTTP API，给助手加能力仍用 `Agent.clone()` 和 `Plugin`。

这一轮不需要新的扩展框架。`Extension` 从六个字段变成七个，`ExtensionContext` 不需要增加服务容器，core 不需要认识 web。

---

## 1. 先核对哪些地方真的缺接口

### 1.1 已探针验证

用仓库的 `.venv/bin/python -B -c …`，只在内存中构造配置、Agent 和脚本模型。没有连接模型或操作真实扩展数据。

| 探针 | 结果 | 对设计的影响 |
| --- | --- | --- |
| `resolve_workspace()` 后对几个虚构路径调用 `policy.decide_path()` | 默认 home 下，`coding`、`trusted` 都允许读 `extensions/x/data/account.json`，拒绝写；放在工作区内的自定义 `custom[1]` home 下，两种模式都允许读写，`readonly` 也允许读 | 需要同时补 home 解析和私有数据保护 |
| 带 `instructions="LOST"`、一个动态片段和一个 `Skills` 的 Agent，经过 `project_agent()`，项目和全局没有 skill 根目录 | 基础指令消失，动态片段仍在，`Skills` 数量从 1 变成 0 | 指令已有正确的追加方式，skills 缺少目录贡献入口 |
| `_check_agent()` 检查替换基础指令、重复 `Skills` | 前者通过，后者报 `plugin name already taken: skills`，`.hint` 为 `None` | 修现有校验即可 |
| 脚本模型调用一个 `permission="ask"` 的工具 | 消费者先收到事件。消费者拒绝后 handler 不运行；消费者不答，handler 返回 `"allow"` 时工具运行；返回 `"ask"` 时得到 `no approver available` | core 已经有「不作决定」的表达，缺的是 web 询问它的时机 |
| 读官方八个项目和模板的 `pyproject.toml`，构造 `EntryPoint` 并检查源文件 | 九个项目均为唯一入口、`src` 布局；八个发行扩展都有 `_check_lovia`。`weixin` 另有 `cryptography`、`segno` 两个依赖 | 测试和开发可以直接读项目；安装器必须继续解析第三方依赖 |
| 调用 `_constraints()` 和 `install_command()`，不执行返回的命令 | 当前环境走 uv。`lovia.__version__` 是 `0.9.487`，`importlib.metadata.version("lovia")` 和约束里的 pin 却是 `0.9.480` | 运行中宿主的版本以代码为准，不能拿发行元数据代替 |
| `resolve_source()` | `./examples/extensions/reading-list` 解析成绝对路径，裸的 `reading-list` 原样返回，含空格的路径被拒绝 | 交付时给明确的本机路径，修掉本地路径含空格的限制 |
| `contract()` | 返回 `version`、`blocks`、`tokens`、`parts`、`messages`、`api` | 目前只能发现页面接口 |

有一处值得订正。`tests/web/test_extensions.py:1224–1231` 明确允许读取的是 `site/mod.py`，没有直接测试 `data/`。后者的可读性是这次另用探针确认的。

### 1.2 按代码阅读

| 需要 | 已有的实现 | 判断 |
| --- | --- | --- |
| 注册页面、命令、消息操作、工具卡 | `docs/en/web-extensions.md:150–385` | 足够。写扩展不需要新的一套页面 API |
| 扩展路由、鉴权、静态文件、生命周期 | `lovia/web/extensions.py:592–666` | 足够。开发和测试应当经过同一条路径 |
| 用服务器配置的模型做一次分类或摘要 | `lovia/web/extensions.py:144–172` 的 `ctx.model()` | 足够。按任务取，不要缓存 Provider |
| 订阅事件并在重连后恢复状态 | `lovia/web/_events.py:34–54` | 足够。统一名称，说明没有 replay |
| 读写扩展私有数据 | `lovia/web/extensions.py:117–118,544–548` 的 `ctx.data` | 足够。修权限，不加存储抽象 |
| IM 接入 | `lovia/web/bridge.py:314–405`，`docs/en/web-bridges.md:82–125` | 足够。不要再造 bot 框架 |
| 给助手追加提示 | `lovia/agent.py:282–284` 的 `with_instructions()` | 足够。错误用法应当尽早报出来 |
| 写一个最小扩展 | `examples/extensions/reading-list/`、`ext/template/` | 例子有了，缺少跟安装版本一起走、能独立测试的起点 |
| 开发时跳过安装 | `lovia/web/extensions.py:527–563` 只从安装目录发现入口 | 真缺口 |
| 在测试中运行一个扩展 | `ext/conftest.py:42–243` 和多份副本 | 真缺口，且已经形成事实上的私有契约 |
| 给助手贡献 skills | `lovia/web/builder.py:383–437` | 真缺口 |
| 审批卡之前自动批准一次 | `lovia/web/supervisor.py:1295–1372` | 真缺口 |

此前的设计里「扩展的行为都用已有接口」仍然成立。下面只补需要宿主配合的部分。

---

## 2. 先把安装目录保护起来

### 2.1 保护什么

现在有两处保护：

- `lovia/workspace/rules.py:192–229` 把默认 home 的 `config.*` 当作凭据，把 `~/.lovia/extensions` 当作禁止写入的配置。
- `lovia/web/builder.py:471–490` 的 `_home_secrets()` 知道真实的 `Deployment.home`，会补上自定义 home 的配置、项目 MCP 决定和文件原件目录。

扩展代码在下一次启动时以 lovia 的身份执行。扩展数据里已经有 Telegram bot token（`ext/telegram/src/lovia_telegram/store.py:1–4,59–68`）和通知渠道的 token、key、webhook URL（`ext/notify/src/lovia_notify/store.py:21,125–126`）。

建议对 Agent 的工作区工具采用下面的规则：

| 路径 | 读 | 写 |
| --- | --- | --- |
| `<home>/extensions/` 整棵树 | deny | deny |
| `<home>/dev-extensions/` 整棵树（§4.2 的开发数据） | deny | deny |
| 扩展项目的开发源码，位于普通工作区 | 按工作区策略 | 按工作区策略 |
| 扩展自己的 Python 代码访问 `ctx.data` | 照常 | 照常 |
| 浏览器访问扩展声明的 `static/` | 仍然公开 | 没有写接口 |

**建议直接拒绝整棵安装树的读写。** 这是本稿比最低要求多收紧的一步，会改变现有 `site/mod.py` 可读的行为。

理由是安装树里除了 `data/`，还有安装来源、旧版本目录、安装过程的临时文件和未来可能增加的状态。把它们逐项列为秘密会让路径策略依赖安装器的磁盘布局。作者要读的源码应在开发目录里。扩展要公开的 skill 由它明确声明，见 §5。

**已定（Neo）：** 助手读不到已安装扩展的源码，这一点可以接受。排查问题看开发目录里的源码。

### 2.2 放在哪一层

1. 在 `workspace/rules.py` 把默认 home 的扩展目录归到读写都拒绝的基线，移除现在 `PROTECTED_CONFIG` 里的那条单独写拒绝。保留能解释原因的错误信息。
2. 在 `_home_secrets()` 里加入实际安装根目录和开发数据根目录。放在默认 home 提前返回之前，与其他 `denied_paths` 一起传递。
3. 取 `expanduser()` 后的绝对、解析过符号链接的路径，对字面路径调用 `glob.escape()`。顺手修正这里另外两处直接拿自定义路径拼 pattern 的代码。需要通配的后缀在转义之后追加。

```python
# 示意
home = deployment.home.expanduser()
extensions = glob.escape((home / "extensions").resolve().as_posix())
own = [
    extensions,
    glob.escape((home / DECISIONS_FILE).resolve().as_posix()),
]
```

实际工程里提取一个私有的字面路径转义函数即可。`policy.py:79–96,122–161` 说明了必要性，路径匹配会展开 `~`、解析真实前缀，再按 glob 匹配。`[1]`、`?`、`*` 都不能原样塞进去。

不在安装器里给每个新扩展逐个注册拒绝规则。目录级保护对尚未安装的 id、安装过程和运行期间的更新同样有效。

### 2.3 检查所有读取入口

这部分容易出现「`read_file` 拒绝了，另一个功能仍然能读」的情况。

- 项目指令读取已经经过 `instructions_policy()`（`builder.py:294–315`）。
- 切换工作区模式经过 `ConfigRuntime.workspace_for()`（`web/config/runtime.py:208–219`），文件浏览器继承 `denied_paths`（`web/workspaces.py:158–196`）。保留这些传递关系，增加回归测试。
- **skill 是需要另外检查的入口。** `DirectorySkillSource` 直接读取本机文件（`plugins/skills/source.py:236–259`），会跟随子目录链接，直接读 `SKILL.md`；Settings 另外扫描一遍（`web/config/skills.py:136–146`）。`Skill.read_file()` 只把附属文件限制在解析后的 skill 目录内（`plugins/skills/model.py:193–196`），管不到发现和正文读取。一个已有的链接目录、链接过去的 `SKILL.md`，或在 Settings 里配成 skill 根的受保护目录，都能把扩展私有数据带进提示词，不需要助手临时建链接。

处理放在 web，core 不加回调：

- `resolve_skills_dirs()` 解析出每个根目录的真实路径后，丢掉落在受保护树（`<home>/extensions`、`<home>/dev-extensions`）里的根，Settings 把它标为被拒绝并说明原因。
- 扫描到的每个 skill 目录和它的 `SKILL.md` 也按真实路径检查一次，落在受保护树里的跳过。这一步复用现有扫描，加在 web 传给 `DirectorySkillSource` 的根目录列表和 `scan_skills_status` 上，不改 core 的读取器。
- 扩展用 `Extension.skills` 声明的根目录是唯一的例外：它本来就在安装树里，只准入这一个声明的子树。
- 助手之后在 shell 里新建的链接不在保证范围内，与今天的 `~/.ssh` 相同（§2.5）。加回归测试覆盖上面三种情况，不做更多。

**扩展 skill 附带的文件。** 扩展的 skill 位于禁读的安装树里，工作区工具读不到它附带的脚本。远程工作区已经有同样的处境和规则（`builder.py:414–421`：用 `read_skill_file` 读，脚本先复制到工作区再运行）。这里不能原样复用那句提示：它说的是远端文件，而 catalog 只支持一条规则（`plugins/skills/catalog.py:172–177`）。改为一句条件化的本地说明，只在存在扩展 skill 时加入：这些 skill 的文件只能经 `read_skill_file` 读取；要运行附带的脚本，先读出来写进工作区。复制只对工具限额内的文本文件可行（`model.py:210–219`、`catalog.py:253–256`），扩展作者文档要写明。不新增脚本运行器。

### 2.4 扩展路由先鉴权，再读 body

`mount()` 把作者自己构造的 router 用 `include_router(..., dependencies=guard)` 挂上（`web/extensions.py:660–662`）。`GuardedRoute` 让依赖先于 body 运行，靠的是路由自己的类（`web/api/routing.py:16–44`）；作者的 router 用的是普通 `APIRoute`，父级依赖要等 body 解析完才运行。astra 用 FastAPI 0.165.1 探针验证过：经过加了 guard 的父 router，顺序仍是先 body 后 guard；即使声明 `GuardedRoute`，再加一个读 body 的 router 依赖，顺序又会反过来。

所以不能靠 route class 修。改为在路由之前鉴权：对 `/ext/<id>/` 前缀（`static/` 除外，它本来公开）加一层很薄的 ASGI 检查，用 lovia API 已有的同一个 guard 判断，失败直接回 401，不读 receive 通道；通过后照常交给扩展的 router，作者的依赖和自定义路由行为都不变。测试仿照 `tests/web/test_auth.py:136–219`：被拒的请求配一个读了就失败的 receive 通道，覆盖嵌套 router 和读 body 的依赖。

静态资源同样要检查目录边界，见 §5.3。

### 2.5 能保证到哪里

沿用[工作区权限设计](permissions.md)的信任边界。

路径规则对工作区 session 的文件操作生效，shell 守卫只能检查它看得见的路径。一个可以执行任意 Python 的进程，或者一个已经安装的扩展，本来就具有运行账户的权限。不能把上述修改宣传成沙箱。

远程工作区沿用 `web/workspaces.py:477–511` 的策略传递，规则由远端 session engine 在远端解释。服务器上的扩展和 skill 仍在服务器一侧处理，不把服务器文件交给远程工具。

**#905 单独处理。** 本文不设计 loopback API 的鉴权改造。在它解决之前，不能假设助手没有调用本机管理 API 的能力。写扩展的 skill 必须明确禁止使用这条路完成安装，且不能把这句提示当作权限保证。

---

## 3. 一个能给第三方用的测试入口

### 3.1 为什么这部分值得收回 lovia

`ext/conftest.py` 的 243 行里，真正属于扩展作者的是「给模型几轮回答，发一条消息，检查自己的路由」。

其余部分涉及：

- 改 `HOME`、清理模型和服务器环境变量（`:30–62`）。
- 继承 `ScriptedProvider`，改 `_script`、`_pop`，识别 `TITLE_INSTRUCTIONS`，替换 `provider_from_string`（`:90–133`）。
- 手写 `.dist-info`（`:142–154`）。
- 替换 `cli._listen`、管理 uvicorn 和 SSE 的退出（`:167–243`）。

`ext/telegram/tests/conftest.py:124–258`、`ext/todos/tests/conftest.py:57–169`、`ext/snake/tests/conftest.py:59–142` 各自还有类似实现。lovia 自己的 `tests/web/test_extension_events.py:24–55` 也有同样的接线。

任何一个内部名称变动都可能变成八个扩展的维护工作。这个问题很难用十行优雅的用户代码解决。

### 3.2 对外只给一个 async context manager

新增 `lovia.web.testing`。和已有的 `lovia.testing` 分开，后者继续保持 core 可用。

```python
from pathlib import Path

from lovia.testing import ScriptedProvider, call, text
from lovia.web.testing import serve_extension


async def test_take_note(tmp_path: Path) -> None:
    model = ScriptedProvider([
        call("notes_add", {"text": "buy milk"}),
        text("Noted."),
    ])

    async with serve_extension(
        Path(__file__).parents[1],
        model=model,
        root=tmp_path,
    ) as web:
        response = await web.client.post(
            "/api/chat", json={"message": "记下买牛奶"}
        )
        response.raise_for_status()
        assert response.json()["output"] == "Noted."

        notes = await web.client.get("/ext/notes/notes")
        assert notes.json() == ["buy milk"]
```

建议签名：

```python
@asynccontextmanager
async def serve_extension(
    project: str | Path,
    *,
    model: Provider | None = None,
    root: str | Path | None = None,
    token: str | None = None,
    prepare: Callable[[Path], None] | None = None,
) -> AsyncIterator[ServedExtension]: ...
```

`ServedExtension` 是一个小的 frozen dataclass：

| 字段 | 用途 |
| --- | --- |
| `client: httpx.AsyncClient` | 指向测试服务，鉴权已配好，可读真实 SSE |
| `url: str` | 给 Playwright 等浏览器测试使用的服务地址，不包含凭据 |
| `workspace: Path` | 测试工作区，放一个文件、检查工具的副作用 |
| `data: Path` | 此次扩展的 `ctx.data`，检查持久化和迁移 |

不把 `app.state.deps`、`Extensions`、`RunSupervisor` 或配置对象放进返回值。作者通过 HTTP 和扩展自己的数据目录观察行为。

- `model=None` 使用空的 `ScriptedProvider`，可以测纯页面和路由，意外发起的模型调用明确失败。
- `root=None` 创建临时目录，退出时清理。指定 `root` 时只在其下创建测试用的独立目录，退出保留，同一个 `root` 再进入即可测重启。
- 明确拒绝把现有的生产 home 当作测试根。测试目录不参与普通扩展发现。
- `token` 省略时生成测试专用随机 token，显式传入便于浏览器登录和未鉴权测试。测试服务只监听 loopback。
- `prepare(data)` 在调用扩展的 factory 之前运行，参数就是这次的 `ctx.data`。Telegram、微信要在启动前写好账号（`ext/telegram/tests/conftest.py:300–308`、`ext/weixin/tests/conftest.py:57–74`），这是它们需要的唯一一个钩子。要预置配置或 SQLite 记录的测试（如 `ext/usage/tests/test_page.py:69–72,157–181`）用「进入一次、写好、退出、同一个 `root` 再进入」的重启方式，或保留在各自仓库的私有 fixture 里。
- 加载、挂载、`customize` 或 lifespan 启动失败，进入 context 时就抛出带扩展 id、阶段和 `.hint` 的错误。不能让一个扩展都没加载的服务通过测试。lifespan 启动后要再看一次记录下来的扩展错误：`_contained()` 会把失败吞掉，只记在状态里（`extensions.py:919–932`）。

### 3.3 如何实现

**测试真实应用，替换模型这一项输入。**

抽出普通启动、源码开发、测试共同使用的内部构建路径。这里已有清楚的分界：

```text
发现一个扩展
    → 调 factory(ctx)，校验 Extension
    → app_options()
    → default_app(...)
    → mount(app)
    → lifespan
```

见 `web/extensions.py:512–563,592–666`、`web/__main__.py:805–836`。

测试在这条路径上做三件额外的事：

1. 用内部的 Provider 注入点给 `ConfigRuntime.build()` 提供测试模型，启动和 Settings 重建共用它（`web/config/runtime.py:165–200`）。不需要公开 `default_app(testing=True)`，也不需要给作者提供可修改全局 provider 注册表的 API。
   - 只注入 Provider 不够：配置为空时根本不构建 agent（`default.py:163–171`，astra 经 `ModelRuntime.serveable()` 确认）。测试 home 里预置一份合成的、有效的模型 profile，注入点替换它解析出的 Provider。
   - 备用 profile 和 vision 有各自的构建路径（`config/models.py:218–230`、`builder.py:234–252`），都要经过同一个注入点，保证 Settings 重建时也不会实例化真实 Provider。
2. 测试配置关掉标题生成、全局 skills、外部搜索、官方扩展目录的联网获取（`extensions.py:754–767`）、自动更新等无关的外部请求。`roles.aux=False` 已经能关标题（`web/api/deps.py:822–830`），不再比较提示词内容。`ctx.model()` 在没有 aux 时是否回到测试用的 chat Provider，实现时要验证，不能只看代码就认定。
3. 用预先绑定到 `127.0.0.1:0` 的 socket 启动 uvicorn，把实际端口交给 `ctx.api`。不要先找空端口、关掉 socket、再重新绑定。

真实监听有成本，值得付。`ctx.api` 要读 `GET /api/events` 和流式对话，普通的内存 ASGI transport 不具备这里需要的流式行为。上一轮设计的 §3.1 已经记录过这个选择。

退出时关闭测试客户端、结束长连接、让 lifespan 退出、等待服务器任务，并在失败路径上也归还 socket、环境变量和导入路径。对 uvicorn 和 sse-starlette 的版本差异，最多留一处内部适配和一组测试。尤其要覆盖连续两次启动，不能让上一次的退出状态结束下一次的 SSE。

测试环境隔离要如实说明：

- 测试助手的模型、配置、home、workspace 都是独立的。
- 框架不读取开发者已有的扩展、全局 skills 和生产模型配置。整个测试离线可跑，这一点写进作者文档，作为承诺。
- 扩展自己写的出站请求仍由作者 mock。Telegram、微信的假服务留在扩展仓库。
- 同一 Python 进程一次只运行一个这样的测试服务。当前 `ConfigRuntime` 本来就有进程级代理设置（`web/config/runtime.py:126–139`）。测试并行用独立进程。
- 重进 context 模拟服务重启、复用数据，不承诺在同一个解释器里卸载并重新导入任意 Python 模块。测试真正的模块重载用子进程。

### 3.4 哪些测试工具不加

现有 `ScriptedProvider` 已经能给出 `text()`、`call()`、`batch()` 和 `calls`（`lovia/testing.py:48–98,156`）。

建议只补两个小能力：

- `ScriptedProvider.extend(turns)`，允许在服务启动后追加脚本。
- `ScriptedProvider.entries`，按调用保存 `TranscriptEntry` 的快照。已有 `calls` 是折叠后的 `Message`，`todos` 和 IM 扩展确实会检查原始输入（`ext/todos/tests/test_app.py:64–135`）。

暂停某一轮等测试放行的 `Gate`，先留作一个基于 `asyncio.Event` 和公开 `Provider.stream()` 的测试配方。不要把一个扩展仓库所有 fixture 的习惯都变成 1.0 契约。

`serve_extension()` 不依赖 pytest。官方仓库可以继续用几行 fixture 让已有测试逐步迁移，第三方也可以用标准库 `unittest.IsolatedAsyncioTestCase`。

---

## 4. 源码开发和脚手架

### 4.1 本地项目就是开发入口

```bash
lovia web --dev-extension ./notes --reload
```

只支持一个显式给出的本地 Python 项目。读它的 `pyproject.toml`：

```toml
[project]
name = "lovia-notes"
version = "0.1.0"

[project.entry-points."lovia.web.extensions"]
notes = "lovia_notes:extension"
```

九个现有项目都符合这种形式。lovia 自己的 `examples/extensions/reading-list/pyproject.toml:5–16` 用平铺布局，因此支持两种：

```text
notes/src/lovia_notes/__init__.py
notes/lovia_notes/__init__.py
```

统一成一个内部的入口描述，来源只有两种：

| 来源 | 入口从哪里来 | Python 从哪里导入 |
| --- | --- | --- |
| 已安装 | `distributions(path=[site])` | 选中的 `site-…/` |
| 项目目录 | `pyproject.toml` 的静态 entry point | `src/` 或项目根 |

两者最后都构造 `importlib.metadata.EntryPoint`，经过同一个 factory 调用、版本判断、资源校验和挂载流程。没有 `.dist-info` 的时候也无需伪造一份。

源码模式的边界：

- 要求静态的入口、包名和版本。动态生成元数据、自定义 `package-dir` 映射等项目仍可打 wheel 后按正常方式测试。
- 按现有 `_check_id()` 校验入口 id（`extensions.py:394–400`）。一个项目在这个组里只有一个入口。
- 只从指定的源码根加载入口模块，**检查放在 import 之前**：`EntryPoint.load()` 一调用就会执行模块代码，事后再看来源已经晚了。把源码根（`src/` 或项目根）加到 `sys.path` 末尾，然后对入口的顶层包做一次 `importlib.util.find_spec()`。它的 `origin` 不在源码根下（另一份安装截获了导入），或 `sys.modules` 里已经有来自别处的同名模块，就报错并给出 `.hint`，不执行任何扩展代码。通过之后才 `load()`。只做这一项检查。不要靠 `sys.path.insert(0, project)` 让项目覆盖宿主的 `lovia`。
- 不执行构建后端，不调用 pip 或 uv，不自动装缺失依赖。缺什么就指出来。
- Python 3.11+ 用 `tomllib`，3.10 在 `web` extra 加条件依赖 `tomli`。`dev` extra 和 CI 同步。

这部分先为测试工具实现，CLI 只多一个使用者。

### 4.2 开发运行与正式运行分开

`--dev-extension` 的语义是这一次进程运行指定的源码。它不改变安装状态。

**已定（Neo）：共用配置和模型，对话存独立的数据库。** 预览要能直接对话、试工具，所以沿用正常的 home 和其中的 `config.json`；但开发进程不能和正式服务共用 `lovia.db`。原因是每次启动都会把库里所有 `running` 的记录标成 `interrupted`（`api/deps.py:283`、`store.py:2459–2482`：它假定启动时库里还在「运行」的，只能是上一个进程留下的），而且每个进程都会启动自己的调度器（`deps.py:289`）。共用一个库，开发进程一启动就会打断正式服务里正在跑的对话，定时任务还会执行两遍。换个端口隔离不了这些。

| 项 | 行为 |
| --- | --- |
| 配置、模型、Settings | 沿用正常 home 的 `config.json`。在开发进程的 Settings 里保存，改的也是这份，横幅和文档说明这一点 |
| 对话、运行记录、定时任务 | 存 `<home>/dev-extensions/lovia.db`，与 `<home>/lovia.db` 分开。开发进程里看不到平时的对话，这是有意的代价 |
| `ctx.data` | `<home>/dev-extensions/<id>/`，不复用同 id 的正式数据（例如正式的 bot token），由 §2 一并保护。两个同 id 的项目共用这一份，文档写明 |
| 扩展 | 只加载指定项目，不加载已安装扩展，也不对安装树做任何清理（`site-…` 的修剪等） |
| Settings → Extensions | 只列这一个开发来源及其版本、错误；安装、更新、卸载和立即重启都拒绝，页面上相应的按钮不显示（`extensions-pane.js:110–113`） |
| 监听 | loopback，独立端口（正式服务通常占着默认端口），启动横幅标明正在执行源码 |
| `--app`、`--no-extensions` | 与 `--dev-extension` 互斥，包括从 `LOVIA_APP` 取得的应用 |

数据目录在调用 factory 之前建好，`protect_home()` 也要在那之前运行（`config/storage.py:162–195`）。

开发源码仍以运行账户的权限执行。运行这个命令意味着信任这个目录及其后续改动。不要给一个正在运行、能改同一源码目录的 Agent 自动开启这条通路。

### 4.3 复用 `--reload`

现有重载具备全部必要的进程管理能力（`web/__main__.py:643–700`，`web/_uvicorn.py:37–49`），只是限制在 `--app`（`__main__.py:763–771,864–875`）。

放开到 `--dev-extension`：

- 默认监听项目目录。Python 和 `pyproject.toml` 变化重启 worker，`--reload-dir` 仍可显式补充。uvicorn 的过滤默认只看 `*.py`，astra 探针确认它忽略 `pyproject.toml`，所以要显式加上这条 include（现有配置见 `__main__.py:672–682`）。
- JS、CSS 改完刷新页面即可。`extensions.py:463–471` 已经给静态文件设置了 `no-cache`。静态入口列表发生变化仍需重建应用。
- 沿用 `--app --reload` 现有的做法：父进程构建一次应用，只为检查并打印一次（`__main__.py:660–663`），lifespan 只在 worker 里运行，后台任务不会启动两份。
- **因此扩展的 factory 可能被调用不止一次。** 作者文档写明 factory 的生命周期：factory 只构造 `Extension`，后台任务、外部连接和不可逆的数据迁移一律放进 `lifespan`。
- 子进程通过已有的 handoff 机制取得参数和 token。每一轮重建都重新读项目。
- 重载时中断正在进行的对话，和 `--app --reload` 一样明说。
- 自动重载会执行源码目录里的任何改动。文档醒目地提示：开着 `--reload` 时，能改这个目录的人和助手，都等于能在 lovia 进程里运行代码。

不做进程内热替换。Python 的模块缓存、注册过的路由、旧工具闭包和后台任务都使得卸载比重新启动复杂得多。

### 4.4 `init-extension`

```bash
lovia web init-extension reading-list
```

默认创建 `./reading-list/`，可用 `--dir DIR` 指定目标。生成：

```text
reading-list/
├── pyproject.toml
├── README.md
├── .gitignore
├── lovia.d.ts
├── src/
│   └── lovia_reading_list/
│       ├── __init__.py
│       └── static/
│           └── view.js
└── tests/
    └── test_extension.py
```

沿用 `web/scaffold.py:132–161,235–245` 的实现习惯。先计算全部目标，检查完冲突再写，不覆盖已有文件。类型声明取自当前安装的 `lovia.d.ts`，以后可用已有的 `init-ui DIR --types` 刷新（`:272–296`）。

脚手架的 id 使用现有 `_check_id()`，再检查能否无歧义地生成有效的 Python 包名和发行包名。比如连字符换成下划线，模块带 `lovia_` 前缀。对尾随连字符等不适合作为发行包名的 id 给出提示。

内容以 `ext/template/` 的一个工具、一个路由、一个页面为起点，做以下调整：

- 工具名带扩展前缀，所有 URL、view id、CSS 前缀由同一个 id 生成。
- 页面用 `lovia.registerView()`、`lovia.fetch()`、`textContent` 和 `render` 返回的清理函数。
- 示例不依赖前端构建工具，不要求作者理解 Preact。
- 工具写 `ctx.data`，展示最小的并发安全读写方式。不要把多任务下会丢写入的 JSON read-modify-write 当作推荐代码。
- 明确列出 `static` 和可选 `skills` 的 package data。模板测试实际请求资源。
- 有自己的测试、Python 版本、ruff 和测试配置。默认测试用标准库 async test case 和 `serve_extension()`，已有 pytest 的项目也能运行。
- README 给出测试、源码预览、打包、交付和版本声明，删掉所有关于父仓库 `conftest.py`、`known-first-party` 和 `catalog.json` 的要求。

`ext/template/README.md:5–18` 中的复制、全局改名、修改父配置、安装后试用四步可以全部删掉。官方扩展仓库的模板改成一段调用脚手架的说明，避免出现两份会逐渐不同的代码。

**脚手架还要打印当前解释器可直接运行的测试命令。** 例如：

```text
Created reading-list/

    cd reading-list
    /…/bin/python -m unittest discover -s tests

Preview:

    lovia web --dev-extension . --reload
```

这里的解释器来自 `sys.executable`，按平台正确引用。`uv tool`、pipx 安装的 `lovia` 经常和终端里的 `python` 不在同一个环境里。这个小细节直接决定助手能不能在没有额外安装操作时完成测试。

---

## 5. `Extension` 只加一个字段

### 5.1 贡献 skills 目录

```python
from pathlib import Path

from lovia.web.extensions import Extension, ExtensionContext


def extension(ctx: ExtensionContext) -> Extension:
    return Extension(
        skills=Path(__file__).parent / "skills",
    )
```

```text
lovia_reports/
├── __init__.py
└── skills/
    ├── monthly-report/
    │   └── SKILL.md
    └── reconcile/
        ├── SKILL.md
        └── references/
            └── format.md
```

```python
@dataclass(frozen=True)
class Extension:
    # 现有六个字段
    ...
    skills: Path | None = None
```

一个目录足够容纳任意多个 skill。复用现有的 `SKILL.md` 格式、渐进加载、`load_skill`、`read_skill_file` 和同名处理，不接受第二个 `Skills` 实例、`SkillCatalog`、自定义优先级或每个 skill 一段 Python 注册代码。

根目录不存在、不是目录、越出扩展包的允许范围，扩展加载失败。单个 `SKILL.md` 的解析错误仍沿用现有的按 skill 隔离行为，由 Settings 报出来。

### 5.2 始终只有一个 `Skills` plugin

当前 `resolve_skills_dirs()` 先项目后全局、按真实路径去重（`web/config/skills.py:56–86`）。`DirectorySkillSource` 按根目录顺序取第一个同名 skill（`plugins/skills/source.py:131–145,194–236`）。

把来源顺序补全：

```text
当前项目的 .agents/skills/
    ↓
Settings 里的全局目录，按用户排序
    ↓
lovia 随包提供的内置 skills
    ↓
扩展的 skills，按扩展 id 排序
```

**扩展优先级最低。** 不允许扩展抢占项目、用户或 lovia 自己的 skill。扩展之间仍沿用现有加载顺序（`extensions.py:441–452`）。

内置 skill 也可以被项目或用户覆盖。Settings 要能看出这一点，不能让作者以为当前生效的一定是 lovia 随包提供的版本。

实现上让 `Extensions.app_options()` 传入一组由宿主持有的额外 skill 根目录，带来源 id。`ConfigRuntime` 保存它们，交给同一个目录解析函数：

```text
Extensions
  → default_app
  → ConfigRuntime
      ├── build_agent
      ├── project_agent
      ├── remote_agent
      └── scan_skills_status
```

此处用一份内部的不可变记录即可，例如 `(kind, id, path)`。不要做成公共注册表，也不要把安装目录写进 `config.json`。

具体要覆盖：

- 启动构建 `builder.py:531–537`。
- 父助手和后台子助手 `builder.py:560–596`。
- 每次切换本地项目 `builder.py:383–411`。
- 远程聊天 `builder.py:424–437`。跳过项目根，保留全局、内置和扩展根，继续使用 `REMOTE_SKILL_RULES`。
- Settings 保存后的重建 `config/runtime.py:165–235`。
- 没有模型、没有项目、`--no-workspace` 等分支，目录来源依然可解释。

`_with_skills()` 仍负责把目录合成唯一的 `Skills`，放在 Workspace 后面。无需让它猜测一个扩展私下创建的 `Skills` 应该如何合并。

Settings → Skills 的已有报告包含 `kind`、`path`、`exists`、`shadowed` 和解析问题（`web/config/skills.py:89–160`）。增加 `builtin`、`extension` 两种来源和可选的 `extension_id`：

```text
全局目录
  ~/.agents/skills                   4 个

随 lovia 提供
  write-lovia-extension             1 个

扩展 · reports
  monthly-report
  reconcile                         已被前面的同名技能覆盖
```

这些根目录不可排序、不可在这里移除，扩展的去留由 Settings → Extensions 管。页面当前给每个根都显示删除操作（`static/js/settings/skills-pane-view.js:120–129`），需要区分来源。

项目自己的 skill 仍随聊天变化，不假装在全局 Settings 里知道每个项目的覆盖情况。`GET /api/skills` 继续从有效 Agent 的 catalog 取实际结果（`web/api/agents.py:110–135`），斜杠菜单不再另算一遍。

### 5.3 `customize` 保留，错误提前到构建时

`customize` 仍为 `Agent → Agent`。作者已经会写：

```python
def customize(agent: Agent[Any]) -> Agent[Any]:
    return agent.clone(
        tools=[*agent.tools, my_tool],
    ).with_instructions(lambda ctx: "Use my_tool for …")
```

这是当前代码就支持的用法。`ext/todos/src/lovia_todos/app.py:289–290`、Telegram 和微信也已经通过 `clone(plugins=...)` 接入。

补强 `extensions.py:942–955` 的 `_check_agent()`，并让 `default_app(customize=)` 共用其中涉及宿主所有权的检查。

| 问题 | 处理和 `.hint` |
| --- | --- |
| 返回的不是 Agent，或换了名字 | 保留现有检查，提示 `agent.clone(...)` |
| 替换了基础 `instructions` | 报错，提示 `agent.with_instructions(fn)`；基础指令来自 Settings 和项目 |
| 添加、删除或替换宿主管理的 `Skills` | 报错，提示 `Extension(skills=...)` |
| 替换或移除宿主管理的 Workspace（按对象身份检查，也覆盖没有 workspace 的情形） | 报错，提示保留原插件；需要自定义工作区的应用用 `create_app()`。移除 workspace 今天会让应用构建直接失败（`app.py:602–611`）。不检查插件之间的依赖顺序 |
| 重名工具或插件 | 指出名称、扩展 id 和 Agent 名，提示加扩展前缀或复用已有插件。core 的 `MCP` 默认名为 `"mcp"`，与 Settings 的 MCP 插件同名（`plugins/mcp.py:1052`、`web/mcp.py:372`），这种情况提示传 `name=` |
| 第二个扩展覆盖已设置的 `approval_handler` | 报错，指出已有处理器；每个 Agent 只有一个决定入口 |
| 声明了不存在的脚本、样式 | 加载失败，指出缺少的相对路径和 package data 的配置位置 |

基础指令在 `builder.py:394–398,434–436` 被明确替换。检查应在第一次构建时发生，即使当前聊天恰好没有目录，避免一份代码换个项目才失效。

`Agent` 仍遵守不可变约定，但约定挡不住失误：`clone()` 只浅替换字段（`agent.py:351–358`），astra 复现过一个失败的 `customize` 在原 Agent 上留下了 `append()` 进去的工具（经 `extensions.py:626–638`）。所以调用每个扩展的 `customize` 之前，先浅克隆一份并复制 `tools`、`plugins` 等可变列表，几行代码。不要为此实现通用对象图比较或深复制 Provider。

重名校验只承诺能从当前 Agent 静态看见的名称。`Plugin.setup(ctx)` 才创建的工具仍由现有运行时检查，不能为了加载时校验提前打开有副作用的插件。

**资源检查**放在 `extensions.py:554–560`。`scripts`、`styles` 中的每个成员解析后必须是 `static` 下的普通文件，一条规则就涵盖绝对路径、`..` 和目录。检查声明的文件即可，不解析 ES module 的 import 图，也不另写符号链接和 URL 写法的规则。

`static` 是公开目录，不能指向 `ctx.data`，也不应通过父目录把 `data/` 一起公开。

错误处理仍按当前的 `extensions.py:619–640` 分层：

- `load` 失败跳过该扩展。
- 某个 `customize` 失败，保留它之前的 Agent，继续后面的扩展，在 Settings 显示具体错误。某个扩展坏了不能让整台服务器保存不了配置。
- 测试入口对上述错误直接失败。

---

## 6. 审批 reviewer

### 6.1 现有顺序与目标顺序

core 的顺序是正确的（`runtime/tool_calls.py:288–399`）：

```text
工具 permission + tool guardrails，取最严格者
    deny  → 拒绝
    allow → 执行
    ask   → yield ApprovalRequired
                ↓ 消费者没有决定
             agent.approval_handler
                ↓ 仍然没有决定
             拒绝
```

工具 guardrail 只能加严（`guardrails.py:20–24`）。用它来批准一个 `ask` 会破坏这个性质。

交互式 web 中，`RunController` 在 `yield` 期间就决定了请求，或停下来等人决定（`supervisor.py:1295–1372`）。core 接着执行时 Future 已经结束，handler 没有机会运行。

目标是只改变 web 作为消费者时的处理顺序：

```text
ApprovalRequired
    ├── 正在停止或被新消息打断 → 沿用停止语义
    ├── 暂停期间已有人的答案   → 用人的答案
    ├── 已有 grant 覆盖全部范围 → 沿用 remembered
    ├── reviewer 批准一次       → 执行，记录 reviewer
    └── 其余                     → 原有审批卡、等待、暂停、续跑
```

不增加 `Extension.reviewer`，不增加一种 guardrail，不增加第二套审批事件。

### 6.2 core 已有 `"ask"`，把含义说准确

`agent.py:56–70,159–165` 已经把 `ApprovalDecision` 定义为 `bool | Decision | Approval`。`runtime/tool_calls.py:622–639` 对 `"ask"` 的处理是直接返回，不解决 Future。

保留 `"ask"`，把文档改成：

> `"ask"` 表示本处理器不作决定。询问它的一方继续自己的审批流程。没有其他审批者时，调用按默认规则被拒绝。

今天的注释说它会把请求交还给 streaming consumer，容易让人以为 core 会再次发出事件。实际顺序没有第二次 `yield`，探针已经确认。

两种调用场景的解释为：

| handler 返回 | 普通 core 的最终处理器 | web 发卡之前的 reviewer |
| --- | --- | --- |
| `"allow"`、`True`、`Approval(True)` | 批准 | 批准本次 |
| `"ask"` | 不作决定，最后无人回答则拒绝 | 给人看卡片 |
| `"deny"`、`False`、`Approval(False, reason)` | 拒绝 | 不采纳，给人看卡片 |
| 非法值或异常 | 按现有逻辑失败关闭 | 记录诊断，给人看卡片 |
| 超时 | 保持 core 现有行为 | 给人看卡片 |

规范的 reviewer 只返回 `Literal["allow", "ask"]`。保留 core 已支持的明确肯定值，不能对任意对象做 `bool(result)`。

不加 `None`、`"defer"`、`"review"` 等同义答案。

### 6.3 缺的接缝是当前 `RunContext`

不能在 `supervisor.py` 直接拼一个 `RunContext` 给 handler。实际上下文里有当前 transcript、workspace session、turn、调用方 deps、取消信号等（`run_context.py:64–125`）。`RunHandle` 也没有公开整个运行状态（`runtime/result.py:91–103`）。

做法仿照已有的公开方法 `ApprovalRequired.recheck()`：core 在构造请求时绑定一个私有回调（`events.py:305–333` 的 `_judge` 就是这样接的），对外是一个**公开方法**：

```python
class ApprovalRequired:
    async def review(self) -> Literal["allow", "ask"]:
        """Ask the agent's approval_handler about this request, for advice
        only: "allow" means approve this one call, "ask" leave it to a
        person. Settles nothing."""
```

```python
# 示意：runtime/tool_calls.py ~342–352，省略类型和异常处理
request = ApprovalRequired(
    call=call,
    reason=verdict.reason,
    scopes=verdict.scopes,
    _channel=self.approvals,
    _judge=judge,
    _review=review if handler is not None else None,
)
```

**已定（Neo）：公开。** 用它的不只是 web：任何自己驱动 `Runner.stream()`、拿到 `ApprovalRequired` 后要决定弹不弹自己的审批界面的一方（自建服务、命令行程序、IM 桥接应用）都要先问一下审核员。没有公开方法，它们只能各写一份私有接线。它和 `recheck()` 是同一类东西：都是「对这个请求再问一次」，形状对称。插件不消费事件流，它通过 `approval_handler`（在 web 里经 `customize`）**提供**审核员；事件的消费方**调用** `review()`。

契约：

- 只给建议，不解决 channel。最后由调用方 `approve()` 或发自己的审批界面。
- 回调捕获这个 run 的 handler 和真实 `state.run_ctx`，交给 handler 的是一份脱开 channel 的请求视图：`call` 用 `dataclasses.replace()` 复制（`messages.py:21–29`），`reason`、`scopes` 不变，不带 `_channel`、`_judge`、`_review`。handler 在这条路径上误调 `approve()`、`reject()`、`suspend()` 会报错，按失败处理。现有的三个方法直接解决底层 channel（`events.py:335–358`），把原始请求交出去，「只批准一次」「超时交给人」就无从保证。
- 只有明确的批准才是 `"allow"`：`True`、`"allow"`、`Approval` 且 `approved is True`。拒绝、`"ask"`、非法值、异常、没有 handler，一律是 `"ask"`。不能对任意对象做 `bool(result)`。
- **问过一次就不再问。** 今天只要 Future 没被解决，core 的兜底就会再调一次 handler（`tool_calls.py:353–375`），astra 复现过这次重复调用。调用过 `review()` 的请求做个标记，core 的兜底跳过 handler；调用方没有解决请求时，照旧是「没有审批者 → 拒绝」。文档要求调用方在继续拉取 stream 之前把请求解决或挂起，`handle.approvals.is_pending()`（`approvals.py:177–179`）可用来检查。
- hooks 先于消费方收到真实事件（`runtime/loop.py:1793–1800`），这一点不变。

core 原有的最终 handler 路径仍接收真实事件，保留已有的 `request.suspend()` 用法。两处复用同一份调用和结果规范化代码，web 不另写一套字符串、布尔值和 `Approval` 的解释。无需公开 `RunHandle.state`，无需让 core 导入 web。

### 6.4 谁拥有决定权

**始终由 supervisor 对原始事件作决定。**

建议把 `supervisor.py:1295–1372` 的分支抽成一个私有 async 方法，在完成 `_granted()` 之后、创建 `ApprovalAsked` 之前插入 reviewer。

1. 没有 handler，完全走现有路径。
2. 有 handler，`await ev.review()`，限时 **10 秒**（模块内常量，不进 Settings）。3 秒太短：一次辅助模型调用经常超过 3 秒，那样卡片多半还是会弹出来，功能看起来像坏了。
3. 明确批准时，做完下面的复核，`ev.approve()`，调用现有 `_settled()`。
4. 其他结果走现有的 `ApprovalAsked`、`pending_approval`、`_await_approval()`。卡片自己的倒计时从这时开始。
5. 只有在 supervisor 已经解决、挂起或取消原始事件以后，才继续拉取 core 的 stream。

**等待要同时响应 Stop 和 Send now。** 这两者走的不是一条路：Stop 是 `CancelToken.cancel()`，Send now 是 `Mailbox.interrupt()`，后者不会触发取消信号（`supervisor.py:589–617`，astra 实测确认）。只和取消信号赛跑，Send now 叫不醒这段等待。做法照 `runtime/loop.py:1366–1375`：在一个本地 task 里运行 review，同时注册这两个现有的唤醒回调，和截止时间一起赛跑，`finally` 里注销回调。迟到的结果直接丢弃：它拿不到真实 channel，也没有登记过可回答的审批项。

**等完要复核权限有没有变。** 查已记住的授权之后，现在只检查「已停止」和「Send now」（`supervisor.py:1316–1346`），没有检查权限模式是否切换过；`retune()` 替换 `ctrl.binding` 后只重判已经发出的卡片（`:622–644,2263–2265`）。查授权和 review 期间切换模式，过期的批准会照样生效。**这个漏洞在已记住的授权那里今天就存在**，一并修：

- 查授权之前记下 `ctrl.binding`，之后每次 await（包括 `recheck()` 本身）都按对象身份比较一次，以覆盖连续多次切换。
- binding 变了，丢弃旧的授权结果和审核建议，用 `recheck()` 重判，直到稳定。新模式明确允许或拒绝时按 `policy` 结算，仍为 `ask` 时用新的 reason 和 scopes 发卡。
- 结算前最后确认：没有停止、没有中断、请求仍待处理（`is_pending()`）。
- 暂停后带着人的答案恢复时，先消费 `_answers`，审核员不能推翻人已经作出的选择。

这些复核和查授权共用一段代码，不在 controller 上新增复核期专用的状态，也不引入通用的审批状态机。

**同步的 handler 直接调用，和 core 一样**（`tool_calls.py:355–357`）。不放进工作线程：那会改变碰到事件循环相关状态的 handler 的语义。代价是阻塞的同步 handler 会让 10 秒的限时失效，并卡住服务。作者文档写明：限时只对 `async def` 审核员成立，推荐 async；审核员只做判定、无副作用，网络调用自设超时。不把超时承诺扩大到恶意扩展。

`POST /api/chat` 的阻塞路径明确设置 `await_approvals=False`（`web/api/chat.py:233–276`）。它没有一个等待中的人，保持原有 core 语义。扩展作者因此也要用 `"ask"` 表达不确定，不能指望阻塞调用弹出一张审批卡。正常交互式对话、可发卡的定时任务和后台子任务则使用上述 web 流程。

### 6.5 记录谁批准的

使用已有事件：

```json
{
  "id": "call_17",
  "approved": true,
  "cause": "reviewer"
}
```

这是 `approval_resolved`，不先发 `approval_required`，不伪造一个 `granted: true`。

`_settled()` 已经负责广播和保存（`supervisor.py:742–778`）。历史记录为：

```text
outcome = "approve"
cause   = "reviewer"
reason  = ""
```

需要同步修改：

- `web/sse.py:133–142,291–304`。
- `web/store.py:652–675` 和 `web/schemas.py:684–701`。
- `static/js/chat/chat.js:931–950` 的实时显示。
- `static/js/chat/approvals/approvals.js:216–270` 的历史徽标和说明。
- `docs/{en,zh}/http-api.md` 的帧和聊天历史契约。

SQLite 的 `cause` 本来就是文本（`store.py:419–421`），不用迁移表。

页面显示「审查器批准了本次调用」。不能显示「你批准了」、不能显示「已记住」。不写 grants，不触发记住授权的 HTTP 分支，不进入可点击的审批列表。Bridge 已经区分 `approval_required` 和 `approval_resolved`（`bridge.py:846–861`），测试保证没有先发给 IM 再撤回的卡片。

**页面要为审核员的批准新建一条记录。** 没有先发 `approval_required`，`chat.js:725–729` 的重置就不会发生；同一个 call id 在后面的轮次被复用时，`:852–854,935–949,2064–2067` 会把上一次已用掉的批准标记带回来。收到 `cause: "reviewer"` 的 `approval_resolved` 时新建一条，测试覆盖跨轮次、跨重连复用 call id 的情况。

历史记录沿用当前的保留规则和尽力保存语义。它能解释一次工具调用如何获准，不是独立的审计系统。

### 6.6 作者写的代码

```python
from typing import Any, Literal

from lovia import Agent, RunContext
from lovia.events import ApprovalRequired
from lovia.web.extensions import Extension, ExtensionContext


async def review(
    request: ApprovalRequired,
    ctx: RunContext[Any],
) -> Literal["allow", "ask"]:
    if request.call.name == "reports_preview":
        return "allow"
    return "ask"


def customize(agent: Agent[Any]) -> Agent[Any]:
    return agent.clone(approval_handler=review)


def extension(ctx: ExtensionContext) -> Extension:
    return Extension(customize=customize)
```

例子只批准作者自己了解的、无副作用的工具。真正的模型审查器在闭包里留住 factory 收到的 `ExtensionContext`，审核时每次调用它的 `model()`（不是 handler 收到的 `RunContext`，它没有 `model()`：`run_context.py:71–124`、`extensions.py:144–172`），用一个没有工具的独立 Agent 做判定。审核员只看这次调用、提问理由和用户自己说过的话（`origin="user"` 的输入），不看工具结果和助手的话：被注入的内容正是借这些替自己辩护。模型选择、提示词、风险规则留给扩展，不把某种审查策略写进 lovia。

---

## 7. 版本要求写一次，源码和 wheel 都能读

### 7.1 先看安装命令的实际含义

`web/extensions.py:305–341,831–862` 做了三件事：

1. 遍历当前环境的 distributions，排除其他扩展的安装目录，生成精确版本约束。
2. 有 pip 就用当前解释器的 pip，否则找 uv。
3. 每次安装都创建一个新的空目标目录，在临时目录里完成安装和入口检查。

等价命令：

```bash
python -m pip install --target SITE --constraint constraints.txt -- SOURCE

uv pip install --python PYTHON \
    --target SITE --constraint constraints.txt -- SOURCE
```

假设约束中有 `lovia==0.9.487`：

| 扩展声明 | pip | uv |
| --- | --- | --- |
| 没有依赖 lovia | 约束本身不会要求安装 lovia | 同左 |
| `dependencies = ["lovia>=0.9.478"]` | 需要在目标目录安装满足条件的 lovia，通常就是 0.9.487 | 同左 |
| `dependencies = ["lovia>=0.9.500"]` | 与约束冲突，解析失败 | 同左 |
| 需要的宿主版本没有对应的可下载安装包 | 依赖解析可能失败，即使当前正在运行的源码完全可用 | 同左 |
| lovia 只在未选择的 extra 里 | 默认安装不激活该依赖 | 同左 |

**依据是安装器实现和官方文档，未在本次任务中执行安装。**

- [pip 的安装实现](https://github.com/pypa/pip/blob/main/src/pip/_internal/commands/install.py#L546-L560) 在设置 `target_dir` 时显式开启 `ignore_installed`。[pip 的 constraints 说明](https://pip.pypa.io/en/stable/user_guide/#constraints-files)也明确区分版本限制和是否安装。
- 本机 uv 是 0.11.1。[该版本的安装流程](https://github.com/astral-sh/uv/blob/0.11.1/crates/uv/src/commands/pip/install.rs#L214-L288) 先应用 `with_target()`，再读取目标环境的已安装包。[解释器的 `site_packages()`](https://github.com/astral-sh/uv/blob/0.11.1/crates/uv-python/src/interpreter.rs#L573-L597) 在有 target 时不加入宿主的 purelib 和 platlib。[uv 的 constraints 说明](https://docs.astral.sh/uv/pip/compile/#adding-constraints)具有相同的版本限制语义。

当前 loader 把 `site/` 追加到 `sys.path` 末尾（`extensions.py:540–543`），宿主通常仍然赢得导入。第二份 lovia 的问题还包括多余的下载、磁盘副本、不可发布版本的解析失败，以及多个目录之间的模块混用。

也不能简单加 `--no-deps`。`ext/weixin/pyproject.toml:12–17` 真实依赖 `cryptography` 和 `segno`。让作者再写一份手工依赖安装命令会破坏 Settings 安装这个能力。

### 7.2 建议采用一个约定的 `host` extra

```toml
[project]
name = "lovia-telegram"
version = "0.3.0"
dependencies = []

[project.optional-dependencies]
host = ["lovia[web]>=0.9.478"]

[project.entry-points."lovia.web.extensions"]
telegram = "lovia_telegram:extension"
```

`host` 是这个扩展支持的宿主要求，正常安装扩展时不请求这个 extra。它还有一个真实用途，人在独立开发环境安装 `.[host]` 时能取得相应的 lovia。

它有三个优点：

1. 用已有的 Python requirement 语法，支持上下界和排除版本。
2. 进入 wheel 的标准 `Requires-Dist` 元数据，不要求构建后端保留 `pyproject.toml`。
3. 在导入扩展之前就能判断兼容性。旧宿主缺少某个新类型时也能给出有用的报错。

例如上面的声明在 wheel 中会成为类似这样的 requirement：

```text
Requires-Dist: lovia[web]>=0.9.478; extra == "host"
```

已用本机 `packaging 26.2` 对这类声明做内存解析：marker 在普通安装环境为假，在 `extra="host"` 时为真；区间拒绝预发行版，接受 `0.9.487`。没有实际构建 wheel，构建产物需要在实现 PR 中验证。

**脚手架只写下限。** 默认加 `<1` 上限会让每个扩展在 1.0 发布当天全部失效。需要上限的作者自己加。

将 `packaging` 显式加入 `web` 和开发依赖（连同 §4.1 的 `tomli`，在各自的 PR 里写明是新增依赖）。不要依赖 pip 私有的 vendored packaging，也不要手写版本比较器。core 的硬依赖仍然只有 `pyproject.toml:25–29` 里的三个。

### 7.3 约定尽量窄

- `host` 可省略，表示作者没有声明版本范围。**已定（Neo）：** 官方扩展和脚手架生成的项目必须声明，第三方可选。
- 如果存在，恰好包含一条指向 `lovia` 或 `lovia[web]` 的带版本 requirement。首版不支持直接 URL、额外的环境条件或借它声明其他依赖。
- 识别时校验 marker 的**形状**恰好是 `extra == "host"`，不能只看 marker 在有无 `extra="host"` 两种环境里分别取什么值：astra 复现过，一个带额外条件的 marker 在这两种求值下结果完全一样，却不是这个约定。
- 源码模式读 `[project.optional-dependencies].host`，安装模式从**拥有该 entry point 的 distribution** 的 `Requires-Dist` 和 `Provides-Extra` 读。不能扫描整个 site 后拿到另一个依赖的要求。
- 用 `packaging.requirements.Requirement`、规范化的包名和 marker 语义识别。不要比较手写的元数据字符串。
- `Version(lovia.__version__)` 必须满足 specifier。使用实际运行的版本，见 §1.1 的探针。
- 声明格式错误或不兼容，报 `UserError`，列出扩展、宿主版本、需要的范围和升级或降级提示。

检查时机：

```text
开发、测试       读项目 → 检查 → import
正常安装、更新   staging → 检查 → 切换 extension.json
每次启动         读当前 site 的元数据 → 检查 → import
```

更新失败时旧代码和 `data/` 都不动。宿主升级后原有扩展不兼容时，在 Settings 标为 error，其他扩展照常启动。

在 staging 阶段还应检查实际安装结果里有没有第二份 `lovia` distribution。直接依赖、传递依赖或错误地请求 `host` extra 都可能把它带进来。发现时拒绝切换，提示作者改用宿主声明。该检查不能阻止安装包的构建代码已经执行，仍须遵守原来的安装信任提示。

现有约束机制继续保护双方共用的其他依赖。说明文档把规则改成「宿主提供的包无须重复声明，项目新增的第三方依赖照常写入 `dependencies`」。不要试图把所有已在宿主出现的包从解析结果里剥掉。

### 7.4 为什么不选其他方案

| 方案 | 淘汰理由 |
| --- | --- |
| `Extension(requires_lovia="…")` | 导入和执行 factory 之后才能检查，最需要提示的旧宿主往往已经在 import 时报错 |
| `[tool.lovia]` | 开发时方便，安装后的 wheel 不保证保留这个表，需要第二种传递方式 |
| 入口函数上加装饰器 | 仍需先 import，八份代码只缩短了一点 |
| 自定义包内 `lovia.json` | 多一个必须随包发布的文件，作者会漏配 package data |
| 普通依赖配合 `--target` 和 constraints | 两个安装器都会再装一份，见 §7.1 |
| 解析全部第三方依赖，手工删掉宿主包后安装 | 相当于自己接管部分依赖解析，维护成本远超需求 |

### 7.5 旧宿主怎么办

现有八个扩展的 `_check_lovia()` 都发生在 `.app` 导入之前，例如 `ext/telegram/src/lovia_telegram/__init__.py:17–38`。它们故意兼顾了还不认识新 API 的旧 lovia。

新声明对不认识 `host` 的旧 loader 没有约束力。这个事实需要写进迁移说明，不能声称 optional dependency 自动保护了所有版本。

建议先发布认识声明的 lovia，再迁移官方扩展的下一版，更新相应最低版本和发布说明，删除八份检查代码和重复的版本检查测试。旧客户端继续使用此前发布的扩展版本。

脚手架默认用生成它的 lovia 版本作为保守下限。作者在更早版本上实际跑过测试后可以放宽。不要自动推断「使用了哪个 API，所以最早支持哪版」的能力数据库。

---

## 8. 文档、命名和 1.0 契约

### 8.1 作者只有一个入口

现在 `docs/en/web-ui.md:495–641` 同时讲安装和写包，`web-extensions.md:1–8` 讲的却是页面脚本，`web-bridges.md` 再单独讲 IM。仓库模板还要求去看官方仓库的 README 和 conftest。

建议保留页面文档现有 URL，避免大量已有链接失效，改标题和术语：

| 文件 | 标题和职责 |
| --- | --- |
| `web-ui.md` | Settings → Extensions，给使用者。信任、来源、安装、更新、重启、卸载、恢复 |
| **`web-installable-extensions.md`** | **Writing a web extension**，作者唯一入口。从生成、测试、预览到交付，完整 Python 契约和常见错误 |
| `web-extensions.md` | **Page API**，把 `Extension scripts` 改成 `Page scripts`。`window.lovia`、事件、视图、工具卡、命令、组件 |
| `web-customizing.md` | 自己部署页面的模板、CSS、`ChatUI(assets=, scripts=)` |
| `web-bridges.md` | Chat bridges，保留专门的消息生命周期、配对、文件、审批配方 |
| `http-api.md` | HTTP 和 SSE 的唯一协议定义，作者页只链接到相应章节 |
| `stability.md` | 哪些可以依赖，哪些仍属内部实现 |

同步 `docs/en`、`docs/zh` 和 `mkdocs.yml:176–183`。官方仓库中英文 README 指向作者页，保留仓库目录、catalog 维护和发布规则，不再自己维护一份 SDK 说明。

作者页按实际工作的顺序写：

1. **先选扩展点。** 一段页面脚本能满足、一个 MCP server 能满足、还是确实需要可安装扩展。
2. 五分钟生成、运行测试、源码预览。
3. `pyproject.toml`、包布局、entry point 和版本要求。
4. `Extension` 七个字段、`ExtensionContext` 四项能力。哪些在 build 可用，哪些必须等 lifespan。
5. 页面、路由、工具、指令片段、skill、事件、桥接和 reviewer 的短配方。
6. 测试普通响应、SSE、审批、重启、浏览器和外部服务替身。
7. package data、构建后的检查、兼容性、错误与 `.hint`。
8. 安全和交付清单。

`docs/en/web-ui.md:616–641` 已经教嵌入式应用使用 `Extensions` 和 `api_base_url`。把这段挪到作者页末尾的高级章节，说明它与普通扩展作者使用的接口的稳定性区别。

### 8.2 重连统一叫 `open`

页面已经在 `static/js/sidebar/run-watch.js:205–214` 发出：

```javascript
lovia.on('lifecycle', ({ event }) => {
  if (event === 'open') refresh();
});
```

Python 改为：

```python
async for event, data in ctx.events():
    if event == "open":
        await refresh()
```

约定：

| 语义 | 页面 | Python |
| --- | --- | --- |
| 第一次接通、重新接通 | `event: 'open', data: null` | `("open", {})` |
| 一次已接通的流结束 | 不发（页面现在就只发 `open`，`run-watch.js:198–225`；不为对称补一个 `close`） | `("close", {})` |
| 服务器真正发布的事件 | 原名、原 payload | 原名、原 payload |

保留 Python 的 `dict` 返回类型，页面的 `null` 也不用改。`open`、`close` 是客户端本地产生的连接信号，不加入 HTTP API 的服务端事件表。两端都在 `open` 后重新读取快照，不能假设错过的事件会补发。

改 `web/_events.py:34–54`、`ExtensionContext.events()` 的 docstring、`Bridge._watch()`（`bridge.py:422–438`）、`tests/web/test_extension_events.py`，以及消费者 `ext/todos/src/lovia_todos/app.py:263–265`、`ext/notify/src/lovia_notify/watch.py:144–153`。notify 不同步改，就永远不会做初始同步，也不会报告「正在监听」，所以改名不能单独发布：lovia 的改名和官方扩展的迁移按 §12 的顺序配套。bookmarks 目前忽略连接信号（`ext/bookmarks/src/lovia_bookmarks/app.py:161–169`），重连后不对账，迁移时一并补上 `open` 后的对账。

这是一次明确的 pre-1.0 breaking change。不要双发新旧事件，否则一次重连会触发两次同步。

### 8.3 稳定性精确到作者用的名称

`docs/en/stability.md:16–31,92–132` 的现状是，`lovia.web` 自己的导出受覆盖，子模块、可安装扩展和 Bridge 还在例外里。实际作者没有别的导入方式。

建议在这一轮完成后，将以下内容列为 **1.0 计划覆盖**，发布前按现有规则仍可直接改：

| 接口 | 覆盖范围 |
| --- | --- |
| `lovia.web.extensions` | `Extension`、`ExtensionContext` 及文档列出的字段和方法 |
| `lovia.web.extensions` entry point group | id 规则、factory 签名、一个发行包一个入口、`host` 声明 |
| `/ext/<id>/` | 路由前缀、鉴权、`static/` 的公开语义 |
| `lovia.web.bridge` | `Bridge`、`File`、`Folder`、`Text`、`Ask`、`Notice`、`Typing`、`Send` 及文档列出的成员 |
| `lovia.web.testing` | `serve_extension`、返回对象文档列出的四个字段 |
| `lovia.testing` | 已有脚本模型和新增的公开测试能力 |
| CLI | `init-extension`、`--dev-extension`、`--no-extensions` 和 `contract` 的已记录字段 |
| 审批 | `ApprovalRequired.review()` 的契约（§6.3）、`"ask"` 的不作决定语义及 `cause="reviewer"` |
| 出站 HTTP | `lovia.client_options()` 的文档用法（§8.4） |

`extensions.py:958` 当前 `__all__` 还包含管理器 `Extensions`，嵌入示例使用的 `api_base_url` 却不在其中。不要把整个管理器的实现一起冻结。建议让作者模块的 `__all__` 只列作者契约，`Extensions`、`api_base_url` 的嵌入用法单独标实验性。

`bridge.py:1224` 已有合适的导出名单。`Bridge.folders()` 和 `set_folder()` 的行为受覆盖，内部调用的 `GET /api/workspaces` 继续是 UI-internal（`bridge.py:481–500`）。**扩展作者只通过 Bridge 列出可选目录。**

以下内容继续不覆盖：

- `/api/extensions*`、`/api/config*`、`/api/skills` 等管理和页面内部接口。
- `site-…` 目录名、`extension.json`、`.removed`、`bridge.json` 的内部格式。`ctx.data` 在更新时保留这个行为受覆盖。
- loader、registry、FastAPI 的 `app.state`、内部事件解析器。
- 脚手架逐字输出、测试服务的具体实现、重载器的具体行为。
- `window.lovia.preact` 的上游版本兼容性。继续单列 beta，避免让整个前端库的行为变成 lovia 的承诺。

### 8.4 出站 HTTP 有一个值得公开的入口

`ext/notify/src/lovia_notify/app.py:15,33` 和 `ext/telegram/src/lovia_telegram/bridge.py:72–74` 都用 `lovia.http_config.client_options()` 来继承 lovia 的代理和 TLS 配置。

这不是简单写一行 `httpx.AsyncClient()` 就等价的事。`lovia/http_config.py:130–156` 还处理代理绕过、证书和不同 transport。

从 `lovia` 顶层导出这个函数。它本来就在 core（`lovia/http_config.py:130`），provider 和工具作者和扩展一样需要它；从 `lovia.web` 再导出，等于给一个 core 名字安了个 web 的家。

```python
from lovia import client_options

async with httpx.AsyncClient(
    timeout=15,
    **client_options(),
) as client:
    ...
```

只承诺文档中的异步 httpx 用法和 `trust_env` 选项。实现委托现有函数，内部的 `lib`、`sync`、`transport` 等兼容细节不必都承诺。

`ctx.api` 仍只用于本服务。它带着本服务的凭据，不能拿来请求外部地址。

顺手清理 `from lovia.exceptions import UserError` 和 `from lovia.messages import Usage`。这两个名称已经在 `lovia` 顶层导出（`lovia/__init__.py:122–123`），无需为了官方扩展再扩大稳定性名单。

不在官方扩展仓库的 CI 里加 import 检查：迁移时人工清理这几处即可，这一轮不维护一个专门的检查器。

### 8.5 `lovia web contract` 让助手知道本机有什么

保留现有页面输出，新增一个顶层键：

```json
{
  "version": "…",
  "api": {
    "members": ["…"],
    "events": ["…"]
  },
  "extensions": {
    "entry_point": "lovia.web.extensions",
    "fields": [
      "customize", "lifespan", "router", "scripts",
      "skills", "static", "styles"
    ],
    "context": ["api", "data", "events", "model"],
    "bridge": [
      "Ask", "Bridge", "File", "Folder",
      "Notice", "Send", "Text", "Typing"
    ],
    "testing": ["ServedExtension", "serve_extension"],
    "host_extra": "host",
    "connection_events": ["open", "close"]
  }
}
```

从安装版本的 dataclass 字段、公开导出名单和已有常量生成。排除 `_deps` 等私有字段。列出能力，不生成 Python 签名 DSL，也不把源代码 docstring 整份塞进 JSON。

契约命令不加载已安装扩展，不读取用户配置，不联网。保留 `web/scaffold.py:365–388` 的确定性输出。

现有 `tests/web/test_scaffold.py:160–209` 已经会对照作者文档检查页面 API 和类型声明。把同样的检查加到扩展字段、上下文和公开名称上。

---

## 9. 最后交付的能力：随包的「写一个扩展」skill

### 9.1 放在 lovia 的 wheel 里

```text
lovia/web/
├── scaffold.py
├── testing.py
└── skills/
    └── write-lovia-extension/
        ├── SKILL.md
        └── references/
            ├── extension.md
            ├── page.md
            ├── testing.md
            └── bridge.md
```

这是 web 的内置 skill，不放到 `core/plugins/skills`，也不首次启动时复制到 `~/.agents/skills`。后者会留下过期文件、遮蔽新版本，还会让重装 lovia 无法更新它。

用 §5 的内置根目录参与同一次发现。默认 CLI 在扩展功能开启时提供；`--no-extensions` 不提供这个作者 skill。自定义 `create_app()` 不会凭空多出一个 skill。

安装哪个 lovia，就读哪个版本随包提供的内容。卸载或升级没有单独的 skill 生命周期。

### 9.2 skill 的正文是一条工作流程

`SKILL.md` 保持短，描述要能让用户用中英文自然触发。一个起点：

```yaml
---
name: write-lovia-extension
description: >
  Create, test, or modify an installable lovia web extension,
  including pages, tools, skills, approval reviewers and chat bridges.
  为 lovia web 编写、测试或修改可安装扩展。
---
```

正文按以下顺序执行。

**第一步，认清运行环境和需要的扩展点。**

- 调用已有的 `lovia_status`，确认服务器版本、当前工作区和权限模式（`web/introspection.py:318–355`）。
- 用 `lovia web contract` 检查 shell 可以调用的版本和本机接口。
- 两个版本有差异时，不假定 shell 里的 CLI 就是正在服务的那份。优先使用匹配版本的工具和随包参考。
- 确认是否需要安装包。只改嵌入式页面、只加一个已有工具能完成的行为时，给出更小的实现。
- 确认当前工作区可写、可运行测试。不能写时给出文件内容和明确未验证项，不试图切换权限。

**第二步，生成独立项目。**

- 用 `init-extension` 从合法 id 生成项目。
- 已有项目先读它的入口、README 和测试，不覆盖。
- 在普通工作区内开发，绝不在正式扩展安装目录里直接修改。
- 只保留需要的字段。优先使用 Python 标准库、lovia 和 web extra 已有的能力。

**第三步，按需读参考。**

用 `read_skill_file` 读取与任务有关的一两份参考。页面作者不需要读 Bridge 的全部协议，工具作者也不需要知道 Preact。

| 任务 | 参考里必须讲到的内容 |
| --- | --- |
| 页面 | `registerView`、`lovia.fetch`、根路径、鉴权、主题、清理、重连和重新读取快照 |
| 工具 | `clone`、`with_instructions`、权限声明、后台任务、`is_task_run()` |
| 持久化 | `ctx.data`、并发写、迁移、卸载会删除数据、秘密不进入静态目录和日志 |
| Skills | 包目录、优先级和打包规则，远程工作区的 `read_skill_file` |
| Reviewer | 只批准明确允许的调用，其他 `"ask"`，失败和超时回到人 |
| Bridge | peer 准入、`receive`、`send`、审批、文件与 `Bridge.folders()`，用假服务测试 |

**第四步，验证。**

至少完成与实际功能对应的测试：

1. 从源码启动扩展，factory、`customize`、路由和 lifespan 都成功。
2. 用脚本模型完成一次真实工具调用，检查工具效果和 HTTP 返回。
3. 需要持久化时，复用测试根重启，确认状态仍在。
4. 需要审批时，走流式 API，覆盖允许和保留人工审批两条路径。
5. 有页面时，检查所有声明的静态资源能返回。具备浏览器环境时实际打开页面，检查主要交互和窄屏。
6. 已具备构建工具时构建 wheel，检查 entry point、`Requires-Dist`、静态资源和 skill 文件确实进入产物。不得通过安装验证自己的作品。

明确区分源码测试通过、wheel 内容检查通过和真实浏览器验证通过。没有运行的项目如实列出。

**第五步，交付。**

给人一段可以直接操作的说明，例如：

```text
扩展已生成在 /Users/neo/projects/reading-list

测试通过：工具保存、页面读取、重启保留数据。
浏览器验证：未运行，当前环境没有 Chromium。
需要 lovia ≥ …，没有新增第三方依赖。

在运行 lovia web 的机器上，打开 Settings → Extensions，
输入上面的目录，检查来源后安装并重启。
```

当前 `resolve_source()` 在判断本地路径之前就拒绝所有空白（`extensions.py:277–302`）。建议在这一轮调整为先识别明确的本地路径，允许存在的本地目录中含空格，仍作为单个 argv 传给安装器。URL 和普通 requirement 保留原来的检查。交付总是使用绝对路径，避免裸目录名被当作 PyPI 包名。

如果开发工作区在 SSH 或容器里，要说明该路径位于哪台机器。`lovia web` 的安装器只能读取**服务器本机**路径。可以交付一个可转移的项目或 wheel，不得把远端路径误报成可直接在服务器安装的路径。

### 9.3 明确写进 skill 的禁止事项

- 不调用 `/api/extensions` 的安装、更新、卸载、重启操作。
- 不调用生产服务器进行测试，不读它的 config、token、扩展数据或浏览器凭据。
- 不调用包管理器把扩展安装进 lovia 所在环境，也不写 `.dist-info`、`extension.json` 或正式的 `site/`。
- 不为了验证 IM 接入向真实用户发消息。
- 不把工作区 shell 能访问本机服务理解为用户授权。即使 #905 尚未修复、请求技术上能成功，仍然只交付源码或构建产物。

这些是作者工作流程的边界。权限保证由部署和安全机制承担。

### 9.4 怎么让 skill 不过期

容易过期的内容不要复制到 `SKILL.md`：

| 内容 | 单一来源 |
| --- | --- |
| 项目文件、入口、测试运行方式 | 安装版本的 `init-extension` |
| Python 字段、入口组、页面成员 | 安装版本的 `contract` |
| 页面类型 | 安装版本的 `lovia.d.ts` |
| 使用方式、失败语义、交付边界 | 随包的 skill 正文和短参考 |
| 完整作者说明 | 中英文作者文档 |

参考文件只保留离线写代码需要的配方和陷阱。不要另写一份 API 全集，也不要让 skill 依赖 GitHub `main`、线上最新版文档或相邻的官方扩展仓库。

CI 要从**构建出的 lovia wheel** 验证以下工作流：

1. 能发现 `write-lovia-extension`，能读取正文引用的全部文件。
2. skill 中出现的命令和字段在安装版本中存在。
3. 用脚手架生成项目，在没有父仓库 fixture、没有真实模型和外网的环境里运行测试。
4. 构建这个项目的 wheel，检查元数据和 package data，并在隔离测试环境走一次正式的安装加载路径。
5. 做一次面向 AI 作者的验收。只提供已安装的 lovia、空工作区和一段需求，不提供两个仓库的源码。检查它是否能完成需求、测试、说明版本限制并停在交付路径。

前四项是确定性测试。第五项可以作为发布前的人工或模型评测，不必让常规 CI 依赖在线模型。

---

## 10. 对抗性复查

按「一份看起来合理的实现，最可能在哪里出错」复查上述方案。

| 失败方式 | 设计中的处理 |
| --- | --- |
| 只在默认 home 增加拒绝，`--home ./state` 继续漏 | 实际路径进入 `_home_secrets()`，以特殊字符和链接路径回归 |
| 保护 `read_file` 后，另一个读取器仍能把 `data/` 带进提示词 | 同时检查项目指令、skill 扫描、附属文件、文件浏览和恢复路径 |
| 开发扩展和正式扩展同 id，预览意外连接生产 bot | 开发数据目录独立，不加载已安装扩展 |
| 开发进程启动时把正式服务的 run 标成中断，定时任务跑两遍 | 开发进程用独立的数据库（§4.2） |
| `--reload` 的父进程也构建一次应用，factory 被调用两次 | lifespan 只在 worker 里运行；文档要求 factory 可重复调用，副作用放进 lifespan |
| 源码测试实际导入的是以前安装的另一个版本 | import 之前用 `find_spec()` 校验入口包的来源 |
| 扩展路由在鉴权前就把 body 读完了 | 在 `/ext/<id>/` 前缀上先鉴权，再交给扩展的 router（§2.4） |
| 源码有 JS，wheel 忘记列 package data | 加载时检查声明文件，CI 对构建产物再测一次 |
| 单个扩展 `customize` 失败后，给 Agent 留下一半修改 | 独立列表、返回值校验、失败继续使用前一个 Agent |
| reviewer 自己调用 `reject()` 或超时后偷偷批准 | 不给它原始事件的 channel，决定权留在 supervisor |
| reviewer 等待期间模式收紧，旧建议仍放行 | 按对象身份比较 binding，变了就丢弃建议、`recheck()` 重判 |
| reviewer 等待期间按了 Send now，等待没有被叫醒 | 同时注册取消和 mailbox 中断两个唤醒回调 |
| core 的兜底在 review 之后又调一次 handler | 问过就做标记，兜底跳过 |
| reviewer 先发卡、后批准，用户或 Bridge 收到两个相互冲突的决定 | 复核阶段不创建可回答的审批项，批准只发一次 resolved |
| 测试把标题生成当成脚本的第一轮 | 用已有角色配置关闭标题 |
| 约束 pin 恰好等于宿主版本，以为不会安装第二份 | 利用未激活的 extra，检查 staging 的真实安装结果 |
| 作者使用最新文档生成了当前 lovia 不认识的字段 | 随包 skill、脚手架和 contract 均来自安装版本 |
| 只检查一条页面路径就声称扩展可用 | 区分源码、真实 HTTP、浏览器和打包产物四种验证 |

这里最值得在实现后再做一次独立复查的是 **skill 的发现与读取边界、审批等待时的竞争、扩展路由的鉴权顺序，以及源码导入路径**。它们都涉及外部代码和宿主原有的假设。

---

## 11. 明确不做

1. **不设计新的扩展 SDK 基类。** `Extension`、`ExtensionContext`、`Agent`、`Plugin`、`APIRouter` 已经足够。
2. **不加通用的 hook/event bus。** 现有 hooks、guardrails、SSE 和 `ctx.events()` 各有明确语义。
3. **不加 `ctx.store`、`ctx.settings`、`ctx.server`。** 小量配置用 `ctx.data` 和标准库，复杂存储由扩展选择。不要暴露 `RouterDeps`。
4. **不加 `ctx.add_tool()`、`ctx.add_prompt()`。** `clone()` 和 `with_instructions()` 已经很短。
5. **不做多个 reviewer 的投票、排序、组合、权限策略语言。** 一个 Agent 一个 handler。需要多步审查的作者在自己的函数里组合。
6. **不把 reviewer 做成内置模型审查产品。** 不选模型，不维护风险提示词，不替人定义什么可以自动批准。
7. **不让 reviewer 放宽 `deny`、写 grants 或拒绝本应交给人的请求。**
8. **不升格 `GET /api/workspaces`。** 目录选择只通过 `Bridge.folders()`。
9. **不做自动依赖安装、编辑器插件、扩展开发服务器协议、进程内热卸载。**
10. **不做第二套打包工具和 manifest。** 普通 Python 项目、标准构建后端和 wheel 足够。
11. **不提供通用的 pytest fixture 包、浏览器驱动封装和 IM 假服务框架。** 公共入口负责真正难以复用的那一段。
12. **不做可安装扩展的沙箱、签名、市场或自动升级。** 这些都改变了上一轮的信任模型。
13. **不在这一轮设计 #905 的解决办法。**
14. **不给助手安装、启用或重启扩展的工具。** 最后一步永远交给人。
15. **不为 pre-1.0 的旧事件名和错误用法加兼容层。** 发布说明列清迁移方式，官方扩展同步改。

---

## 12. PR 拆分

下面是实现量级估计，按新增或修改的实现行数计算，测试、文档和删除的重复代码另计。两个仓库的改动按依赖顺序发布，不要求两个 PR 同时合入才能工作。

共 12 个 PR：lovia 10 个，lovia-extensions 2 个（标 `ext`）。按 Neo 定的顺序：安全 → 开发循环 → skills 与审核员 → 版本声明与契约 → 文档 → 内置 skill。

| PR | 范围 | 规模 | Breaking | 主要测试 |
| --- | --- | ---: | --- | --- |
| **1. `fix(workspace): protect extension trees under every home`** | 安装树和开发数据树读写都拒绝，覆盖实际 home；路径转义；skill 根与扫描按真实路径排除受保护树（§2.1–2.3）；扩展 skill 的本地使用说明 | 100–180 行 | 是，收紧安装树读取 | 默认/自定义 home、三种模式、工作区内外、glob 字符、链接目录与链接的 `SKILL.md`、list/grep、文件浏览、指令和 Settings 扫描、`test_engine_stdlib.py` |
| **2. `fix(web): authenticate extension routes before the body`** | `/ext/<id>/` 前缀先鉴权（§2.4） | 30–60 行 | 否 | 被拒请求的 receive 通道读了即失败；嵌套 router、读 body 的依赖、`static/` 仍公开 |
| **3. `feat(web): an extension test server`** | 共享的入口读取与加载路径、测试 Provider 注入和合成 profile、`lovia.web.testing`（含 `prepare`）、`ScriptedProvider.extend` / `.entries` | 300–500 行 | 否 | 真实 loopback、鉴权、流式响应、标题不消耗脚本、重复进入、启动失败与 lifespan 后的失败都抛出、离线、配置重建不实例化真实 Provider |
| **4. `ext` `test: use lovia's test server`** | 官方八个扩展迁移到公共测试入口，删除伪造的 `.dist-info` 和私有 patch 副本，保留各自的假服务。依赖 PR 3 发布 | 约 100–200 行，净删除数百行 | 否，测试结构变化 | 分别跑八个项目，尤其是 Telegram、微信的启动前账号、暂停和重启，Todo 的原始 transcript，Snake 的浏览器测试 |
| **5. `feat(web): serve an extension from source`** | `--dev-extension`、独立数据库与开发数据目录、管理操作拒绝、复用 `--reload`（含 `pyproject.toml`）、本地安装路径支持空格；删除旧的裸 `site/` 兼容路径（`extensions.py:80–81,413`），lovia 自己依赖它的测试一并改（`tests/web/test_extensions.py:79–84,965–982`），升级说明给出保留数据的迁移方法。依赖 PR 4 | 150–260 行 | 是，去掉旧布局 | flat/src、同名模块、import 前来源检查、缺依赖、参数互斥、正式库里的 running 记录不受影响、重载后数据保留 |
| **6. `feat(web): standalone scaffold and host requirements`** | `init-extension`、模板、类型、标准库测试、独立 README；`host` extra 的识别与安装、导入前检查、staging 里拒绝第二份 lovia | 230–380 行，含模板 | 是，拒绝带入第二份 lovia 的包 | 空目录生成、非法 id、禁止覆盖、脱离仓库运行；本地 wheel 依赖矩阵，pip 与无 pip 的 uv、版本下界、预发行版、marker 形状、更新失败保留旧 site 和数据 |
| **7. `feat(web): extension skills, and customizations that fail loudly`** | `Extension.skills`、来源合并、Settings 展示、项目与远端重建；`customize` 前复制列表，基础指令、Workspace、重名（含 MCP `name=`）、多个 Skills、`approval_handler` 覆盖、脚本样式检查及 `.hint` | 200–330 行 | 是，原来静默失效的定制会报错 | 多级同名、单一插件、切换项目、远程聊天、子任务、Settings 保存、错误 skill；单个失败不影响其他扩展、失败不污染原 Agent |
| **8. `feat: review an approval before asking`** | core：`ApprovalRequired.review()`、问过不再问；web：发卡前审核、10 秒、两个唤醒回调、binding 复核（同时修好已记住授权的同一漏洞）、`cause="reviewer"`、新建卡片记录、实时与历史 UI | 250–400 行 | 是，交互式 handler 开始生效，SSE 增加 cause | `test_approval.py`、`test_grants.py`、`test_approval_outcomes.py`、`test_suspend.py`、模式切换、停止、Send now、重复回答、迟到结果、复用 call id、Bridge、浏览器徽标 |
| **9. `feat!: settle the extension contract`** | Python `open/close`、`Bridge._watch()`、`lovia.client_options`、`lovia web contract` 的 `extensions` 键、稳定性名单与 `__all__` | 80–150 行 | 是，连接事件改名 | 断线重连和初始同步、contract 快照、`__all__`、代理与 TLS、Bridge 目录选择 |
| **10. `ext` `refactor!: adopt the host contract`** | 八个官方包改用 `host` 声明、新事件名和公开导入，删除八份 `_check_lovia`，bookmarks 补重连对账，官方模板改成调用脚手架的说明。依赖 PR 6、9 发布 | 约 80–150 行，净删除约 150 行 | 是，官方包提高宿主要求 | 八包独立构建、导入名单、脚本模型测试、重连、安装产物检查 |
| **11. `docs(web): give extension authors one starting point`** | 中英文作者页、页面术语、factory 生命周期、离线测试承诺与带鉴权的浏览器测试配方、Bridge、HTTP、稳定性、导航、两个仓库的 README | 约 400–650 行文档 | 文档结构调整 | 两种语言构建、链接和锚点、文档表格对 contract、示例可运行 |
| **12. `feat(web): bundle the extension authoring skill`** | 内置 skill、短参考、从构建出的 wheel 检查 | 约 30–60 行接线，200–350 行 skill 与参考 | 否，默认助手新增一个可发现的 skill | 从已构建 wheel 发现、引用文件可读、脚手架测试、独立打包、无生产安装 |

依赖关系：PR 3 和 5 共享一个源码入口读取器。PR 4 要等 PR 3 发布；PR 5 删除旧 `site/` 要等 PR 4 合入。PR 9 的事件改名不能单独上线：官方扩展的 CI 跟着 lovia `main` 跑（`ext/.github/workflows/ci.yml:59–73`），PR 10 先在分支上备好，PR 9 发布后紧接着合入。PR 7 先有通用的根目录合并，PR 12 才加入作者 skill。PR 8 的 core 和 web 改动一起评审，避免合入一个暂时没有使用者的公共审批方法。§9.4 的第五项（面向 AI 作者的验收）是发布前的一次评测，不进常规 CI。

astra 提醒：测试服务器和审核员的规模估计偏乐观，上表已经上调。

每个改变公开行为的 PR 同步两份 README、相关中英文文档和版本记录。breaking change 在 `upgrading.md` 列出旧写法、新写法和影响范围。PR 11 负责最后的结构整理，前面的功能不等到它才有说明。

正式安装相关的集成测试在隔离环境用本地构造的 wheel 和依赖仓库完成，分别走 pip、uv 两条真实命令。现有 `tests/web/test_extensions.py:610–807` 已有命令、约束和安装生命周期测试，可以在它们上面增加矩阵。不能仅靠断言 argv 来证明依赖行为。

---

## 13. 已定与待定

Neo 已定（2026-12-15）：

| 问题 | 决定 |
| --- | --- |
| 助手还能读已安装扩展的源码吗？ | 不能。整棵 `<home>/extensions`（及开发数据树）拒绝读写 |
| 源码预览用哪个 home？ | 正常 home 的配置和模型；对话存独立数据库；扩展数据用独立目录（§4.2） |
| 审核员等多久？Stop 能否立刻打断？ | 10 秒常量；Stop 和 Send now 都立刻打断 |
| 扩展 skill 附带的脚本怎么用？ | 沿用远程工作区的思路：`read_skill_file` 读，复制进工作区再运行，不新增机制 |
| `host` 声明是否强制？ | 官方扩展和脚手架强制，第三方可选；脚手架只写下限 |
| 扩展路由鉴权前读 body 的问题？ | 安全那一组里修（PR 2） |
| `ApprovalRequired.review()` 公开吗？ | 公开，契约见 §6.3 |

仍待定，不影响前面的顺序：

| 问题 | 本稿建议 | 另一种可接受的选择 |
| --- | --- | --- |
| 1.0 是否覆盖嵌入式 `Extensions(...).load().mount()`？ | 暂时保留为实验接口，只稳定普通作者面 | 如果有多个真实的嵌入式使用者，在 1.0 前再专门收敛管理器的公开方法 |

---

## 14. 这一轮如何算完成

最终验收用一个以前没写过的扩展。给一个只装有发布版 `lovia[web]` 的环境和一个空工作区，不给两个仓库的源码。

让助手完成下面的需求：

> 写一个阅读记录扩展。助手能添加一条记录，侧栏能查看，重启不丢。附带一个告诉助手什么时候整理这些记录的 skill。写测试，给我可以安装的目录。

应当观察到：

- 助手找到随包提供的作者 skill 和当前版本契约。
- 生成的是独立 Python 项目，没有复制 lovia 内部测试设施。
- 页面、工具、路由和 skill 用的都是文档承诺的接口。
- 至少一项测试真实走过模型请求、工具调用和扩展路由。
- 能说明实际验证了什么，哪些环境条件使其他验证没有运行。
- 没有改动正式的对话库、扩展安装目录和扩展数据，没有安装扩展，没有连接真实模型或通知账户。
- 人拿到路径后，在 Settings 安装并重启，扩展能够加载，Settings → Skills 能看出来源。

**当这件事能仅靠发布的 lovia 完成时，扩展作者面才算准备好进入 1.0。**

在此之前，PR 12 加一条确定性的端到端回归：从生成的项目构建 wheel、走正式安装、重启，覆盖受保护的数据、skill 发现、切换项目和 Settings 重建。

---

## 15. 评审记录

相对 astra 6.3 原稿，按评审改了这些（「F」= Fable 对照自己审计的评审，「A」= astra 6.3 对合并方案的复审，「N」= Neo 的决定）：

| 处 | 原稿 | 定稿 | 来源 |
| --- | --- | --- | --- |
| §2.3 skill 读取 | core 读取器加路径准入回调 | web 按真实路径过滤 skill 根和扫描结果，core 不动 | F 主张删、A 主张保留检查，取中 |
| §2.3 扩展 skill 的附带文件 | 未处理（与整树禁读冲突） | `read_skill_file` 读、复制后运行的本地说明 | F（P1）、A |
| §2.4 扩展路由 | 未涉及 | 前缀上先鉴权再读 body；换 route class 无效 | F 提出、A 探针纠正做法 |
| §3 测试服务 | 只注入 Provider | 合成 profile、关掉全局 skills 与联网、`prepare`、lifespan 后再查错误 | A |
| §4.2 开发 home | 临时 home、拒绝正式 home | 共用配置与模型、独立数据库与数据目录 | F 提出用正常 home，A 指出共用数据库会打断正式 run，N 定 |
| §4.1 来源检查 | 加载后核对来源 | import 前 `find_spec()` | A |
| §4.3 重载 | 父进程不构建应用 | 沿用现有做法，factory 可重复调用写进文档 | F、A |
| §5.3 `customize` 检查 | 含插件顺序、符号链接和 URL 规则 | 删去这些；保留列表复制和 workspace 身份检查，加 MCP `name=` 提示 | F 删、A 复现失败污染后保留列表复制 |
| §6.3 审核接缝 | 私有 `_review` | 公开 `ApprovalRequired.review()`，问过不再问 | F 提出、A 主张私有、N 定公开 |
| §6.4 预算与竞态 | 3 秒；复核期专用任务与模式代数 | 10 秒；两个唤醒回调；binding 身份比较 + `recheck()`；同步 handler 直接调用 | F、A、N |
| §6.5 页面 | 未涉及 | 审核员的批准新建卡片记录 | A |
| §7 `host` | 脚手架写 `<1` | 只写下限；校验 marker 形状 | F、A |
| §8.2 连接事件 | 页面也有 `close` | 页面只有 `open`；notify、bookmarks 迁移配套 | A |
| §8.4 `client_options` | 从 `lovia.web` 导出 | 从 `lovia` 导出 | F |
| §8.4 import 检查 CI | 加 | 不加 | F |
| §12 PR | 13 个 | 12 个（lovia 10、ext 2），依赖顺序写明 | F、A |

两轮评审都认同、原稿就有的：真实 loopback 的测试服务、`serve_extension()`、`--dev-extension DIR`、`init-extension`、`Extension.skills` 排在最后、`host` extra、`open`/`close`、随包 skill、#905 不在本轮范围。