# 升级指南

本页列出[承诺范围](stability.md#承诺范围)内的破坏性改动，新版本在前，每个版本一节；最上面的 **Unreleased**
是下一个版本会带来的改动。每张表把旧写法对应到新写法。从 1.0 起，每项改动都会保留弃用兼容层
至少一个次版本，且不少于 30 天；1.0 之前它们随补丁版本发布，不保留兼容层。

## Unreleased

没有破坏性改动。修复：模型思考内容很长时，展开思考块看它输出，`lovia web` 会卡顿；思考中途刷新或重新打开这个聊天，
页面会冻结片刻。

## v1.5.3

没有破坏性改动。修复：模型返回完全空的回复（多半是 provider 抖动）时，现在会先[重试](retries.md#重试策略)，
而不是立刻让运行以空输出结束。

修复：Linux 上没有系统证书时，`lovia[web]` 连不上任何公网 HTTPS 地址；现在这种情况会改用
[`certifi` 的证书](providers.md#网络超时代理tls)。证书校验失败的报错也会说明该检查哪项设置。

## v1.5.2

没有破坏性改动。改动：系统提示词的工作区一节会写明根目录的绝对路径（远程工作区写的是远程主机上的路径），
模型不必再运行 `pwd` 才知道自己在哪。

修复：模型回复还在推理时就在输出 token 上限处被截断、没有正文也没有工具调用时，
现在会[退回给模型重来](running.md#使用建议)，而不是让运行以空输出结束。运行最终仍停在被截断的回复上时
（不完整或为空），`lovia web` 会在回复下方说明，HTTP API 会标上 `cut`。

## v1.5.1

没有破坏性改动。新增：SSH 主机后面可以直接写端口（`user@host:2222`），[添加工作区对话框](web-ui.md)和
[`RemoteHost.ssh`](workspace.md#远程工作区)都支持。修复：助手用同一个文件名重新生成图片后，聊天里显示的还是旧图，
刷新页面才更新。

## v1.5.0

没有破坏性改动。新增：扩展可以用 [`Extension(needs_setup=)`](web-writing-extensions.md#extension) 说明自己还没设置好。
用了它的扩展要在 `host` extra 里写 `lovia[web]>=1.5.0`：更早的 lovia 不认识这个字段。

## v1.4.0

没有破坏性改动。新增：[扩展](web-settings.md#扩展)可以停用和启用，安装可以取消，卸载在下次启动前可以撤销。
不在承诺范围内的 `/api/extensions` 路由改了返回形状。

## v1.3.1

一处 bug 修复，改变了取消的行为，没有兼容层：Run 正在[压缩上下文](context.md)时取消，以前要等正在写的
摘要写完才生效。

| 以前 | 现在 |
| --- | --- |
| 取消之后，自定义的 `ContextPolicy` 或 `Summarizer` 会一直运行到返回 | 它在正等待的地方收到 `CancelledError`，和 Run 的任务被取消时一样。如果有一步必须做完，就捕获它、做完这一步、再重新抛出 |
| 这次摘要调用的 token 计入 `usage` | 被切断的调用不计入 |

## v1.3.0

`lovia.events` 和聊天流的 SSE 事件按类别统一了命名。1.0 刚发布几天，依赖这些名字的代码还很少，所以
没有兼容层：旧的事件名会抛 `AttributeError`，旧的 SSE 名字不再发送。

| 以前的 `lovia.events` | 现在 |
| --- | --- |
| `MessageCompleted` | `ModelCallCompleted`，并带上 `agent` 和 `turn` |
| `ModelRetrying` | `ModelCallRetrying` |
| `UserMessageInjected` | `InputInjected` |
| `MessageEvent`，关于输入的事件的基类 | `InputEvent` |
| `OutputDiscarded` 是没有 `delta` 的 `DeltaEvent` | 它是 `TurnEvent`，带 `agent` 和 `turn`；订阅 `DeltaEvent` 的 hook 只收到文本和推理 |
| `ContextCompacted.session_id`、`.entries_after` | 在 hook 里用 `ctx.session_id`；压缩后的视图就是紧接着的 `ModelCallStarted.entries` |
| `ToolCallFailed(error, call=None)` | `ToolCallFailed(call, error)`：一定有 `call` |
| Run 的任务被取消（`asyncio.wait_for`）或流被消费者提前关闭（`aclosing`）时，hooks 再也收不到任何事件 | 收到带 `RunCancelled` 的 `RunFailed`，原始异常在它的 `__cause__` 里（[可观测性](observability.md#事件钩子)） |

| 以前的[聊天流](http-api.md#聊天-sse-流) | 现在 |
| --- | --- |
| `message_completed` | `model_call_completed` |
| `retrying` | `model_call_retrying` |
| `user_injected` | `input_injected` |
| `tool_call` | `tool_call_started` |
| `tool_progress` | `tool_call_progress` |
| `tool_result`，文本在 `result` 里 | `tool_call_completed`，文本在 `output` 里 |
| `done` | `run_completed` |
| `error`，随后流结束，即 Run 的错误 | `run_failed` |
| `code` 为 `"tool_error"` 的 `error`，即 Tool 的错误 | `tool_call_failed`，带该调用的 `id` 和 `name`，没有 `code` |
| `context_compacted` 带 `session_id` | 不再带：流的 `session` 事件里有 |

`/api/events` 和 `window.lovia` 没有变化。

## v1.2.1

一处 bug 修复，改变了取消的行为，没有兼容层：模型正在回复时取消 Run，以前要等整条回复读完才生效。

| 以前 | 现在 |
| --- | --- |
| 在最后的回答流式输出期间调用 `CancelToken.cancel()` / `handle.cancel()`：Run 读完整条回复，以 `RunCompleted` 结束 | 回复被[立即切断](cancellation.md#取消)，Run 以 `RunCancelled` 结束（事件流里是 `RunFailed`），存为 interrupted，不含这一轮。取消之后再读 `result()` 的代码现在要处理 `RunCancelled` |
| 在请求了 Tool 的回复期间取消：回复读完后以 `RunCancelled` 结束，checkpoint 里有它的文本和调用 | 立即结束，这一轮不在 checkpoint 里：恢复时这次调用重新发起 |
| 被取消的那次调用的 token 计入 `usage` | 不计入：剩下的部分不再向 Provider 索取，而用量在回复结束时才报告 |

## v1.2.0

没有破坏性改动。新增：`ModelCallStarted` 事件、`MessageCompleted.finish_reason` 和
`CompactionNotice.usage`（见[模型收到了什么](observability.md#模型收到了什么)）。逐个匹配事件类型的
代码要跳过不认识的类型，[承诺范围](stability.md#承诺范围)里有说明。

## v1.1.1

一处 bug 修复，改变了 `lovia web` 对[设置 → MCP](web-settings.md#mcp-服务器) 里添加的服务器发送的内容。

| 以前 | 现在 |
| --- | --- |
| 设置里的服务器中的 `${VAR}` 和 `${VAR:-default}` 按原样发送 | 每次连接时用 lovia web 的环境变量填入；引用了未设置变量的服务器不会连接，它那一行会写明是哪个 |

## v1.1.0

没有破坏性改动。新增：MCP 服务器可以在调用中途[向用户提问](mcp.md#向用户提问的服务器)
（`MCPServer(elicitation=…)`、`create_app(elicitations=…)`）；不传 handler 就不开启，`lovia web`
已经接好。

## v1.0.0

没有破坏性改动：能在 v0.9.504 上运行的代码，在 1.0 上照样运行。从更早的 0.9 版本升级，请从你的
版本往上读下面各节。本页从 v0.9.352 开始，更早的版本不在此列。

## v0.9.500

浏览器配对（v0.9.496）撤掉了：它让每个浏览器多一步，却仍挡不住以你身份运行的程序，包括 Agent 的 shell。
回环地址上的 `lovia web` 和 v0.9.496 之前一样应答任何浏览器和脚本，并且新增拒绝别的网站或端口上的页面：
每种模式挡住谁，见 [Web 安全](web-security.md#挡住谁)。

| 以前 | 现在 |
| --- | --- |
| 浏览器要配对一次：通过首次启动打开的链接，或设置 → 通用 → 配对另一个浏览器 | 任何浏览器直接打开 `http://127.0.0.1:5683`，不用配对。`~/.lovia/web-pairings-*.json` 可以删掉 |
| `lovia web --no-open`、`LOVIA_WEB_NO_OPEN=1` | 已移除，首次启动也不再打开浏览器：去掉这个参数（现在它是未知参数，会报错） |
| 本机脚本要发送 `LOVIA_WEB_TOKEN`，否则得到 `401 pairing_required` | 服务没有 token 时不需要凭据；用 `LOVIA_WEB_TOKEN` 启动的服务照旧需要 |
| 反向代理后面、没有 token 时，`--allowed-host` 用来写明配对的地址 | 页面上的每个修改都需要它：nginx 默认 `Host` 下，页面发来的 POST 会得到 `403 local_origin_required`（它的 `Origin` 是公网名字），直到用 `--allowed-host NAME` 写明 |
| 扩展的页面脚本必须用 `lovia.fetch` | `lovia.fetch` 仍会加路径前缀、处理 401；没有 token 的服务上，裸的 `fetch('/api/…')` 重新可用；`lovia.fetch('//other.host/…')` 不再抛错。`ctx.api` 没有变化 |
| 回环地址上的 `serve(app)` 会配对浏览器并打开一个 | 两样都不做；`token=` 和 `auth=` 没有变化 |

## v0.9.498

0.9.465 之前的 lovia 安装的扩展重新可以加载（v0.9.493 曾经不再加载它）：第一次启动时，lovia
在它的 `extension.json` 里写明它那个没有名字的 `site/`，只写一次，无需手动处理。完全没有
site 目录的扩展会说明怎样恢复：有记录的来源时，在 设置 → 扩展 里**更新**；没有时，卸载后
用它的安装包重新安装。

## v0.9.497

lovia 随包提供一个技能 `write-lovia-extension`：加载扩展的地方，助手就知道怎样编写、测试和交付一个扩展。见[技能](web-settings.md#skills)。

| 以前 | 现在 |
| --- | --- |
| `Extensions.app_options()` 的 `extension_skills` 只有扩展自带的技能目录 | 第一项是 lovia 自己的（`kind` 为 `"builtin"`），所以传了它的自建应用也会有这个技能：不想要就去掉这一项。`lovia.web.testing.serve_extension()` 只提供扩展自己的技能 |

## v0.9.496

lovia 在回环地址上托管、既没有 `token` 也没有 `auth` 的应用——`lovia web`、`lovia web --app`、
`serve(app)`——不再应答本机上的每个程序，包括 Agent 自己的 shell。浏览器要先配对。（已在
[v0.9.500](#v09500) 撤掉。）

| 以前 | 现在 |
| --- | --- |
| 任何浏览器打开 `http://127.0.0.1:5683` 都能用 | 首次启动会在浏览器里打开一次性配对链接，这个浏览器从此保持配对：直接打开地址或书签即可，重启后也一样。其他浏览器通过设置 → 通用 → 配对另一个浏览器 来配对。加 `--no-open`、设 `LOVIA_WEB_NO_OPEN=1` 或通过 SSH 时改为打印链接 |
| 脚本或 `curl` 不带凭据调用本地 API | 会得到 `401 pairing_required`。启动服务时设置 `LOVIA_WEB_TOKEN`（或构建应用时传 `token=`），并发送 `Authorization: Bearer <token>`；浏览器这时改为询问这个 token |
| 输出被重定向（作为服务运行、写入日志文件）时，打开打印的地址就能用 | 这种情况下不打印配对链接：在终端里启动一次来配对浏览器，或设置 token |
| 扩展的页面脚本用裸 `fetch('/api/…')` 调用 API，或把 API 路由放进 `src` | 改用 `lovia.fetch`：它会带上浏览器的配对。除事件流和 lovia 自己的文件 URL（工作区文件、附件、工具图片、日志）外，每个路由都需要它 |
| Agent 的文件工具能读浏览器的配置目录（`~/Library/Application Support/Google/Chrome`、`~/.mozilla` 等） | 和凭据存储一样被拒绝 |

## v0.9.495

`lovia web init-extension DIR` 新建一个独立的扩展项目；扩展在 `host` extra 里声明它运行在哪个 lovia 上。见[新建项目](web-writing-extensions.md#新建项目)和[声明需要的 lovia 版本](web-writing-extensions.md#声明需要的-lovia-版本)。

| 以前 | 现在 |
| --- | --- |
| 安装或更新的结果里有第二份 `lovia`（写在 `dependencies` 里，或来自某个依赖）时，照样保留，和正在运行的 lovia 并存 | 拒绝，已安装的版本保持不变。把 lovia 从 `dependencies` 里去掉，在 `[project.optional-dependencies]` 下声明为 `host = ["lovia[web]>=X.Y.Z"]` |
| 只有扩展自己代码里的版本检查（`_check_lovia()`） | `host` extra 在保留安装或更新结果之前、每次导入之前，和正在运行的 lovia 比较：不在范围内的，安装时拒绝；lovia 变了之后则加载失败（那一行写明原因）。装一个范围内的 lovia，或装为当前 lovia 发布的扩展版本 |
| `host` extra 留空，或里面不是一条 lovia 版本范围时，不起作用 | 拒绝：只写一条，`lovia` 或 `lovia[web]` 加版本范围 |

## v0.9.494

`customize` 改动了 `lovia web` 每个对话都要重建的部分时，以前会被悄悄丢掉，现在直接拒绝；扩展可以自带技能。见[`customize` 能改什么](web-writing-extensions.md#customize-能改什么)。

| 以前 | 现在 |
| --- | --- |
| `customize` 替换了基础 `instructions`、工作区或 `Skills` 插件，照样提供服务，换个对话改动就丢了 | 拒绝：扩展的 `customize` 被跳过，那一行写明原因；`default_app(customize=)` 的抛 `UserError`。指令用 `agent.with_instructions(fn)` 追加；技能用 `Extension(skills=...)` 提供，或在设置 → 技能里添加目录 |
| 扩展的 `customize` 可以和设置里的 MCP 插件重名，也可以替换前一个扩展的 `approval_handler` | 拒绝并给出提示：自己的 `MCP(...)` 传 `name=`；agent 保留第一个扩展设置的处理器 |
| `customize` 往 `agent.tools` 里追加之后抛错，下一个扩展拿到的 agent 上仍有这个工具 | 每个扩展拿到各自的列表：失败不留下任何改动 |
| 不检查 `scripts`、`styles` 里的名字；`"/view.js"` 当作 `"view.js"` | 每一项都必须是 `static` 里的文件，按它在 `static` 里的相对路径写，否则扩展加载失败 |
| `app_options()` 给出 `ui`、`lifespan` 和 `customize` | 还给出 `extension_skills`，是 `default_app` 的参数：继续整个传 `**extensions.app_options()` |

## v0.9.493

0.9.465 之前的 lovia 安装的扩展不再加载。见[扩展](web-settings.md#扩展)。

| 以前 | 现在 |
| --- | --- |
| `extension.json` 没有写明 site 目录时（0.9.465 之前安装的，或手工放进去的），加载 `<home>/extensions/<id>/site/` | 这一行显示加载失败。想原样保留，在它的 `extension.json` 里加上 `"site": "site"`；或在 设置 → 扩展 里**更新**它，从记录的来源重新安装。两种做法都保留它的 `data/`。不要卸载：卸载会删掉它的数据 |

## v0.9.492

1.0 之前把扩展的契约定下来：连接信号改用和页面一样的名字，扩展作者能依赖哪些接口见[稳定性](stability.md#承诺范围)。

| 以前 | 现在 |
| --- | --- |
| `ctx.events()` 每次（重新）连上给出 `("connected", {})`，流结束时给出 `("disconnected", {})` | 改为 `("open", {})` 和 `("close", {})`，只发新名字：匹配 `"open"` 去读现状 |
| `from lovia.http_config import client_options` | `from lovia import client_options`；旧路径仍能导入，但不作承诺 |
| `from lovia.web.extensions import *` 也会带上 `Extensions` | 只有 `Extension` 和 `ExtensionContext`；`Extensions` 请按名字导入 |

## v0.9.490

网页界面在发审批卡片之前，先问 Agent 的 `approval_handler`。见[审批](web-ui.md#审批)和
[`review()`](tools.md#工具审批)。

| 以前 | 现在 |
| --- | --- |
| 网页对话里从不调用 Agent 的 `approval_handler`，总是由卡片决定 | 先问它（`async def` 的最多等 10 秒）；它明确批准时这一次调用不出卡片直接运行，其余回答照常发卡片。拿不准时返回 `"ask"`——`"deny"` 和 `False` 也只是发卡片。阻塞的 `POST /api/chat` 不变 |
| `approval_resolved.cause` 只有 `user`、`cancel`、`policy` | 还可能是 `reviewer`（搭配 `approved: true`），之前没有 `approval_required`；对话的 `approvals` 里 `cause` 也会是这个值。按先前卡片记状态的客户端要为这个 id 新建一条记录 |
| 查已记住的授权期间切换了权限模式，旧模式下的授权仍可能批准这次调用 | 按新模式重新判定：新模式允许或拒绝时按 `policy` 结算，否则按新模式的问法发卡片 |

## v0.9.489

助手的工具不再能读取 `lovia web` 的扩展目录。见[工作区](workspace.md#模式)和[扩展](web-settings.md#扩展)。

| 以前 | 现在 |
| --- | --- |
| 助手能读 `<home>/extensions/`（写入被拒绝） | 任何模式下读写都拒绝，自定义的 `--home` 也一样；`<home>/dev-extensions/` 同样如此。要改扩展的代码，打开它的源码项目 |
| `PROTECTED_CONFIG` 里有 `~/.lovia/extensions` 的写入规则 | 改放在 `CREDENTIAL_PATHS` 里，读写都拒绝，并加上 `~/.lovia/dev-extensions` |
| `project_agent(agent, root, config, policy=)` | `project_agent(agent, root, config, deployment=)`：指令读取的规则和受保护的目录都从 deployment 得出 |

## v0.9.453

运行记录比对话活得久：花掉的用量留下来用于统计，对话的内容一点不留。见
[运行记录](http-api.md#运行记录)。

| 以前 | 现在 |
| --- | --- |
| 删除对话会删掉它的运行记录 | 带 `usage` 的记录会留下，`session_id` 和 `error` 为 `null`；当时还没结束的读作 `cancelled`。从全部历史里列某个对话的运行时，跳过 `session_id` 为 `null` 的记录 |
| 删除定时任务会删掉它启动过的全部运行记录 | 只删掉没有启动 Run 的触发记录；它启动过的 Run 仍留在各自对话的历史里 |

## v0.9.443

`--readonly` 和 `--no-workspace` 现在也让设置页不能在服务器上启动新命令。

| 以前 | 现在 |
| --- | --- |
| 在 `--readonly` 或 `--no-workspace` 下，设置 → MCP 能添加、修改、测试 stdio 服务器，能打开项目 `.mcp.json` 里的服务器，能安装或更新扩展 | 都会被拒绝，返回 `403 workspace_locked`。HTTP 服务器、开关和删除服务器、卸载扩展仍然可以；已配置的照常运行。要添加，去掉这个参数重启，或直接改 `config.json` |

## v0.9.440

[稳定性](stability.md)的承诺范围收窄了：类只承诺文档里写到的成员；`data-part` 只承诺结构性的那一组；
i18n 承诺机制，不承诺页面自己的 key 名；只服务于内置页面的路由在 [HTTP API](http-api.md) 中标为
**UI 内部接口**，不再承诺。这些内容在本版本里都没有变化；今后哪些可能变，见
[不作承诺](stability.md#不作承诺)。

| 以前 | 现在 |
| --- | --- |
| `lovia.on('agent', ({ agent }) => …)` | 改用 `lovia.on('state', (s) => …)` 读 `s.agent`：任何字段变化都会触发 `state`，所以要和上次看到的值比较 |
| `lovia.on('view', ({ view }) => …)` | 同上，读 `s.view`。`state` 在页面当前任务结束后发出，不是在变化的当时。用这两个已移除的名字调用 `lovia.on` 会抛错 |
| `lovia web --trusted`、`--auto-allow`、`--max-turns`、`--max-retries`、`--max-tokens`、`--no-followups`、`--no-memory`、`--no-subagents`、`--instructions`、`--instructions-file`、`--memory-dir`（0.9.146 已移除）会报错退出，并说明各自改到了哪个设置 | argparse 的 "unrecognized arguments"。这些设置在 `config.json` 里（见[设置](web-settings.md#助手)） |
| `LOVIA_WORKSPACE_MODE`、`LOVIA_AUTO_ALLOW`、`LOVIA_MAX_TURNS`、`LOVIA_MAX_RETRIES`、`LOVIA_FOLLOWUPS`、`LOVIA_MEMORY_DIR`、`LOVIA_INSTRUCTIONS_FILE`、`LOVIA_MAX_TOKENS` 同样会让 CLI 报错退出 | 被忽略。原来靠 `LOVIA_WORKSPACE_MODE=readonly` 保持只读的服务，现在要传 `--readonly` |

## v0.9.439

1.0 之前收窄公开的 Python 接口：一个包导出的名字，就是[稳定性](stability.md)承诺的范围。从包里
移出的名字仍然可以从子模块导入，但不在承诺范围内，可能在任何版本中变化。没有任何名字被改名，
下表每一行都只是导入路径的变化。

| 以前 | 现在 |
| --- | --- |
| `from lovia import AnthropicProvider, OpenAIChatProvider, Provider` | `from lovia.providers import ...` |
| `from lovia import InMemorySession, InMemoryCheckpointer` | `from lovia.stores import ...` |
| `from lovia import ResultStore, FileResultStore` | `from lovia.context import ...` |
| `from lovia import OpenAIEmbedder, SkillsError, SkillNotFoundError` | `from lovia.plugins import ...` |
| `from lovia import MCPError` | `from lovia.plugins.mcp import MCPError` |
| `lovia.ContextPolicy` | `lovia.context.policy.ContextPolicy`（不作承诺） |
| `lovia.Checkpointer`、`RunHead`、`RunSnapshot` | `lovia.checkpointer`（不作承诺） |
| `lovia.InvalidToolArguments` | `lovia.exceptions.InvalidToolArguments`（不作承诺）；`except ToolError` 可以捕获它 |
| `lovia.providers.supports_vision` | `lovia.providers.base.supports_vision`（不作承诺） |
| `lovia.transcript`：`messages_to_entries`、`input_to_entries`、`split_system`、`leading_system_count`、`unanswered_tool_calls`、`has_images`、`without_images`、`to_json_safe` | 导入路径不变，但不再列入 `__all__`：不作承诺 |
| `lovia.tracing.SpanName` | 已移除。直接用字符串比较 span 名：`"run"`、`"model_call"`、`"tool_call"` |
| `lovia.tracing.NoopTracer` | 导入路径不变，但不再列入 `__all__`：不作承诺。不传 `tracer=` 即可 |
| `lovia.tools`：`Permission`、`PermissionFn`、`ToolPolicy`、`ToolInvoker`、`ToolResultRenderer`、`result_to_text` | `lovia.tools.base`（不作承诺） |
| `lovia.tools`：`HumanQuestion`、`QuestionOption`；`ProgressReporter`；`html_to_markdown` | `lovia.tools.human`；`lovia.tools.progress`；`lovia.tools.page`（不作承诺） |
| `lovia.plugins`：`Index`、`Doc`、`Hit`、`Fusable`、`HybridIndex`、`KeywordIndex`、`VectorIndex`、`NotesStore`、`FileNotesStore` | `lovia.plugins.memory`（不作承诺） |
| `lovia.plugins`：`SkillSource`、`SkillCatalog`、`DirectorySkillSource`、`Skill`、`SkillFilter` | `lovia.plugins.skills`（不作承诺） |
| `lovia.plugins`：`ChildSpec`、`RunChildFn`、`ForkSeed`、`DeliverFn` | `lovia.plugins.subagents`（不作承诺） |
| `lovia.plugins`：`TodoList`、`TodoStatus`、`render_todos`；`ViewInjector` | `lovia.plugins.todo`；`lovia.plugins.base`（不作承诺） |
| `lovia.plugins.mcp`：`MCPServer`、`MCPServerLike`、`normalize_schema`、`render_mcp_content` | 导入路径不变，但不再列入 `__all__`：不作承诺 |
| `lovia.context`：`ContextPolicy`、`CompactionRequest`、`ContextResult` | `lovia.context.policy`（不作承诺） |
| `lovia.context`：`Summarizer`、`transcript_to_text`；`REQUIRED_SECTIONS`、`SUMMARY_SYSTEM_PROMPT`、`SUMMARY_WRAPPER` | `lovia.context.summarizer`；`lovia.context.prompts`（不作承诺） |
| `lovia.context`：`Stage`、`StageContext`、`ClearToolResults`、`OffloadToolResults`、`SummarizeHistory`、`TruncateHistory` | `lovia.context.stages`（不作承诺） |
| `lovia.context`：`CompactionState`、`OffloadRecord`、`SummaryState`；`TokenBudget`、`TokenCounter` | `lovia.context.state`；`lovia.context.tokens`（不作承诺） |
| `lovia.workspace`：`CommandResult`、`DirEntry`、`EditResult`、`FileBytes`、`FileChange`、`FileContent`、`GrepMatch`、`ProcessChunk`、`ProcessOutput`、`ProcessStart`、`ProcessStatus`、`WorkspaceMode` | `lovia.workspace.types`（不作承诺） |
| `lovia.workspace`：`LocalWorkspaceSession`；`FileTooLargeError`；`FileOp` | `lovia.workspace.local`；`lovia.workspace.errors`；`lovia.workspace.policy`（不作承诺） |
| `lovia.workspace.Verdict` | `lovia.Verdict` |
| `lovia.workspace`：`Decision`、`merge_verdicts` | `lovia.approvals`（不作承诺） |
| `lovia.workspace`：`DANGEROUS_COMMANDS`、`CREDENTIAL_PATHS`、`PROTECTED_CONFIG` | `lovia.workspace.rules`（不作承诺）。`DEFAULT_BASELINE` 保留，`from lovia.workspace import READ_ONLY, DEV_TOOLS, IRREVERSIBLE` 也照旧 |
| `lovia.workspace`：`WorkspaceLike`、`WorkspaceSession`、`ShellExecutor`（以前可以导入，但从未列入 `__all__`） | `lovia.workspace.protocol`（不作承诺） |
| `lovia.workspace`：`WorkspaceSessionBinding`、`setup_workspace`、`with_workspace`（以前可以导入，但从未列入 `__all__`） | `lovia.workspace.workspace`（不作承诺） |
| `lovia.web.RunDepsFn` | `lovia.web.run_deps.RunDepsFn`（不作承诺） |

事件基类现在只按一个标准划分，即事件关于什么：

| 以前 | 现在 |
| --- | --- |
| `events.ErrorEvent` | 已移除。直接订阅 `ToolCallFailed` 和 `ModelRetrying` |
| `ToolCallFailed` 是 `ErrorEvent` | 改为 `ToolEvent`：订阅 `events.ToolEvent` 的 handler 和对它的 `isinstance` 判断现在也会收到它 |
| `ModelRetrying` 是 `ErrorEvent` | 改为 `TurnEvent`：订阅 `events.TurnEvent` 的 handler 和对它的 `isinstance` 判断现在也会收到它。它和 `TurnStarted` 一样带 `agent` 和 `turn`，手动构造时要传这两个字段 |
| `lovia.events` 没有 `__all__` | 现在列出 `Event`、六个基类、19 个事件和 `CompactionNotice`。`from lovia.events import *` 不再带出 `ToolCall`、`Usage`、`TranscriptEntry` |

v0.9.385 到 v0.9.438 之间，只有下面几个版本改动了承诺范围。

## v0.9.426

| 以前 | 现在 |
| --- | --- |
| `/review` 命令及其文案键 `command.review` | 已移除。直接用自己的话要求审查，或者加一个 `review` [技能](skills.md) |

## v0.9.409

| 以前 | 现在 |
| --- | --- |
| 文案键 `composer.queuePlaceholder`、`composer.queueSend`、`composer.queueTip` | 已移除：运行中按 Enter 改为插话，不再排队。删掉你对它们的覆盖（见[文案与语言](web-customizing.md#文案与语言)） |

## v0.9.401

| 以前 | 现在 |
| --- | --- |
| `lovia web` 默认监听 `8000` 端口 | 改为 `5683`。想保留原地址，传 `--port 8000` 或设 `LOVIA_PORT=8000`（见 [CLI 选项](web-settings.md#cli-选项)） |
| `--log-level` / `LOVIA_LOG_LEVEL` 默认 `info` | 改为 `warning`。传 `--log-level info` 可以重新看到每次运行的步骤和每个 HTTP 请求 |

## v0.9.395

| 以前 | 现在 |
| --- | --- |
| `lovia.workspace.SCRATCH_DIR`（`"tmp"`）：Agent 在根目录里的临时文件夹 | 已移除。临时文件放在主机临时目录下、这个根目录专用的文件夹里（见 [Workspace](workspace.md#后台进程)） |

## v0.9.384

追问建议改由对话自己的模型写在回答里，用 [`#ask` 链接](web-server.md#追问建议)表示，不再在回答之后单独调用一次模型。

| 以前 | 现在 |
| --- | --- |
| `create_app(followups=True)`：每次运行结束后单独调用一次模型，在回答下方画出建议按钮 | 同一个开关给每个对话的 Agent 加一小段指令；模型可以在回答末尾写 `- [问题](#ask)` 链接，页面把它们画成点一下就发出的按钮。子任务对话的 Agent 不会收到这段指令 |
| `create_app(followups=my_fn)`，传入 `FollowupFn` | 已移除。传 `followups=False`，在 Agent 的 `instructions` 里写明何时输出 `[问题](#ask)` 链接，页面同样会发送它们 |
| `create_app(followup_model=...)` | 已移除：不再有单独的调用，去掉即可 |
| `lovia.web.FollowupFn`、`FollowupRequest`、`generate_followups`；`lovia.web.followups.FOLLOWUP_INSTRUCTIONS`、`parse_followups`、`coerce_suggestions` | 已移除 |
| `POST /api/sessions/{id}/followups` | 已移除（404） |
| `/api/info` 的 `features.followups` | 已移除 |
| 辅助角色（设置 → 模型）负责标题和追问建议 | 只负责标题 |

## v0.9.379 – v0.9.383

承诺范围内没有破坏性改动。新增的
[`create_app(settings_dir=)`](web-server.md#模型在设置里配) 在 `/api/info` 里报告 `features.chat_model`
为 true、`features.settings` 为 false，所以你自己的客户端如果按 `features.settings` 决定是否提供模型设置，
改看 `features.chat_model`（见[功能开关](http-api.md#功能开关)）。

## v0.9.378

| 以前 | 现在 |
| --- | --- |
| [视图](web-extensions.md#视图)的容器除了让出顶栏高度，没有内边距 | 给内容留了内边距：顶栏下方 8px，左右 20px，底部 40px。自己加了内边距的视图去掉自己的那份，或者用 `[data-part="view"] { padding: var(--lv-topbar-h) 0 0; }` 保留原来的容器 |

## v0.9.377

| 以前 | 现在 |
| --- | --- |
| `registerMessageAction` 的 `icon` 是全小写单词、又不是内置图标名时（`'thumbsup'`），把这个词当文字画出来 | 抛出错误，并列出内置图标名。其他文字（`'👍'`、`'OK'`）照旧当文字显示；`registerView` 的 `nav.icon` 现在也接受文字 |
| `index.html` 里填了页面没有的 block，渲染时直接丢掉 | `create_app` 抛出 `UserError` |
| 字符串 `toast.extensionFailed` 只有 `{name}` | 多了 `{reason}`，即错误信息 |
| 直接放在 `topbar_actions` 或 `composer_actions` 里、不带 class 的 `<button>`、`<a>`、`<select>` 保持浏览器原生外观 | 画成页面在那里自带控件的样子。想保留自己的样式，给元素加一个 class |
| `lovia.web.auth.token_dependency`（v0.9.363 起不再导出） | `from lovia.web import require_token`：token 检查，给你自己的路由用 |

## v0.9.376

| 以前 | 现在 |
| --- | --- |
| `[data-part="background"]`（从未写进文档） | `[data-part="background-list"]` |
| 后台面板和文件面板里的 `data-part` 值 `open`、`stop`、`ended`、`clear`（从未写进文档） | 已移除：它们是内部钩子，不是页面部件 |
| `localStorage` 键 `lovia.plan.open` | `lovia-plan-open`。页面写入的每个键现在都以 `lovia-` 开头 |

## v0.9.375

| 以前 | 现在 |
| --- | --- |
| `ui_result` 的信封超过工具输出上限时被截断，卡片把它当文本显示 | `ui_result` 在工具调用里抛出 `ToolError`：少返回一些，或用 `put_ui_data` 保存完整数据（见[大块数据](web-extensions.md#大块数据)） |

## v0.9.370 – v0.9.374

承诺范围内没有破坏性改动。

## v0.9.369

工作区成为插件。

| 以前 | 现在 |
| --- | --- |
| `Agent(workspace=ws)` | `Agent(plugins=[ws, ...])`，工作区放在最前 |
| `agent.workspace` | `workspace_of(agent)`（`lovia.workspace`） |
| `agent.clone(workspace=ws)` | `agent.clone(plugins=[ws, ...])` |
| 自定义 `WorkspaceLike` 以 `workspace=` 传入 | 给它 `name = "workspace"` 和一个返回 `await setup_workspace(self, ctx)` 的 `setup`，再放进 `plugins` |
| 不带目录的 `Subagents()`：子 agent 没有父 agent 的任何插件 | 子 agent 保留父 agent 除 `Subagents` 外的插件（工作区、MCP、Skills、Todo 等）。在 lovia web 里还会去掉 `Memory` 和 `Scheduling` |

## v0.9.368

没有改名，有两处行为变化。

| 以前 | 现在 |
| --- | --- |
| Anthropic 提示词缓存默认关闭，除非设置了 `cache_system` | 官方 API 默认开启，兼容网关仍默认关闭。设 `cache_system: False` 可关闭 |
| `@tool(strict=True)` 不管 schema 什么形状都标记为 strict | 发送 schema 的 strict 形式；没有 strict 形式的签名（比如带 `dict[str, X]` 参数）抛出 `UserError`，这时去掉 `strict=True` |

## v0.9.367

| 以前 | 现在 |
| --- | --- |
| `lovia.eval` | 已移除。用普通断言给 `RunResult` 打分，或用另一个 `Agent` 当评委（见[测试](testing.md)） |
| `LOVIA_EVAL_JUDGE_MODEL` | 随 `lovia.eval` 一起移除 |
| 从 `lovia.context` 导入 `render_view`、`clear_marker`、`offload_marker`、`summary_entry` | 不再导出（仍在 `lovia.context.render` 中，不在承诺范围内） |
| 在 `Compaction(stages=[...])` 里放自定义压缩 stage | `stages=` 用来挑选、排序和配置内置 stage。新的决策类型需要自定义 `ContextPolicy`（见[上下文管理](context.md)） |

## v0.9.366

| 以前 | 现在 |
| --- | --- |
| `spawn_subagent` / `send_to_subagent` 的结果文本里写着任务 id（`[spawn <id>]`） | 文本不再带 id。从结果的 `raw` 读取：`{"subagent": {"id", "agent", "spawn", "kind"}}`，或读 `tool_result` SSE 帧和 session 中 `tool` 消息上的 `task` |

这个版本之前的对话保留旧文本：其中较早的任务无法继续追问，卡片也没有“查看任务”按钮。

## v0.9.365

| 以前 | 现在 |
| --- | --- |
| `lovia.transcript.safe_window` | 已移除。要去掉中间的条目，只在 `lovia.context.render.pair_safe_cuts()` 认为安全的位置截断（不在承诺范围内） |

## v0.9.364

| 以前 | 现在 |
| --- | --- |
| `InMemoryResultStore`（`lovia`、`lovia.context`） | 已移除。没有结果存储时，召回会退回到 transcript |
| `ContextCompacted.entries_before` | 已移除。处理函数从 `ctx.entries` 读取完整 transcript |
| `lovia.transcript.assistant_to_entries` | 已移除 |
| `MCPConnection.refresh_tools()` | 已移除 |
| `SkillsError` 继承 `Exception`，提示用两个空格直接拼在后面 | 继承 `LoviaError`：`except LoviaError` 能捕获它，提示渲染为 `\n  hint: ...` |

## v0.9.363

这个版本包含 #743、#748、#749（web）和 #755（MCP）。

**MCP**

| 以前 | 现在 |
| --- | --- |
| `MCPServer(auto_reconnect=...)`、`MCPConnection.auto_reconnect` | 已移除。运行中途断开的服务器会报告为工具错误，不再重连 |

**`lovia.web`（Python）**

| 以前 | 现在 |
| --- | --- |
| 从 `lovia.web` 导入 `RouterDeps`、`build_api_router`、`wire_subagents`、`subagent_deliver`、`QuestionRegistry`、`token_dependency` | 不再导出。不带页面提供 API 时，挂载 `create_app(agent, ui=False)`（见 [HTTP API](http-api.md#挂载-create_app-应用)）。`create_app(wire_subagents=...)` 不变 |
| `ChatUI(empty_title=, empty_description=, empty_examples=)` | `ChatUI(welcome_title=, welcome_description=, welcome_examples=)` |

**HTTP API**

| 以前 | 现在 |
| --- | --- |
| `/api/workspace*`、`/api/memory`、`/api/skills` 上的 `?session=` | `?session_id=`（`/api/originals*` 和 `/api/config/project/mcp` 也一样，它们不在承诺范围内） |
| 聊天请求里的 `workspace` | `workspace_root` |
| `/api/info` 的 `features` 是自由的字典，含 `scheduling` 和 `events` | 固定的一组 key，始终都在（见[功能开关](http-api.md#功能开关)）。`scheduling` 和 `events` 已去掉：每个服务都有这两项 |
| run 的错误是字符串：运行记录的 `error` 加 `error_code`、定时任务的 `last_error`、对话摘要的 `error`、`run_finished.error` | 各处统一为 `{message, code}` 或 `null`（见[运行错误](http-api.md#运行错误)）。`error_code` 并入 `error` |

这些改动都没有保留旧名的别名。页面自己的 URL（`/?session=<id>`）不变。

**Web 页面（`window.lovia`）**

| 以前 | 现在 |
| --- | --- |
| `lovia.openSession(id)` | `lovia.openChat(id)` |
| `lovia.on('session', fn)` | `lovia.on('chat', fn)`，载荷仍是 `{ sessionId }` |
| `lovia.registerToolView(name, view)` | `lovia.registerToolCard(name, card)` |
| `lovia.d.ts` 中的全局类型 `View`、`ViewContext`、`MessageRef`、`MessageAction`、`SlashCommand` | `LoviaView`、`LoviaViewContext`、`LoviaMessageRef`、`LoviaMessageAction`、`LoviaCommand`；新增 `LoviaRenderer`、`LoviaRenderContext`、`LoviaSnapshotContext`、`LoviaToolInfo`、`LoviaToolCard` |
| `register*` 调用忽略不认识的字段 | 抛出指明该字段的 `TypeError`，拒绝类实例，并保存对象冻结后的浅拷贝 |
| 组件 kind 不受限制 | 以 `lovia.` 开头的 kind 保留给 lovia：`registerRenderer` 和 `ui_result` 会拒绝 |

## v0.9.352 – v0.9.362

承诺范围内没有破坏性改动。这期间页面的 JavaScript 模块移进了按功能划分的目录（`js/api.js` →
`js/core/api.js`，以此类推）；它们属于内部实现，旧路径会返回 404。
