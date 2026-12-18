# MCP elicitation：工具调用中途向人要输入

> 状态：已实施，随 lovia 1.1.0 发布。PR 1（core）在分支 `feat/mcp-elicitation`，PR 2（web）在 `feat/mcp-elicitation-web`。实施时与本稿不同的几处见文末两节"实施记录" · 2026-12-18 · 基线 `main` `9d867c20`（lovia 1.0.0），`mcp` SDK 1.27.1
>
> 范围：core 只动 `lovia/plugins/mcp.py`；web 新增 `web/elicitations.py` 和 `static/js/chat/elicitation-card.js`，其余是接线。`runtime/`、`runner.py`、`events.py`、`exceptions.py`、`approvals.py`、`web/waiting.py`、`web/questions.py`、配置 schema 都不改。
>
> 第 2 版相对初稿改了什么，见文末"修订记录"。

## 结论

做，表单和 URL 两种模式都做，整个功能自成一块，可以整体删掉。

- core 加一个钩子：`MCPServer(elicitation=handler)`。不传就和 1.0 完全一样。
- `lovia web` 默认接上：一张表单卡片（或"打开链接"卡片），答了就把回答交回服务器。
- 没人答：10 分钟后回 `cancel`，卡片失效，服务器返回的工具结果照常给模型。**不暂停、不重跑、不续答。**

| # | PR | 范围 | 量级（源码 / 测试） |
| --- | --- | --- | --- |
| 1 | core：钩子、调用归属、调用结束即取消、`-32042`、文档 | `plugins/mcp.py`、`docs/{en,zh}/mcp.md`、两份 README 各一行 | ~150 / ~250 |
| 2 | web：登记处、两个帧、一个接口、表单卡片和 URL 卡片、文档；**版本统一升到 1.1.0** | `web/`、`docs/{en,zh}` 的 web 和 http-api | ~420 / ~300 |

两个 PR 共用一个版本号：PR 1 不动版本（合并不触发发布），PR 2 把三处版本一起改成 1.1.0。不加依赖、不加表、不加配置项、不升 `CONFIG_VERSION`。

## 1. 做不做、做多少

**做。** 回调必须在 `ClientSession` 构造时传入（`mcp/client/session.py:118`），而构造在 `MCPConnection._open_session` 里（`plugins/mcp.py:438`），用户代码够不着，所以不是一段十行的用户侧配方能解决的。表单模式自 2025-06-18 起就在规范里，不是实验功能。

**两版规范的差别，决定了 lovia 自己的 API 长什么样：**

| | 2025-11-25（SDK 现在说的） | 2026-07-28 |
| --- | --- | --- |
| 怎么送到 | 服务器主动发 `elicitation/create`，连接上任何时刻都可以 | 装在 `tools/call` 的 `InputRequiredResult.inputRequests` 里返回；客户端带着 `inputResponses` 和 `requestState` **重发原请求** |
| 能力声明 | `initialize` 时一次 | 每个请求的 `_meta` 里 |
| URL 模式 | `elicitationId`、`notifications/elicitation/complete`、`-32042` 错误 | 这三样都没了，靠重发和 `requestState` |

所以钩子不能是"会话级回调"，也不露出 SDK 的 `RequestContext`、`ElicitResult`、`elicitationId`。它是：**"这次工具调用要一份输入：`(请求, 这次 run 的 ctx) → 回答`"**。2025 版由连接把请求归到在跑的调用上（§2）；2026 版请求本来就长在调用的返回里，`_invoke_once` 里加一个循环就接上，用户的 handler 一行不用改。

**URL 模式：做，随这个系列一起。** 评估下来确实简单：

| 部分 | 接不接 | 量 | 理由 |
| --- | --- | --- | --- |
| `mode: "url"` 的请求 | 接 | core 0 行（`Elicitation.url` 一个字段）；web 卡片 ~70 行 | SDK 只要有回调就同时声明 `form` 和 `url`（`session.py:154`–`159`），关不掉。声明了却一律拒绝，不如做了 |
| `-32042`（`URLElicitationRequiredError`） | 接，最小的一种 | core ~20 行 | 这是 2025 版里第三方 OAuth 的主流写法（规范自己的示例就用它）。不接的话，模型只拿到一句"This request requires more information"，URL 在 `error.data` 里，谁也看不到 |
| `elicitationId` | 不接 | — | 只用来对上完成通知；2026 版删了 |
| `notifications/elicitation/complete` | 不接 | — | 可选、不保证送达、2026 版删了。调用内的 URL 请求不需要它：服务器自己等用户办完再返回结果 |
| `-32042` 之后自动重试 | 不接 | — | 不知道用户何时办完。交给模型：见下 |

`-32042` 的处理：`_call` 里认出这个错误码，就在这次调用自己的任务里（`ctx` 就在手边，归属没有歧义）对 `data.elicitations` 逐个调 handler，然后照旧以 `MCPError` 结束这次调用，只是话说清楚了：用户同意并打开了 → `hint="Call the tool again once the user has finished in the browser."`；用户拒绝 → 说用户拒绝了。没有 handler 时也改一处：`hint` 写明"服务器要用户打开一个链接，传 `MCPServer(elicitation=...)` 才能显示"。这正好是 2026 版"调用返回一份待办输入"的前身，不是在将要消失的东西上搭功能。

## 2. core API

```python
# lovia/plugins/mcp.py
@dataclass(frozen=True)
class Elicitation:
    server: str | None            # MCPServer.name
    message: str
    schema: JsonObject | None     # 表单模式的 requestedSchema；URL 模式为 None
    url: str | None = None        # 只有 URL 模式有

ElicitationAnswer = Mapping[str, Any] | Literal["decline", "cancel"]
ElicitationHandler = Callable[
    [Elicitation, RunContext[Any] | None], Awaitable[ElicitationAnswer]
]

# MCPServer 和 MCPConnection 各多一个字段：
#   elicitation: ElicitationHandler | None = None
```

- **钩子在 server 上**，不在 `MCP(...)` 或 `Agent` 上：能力在握手时声明，而连接可以早于任何 run 打开（`server.session()`，`plugins/mcp.py:661`），那时只有 server 配置在场。只放这一处。
- **没有人在场 = 不传。** 默认 `None`，不声明能力，服务器照旧得到 "Elicitation not supported"。守规矩的服务器先看能力再决定走不走备选路径。
- **返回值**：mapping 是 accept（URL 模式下 `{}` 表示用户同意打开）；`"decline"` 是明确拒绝；`"cancel"` 是没答。
- **handler 出错一律按 `cancel`**，并记一条 warning：抛了异常就带上异常；返回了别的东西就写明"返回一个 mapping、`'decline'` 或 `'cancel'`"。不为 `RunSuspended` 开例外（§4）。
- core 不校验 schema，也不校验回答：界面是 handler 的事，校验是服务器的事。
- `ctx` 是提问那次调用的 `RunContext`；`conn.call()` 在 run 之外调用时是 `None`。

**怎么把请求归到 run 上。** 2025 版的 `elicitation/create` 不说自己是哪次 `tools/call` 引起的，SDK 又在自己的接收循环里跑回调，调用方的 contextvar 传不过去（`_progress_slot` 那条路走不通）。连接自己记在跑的调用：

- `invoke` 把 `ctx` 传进 `_call` / `_invoke_once`（现在丢掉了，`plugins/mcp.py:544`）；`_invoke_once` 在 `call_tool` 前后登记、注销自己。
- 请求到来时：**没有调用在跑** → 回 `cancel`，不问人（web 保留 10 分钟的连接不能在空闲时弹表单）。**在跑的调用同属一个 run** → 用它的 `ctx` 调 handler。**分属不同的 run**（一条 `server.session()` 连接被并发的 run 共用）→ 回 `cancel` 并记 warning，文档写明：要 elicitation 就让每个 run 用自己的连接（默认就是）。
- **调用结束，名下的 handler 任务立刻取消**（`_invoke_once` 的 `finally`），回调对服务器回 `cancel`。停止、Send now、工具超时、run 取消都走这一条。这是 core 必须自己做的事：SDK 在接收循环里 `await` 回调（`mcp/shared/session.py:376`），一个没人答的表单会卡住整条连接。
- 不给 `Elicitation` 加 `tool` / `call_id`：并行调同一个服务器时说不准是谁问的，不承诺说不准的东西。

## 3. `lovia web`

**登记处** `web/elicitations.py`，`Elicitations`，约 70 行，不 import supervisor、waiting、questions：

```python
class Elicitations:
    # RouterDeps 接上；未接时 ask 直接回 cancel
    publish: Callable[[str, LegFrame], None] | None

    def __init__(self, *, timeout: float | None = None): ...
    # 交给 MCPServer(elicitation=) 的就是它
    async def ask(self, req, ctx) -> ElicitationAnswer: ...
    def pending(self, session_id) -> list[Any]: ...
    def resolve(self, session_id, id, answer) -> bool: ...
```

`ask` 就是全部流程：建一个 future，登记，`publish` 一个 `elicitation` 帧，`await`（带 `timeout`），在 `finally` 里注销并 `publish` 一个 `elicitation_resolved`。停止和超时不需要 supervisor 来通知它：调用被取消时 core 取消 handler 任务（§2），`finally` 自己收尾。一个对话可以同时有几个待答（同一轮里两个服务器都在问），所以按 id 存。

**两个入口：**

- `default_app()`：建 `Elicitations(timeout=600)`，`server_for(cfg)`（`web/mcp.py:180`）带上 `elicitation=desk.ask`。任务对话的连接不带（`is_task_run()`，`web/mcp.py:439` 已在用），服务器看到的就是"不支持"——和 `ask_human` 只给父对话同一个理由（`builder.py:644`）。
- `create_app(agent, elicitations=None)`：和 `question_channel` 同构（`app.py:408`）。

  ```python
  desk = Elicitations()
  agent = Agent(..., plugins=[MCP(MCPServerStdio(..., elicitation=desk.ask))])
  app = create_app(agent, elicitations=desk)
  ```

**传输：**

| | |
| --- | --- |
| SSE `elicitation` | `{id, server, message, schema, url, expires_at}`。经 `_publish_frame`（`supervisor.py:1256`）发出，进重放缓冲，刷新和第二个标签页照样看到卡片 |
| SSE `elicitation_resolved` | `{id, action, cause}`，`cause`：`user` / `timeout` / `cancel`。**不带内容**，填的值不进重放缓冲 |
| `POST /api/chat/elicit` | `{session_id, id, action: "accept" \| "decline", content?}` → `{ok}`。`GuardedRoute`。404 `elicitation_not_found` |
| `GET /api/runs` 的 `waits_on.kind` | 多一个值 `"elicitation"`（`id` 是 elicitation 的 id，`name` 是服务器名），侧栏"需要你"的点照旧亮 |

`content` 的形状由请求模型管（值只能是字符串、数字、布尔、字符串数组），此外服务端不对着 schema 再校验。

**界面**（按惯例，PR 2 先出草图，Neo 点头再写）。两种卡片同一个模块 `chat/elicitation-card.js`，命令式，不 import `chat.js`；"schema → 字段列表"是一个纯函数。

表单卡片：

- 画在光标处，和问题卡片同一族；出现时滚到可见。输入框空着且没在打字时，焦点落到第一个字段——不抢正在打的字。
- 标题就是"发给谁"：**«服务器名» 需要你填写**。下面是 `message`，纯文本，不走 markdown，链接不可点。
- 字段：`string` → 输入框（`format` 为 email / uri / date / date-time 用对应的输入类型）；`number` / `integer` → 数字框；`boolean` → 勾选；`enum` / `oneOf` → 单选；枚举数组 → 多选。`default` 预填，`title` / `description` 作标签和说明。
- 这是一个真的 `<form>`：必填、长度、范围都交给浏览器原生校验（`required`、`minlength`、`min`…，提交时 `reportValidity()`）；回车提交；Tab 顺序自然；Esc 不做事（不让人误拒）。服务器把检测到的版本放进 `default`，用户就是**一次回车**。
- `properties` 为空是纯确认：文字加两个按钮。认不出的 schema（嵌套、未知类型）不画半张表单：卡片写"这个表单显示不了"，只有"拒绝"，日志记原因。
- 按钮："拒绝"、"提交"。没有"取消"：`cancel` 留给停止和超时。
- 最后一分钟卡片上出现一行"1 分钟后失效"。
- 结束后收成一行：已提交（提交的那个标签页回显所填的值）/ 已拒绝 / **已失效：10 分钟内没有回答，让助手重试即可**。

URL 卡片：标题 **«服务器名» 需要你打开一个链接**，`message`，完整 URL 以等宽文本显示、主机名加重，含 `xn--` 时一行警告；按钮"拒绝"、"打开 «主机名»"。点了才 `window.open(url, '_blank', 'noopener,noreferrer')` 并回 accept；之后卡片写"已打开"，留一个"再次打开"，直到这次调用结束。不是 `http(s)` 的 URL：登记处直接回 `cancel`，不出卡片。

字符串全走 `t()`（en + zh），类名 `lv-elicit-*`。

## 4. 与 run 生命周期的关系

| 情况 | 行为 |
| --- | --- |
| 停止、Send now、调用超时、run 取消 | 调用任务被取消 → core 取消 handler → 服务器收到 `cancel`，卡片收到 `elicitation_resolved{cause: "cancel"}` |
| **没人答** | 10 分钟后回 `cancel`（`cause: "timeout"`）。服务器对这次调用给出它自己的结果，照常进 transcript，模型接着说；用户回来让它重试就是一张新表单 |
| 工具超时、重试 | `Tool.timeout` 包着整次调用，人想的时间也算；`retries` 重发就会再问。web 两样都没设（`server_for`）。库文档各一句话，不做"等人时停表" |
| 并行调用 | 同一服务器：人没答之前这条连接上的兄弟调用拿不到结果（SDK 的接收循环），这一轮本来也要等，写进文档。不同服务器：可能同时出两张卡片 |
| 审批、权限模式 | 审批在调用开始前，elicitation 在调用中途，不重叠。没有模式会自动填表，没有"始终允许" |
| 定时任务 | 顶层对话：卡片在那个对话里等 10 分钟，然后 run 带着"用户没答"继续到结束。占槽位最多 10 分钟，有上限 |
| 子任务 | 不声明能力（§3） |
| 关闭服务 | 连接关闭，待答的随调用一起取消。没有要保存的东西 |
| 刷新、第二个标签页 | 帧从缓冲重放；任何一处答了，别处都收到 `elicitation_resolved` |
| 暂停 / 续跑 / 检查点 / transcript / Session | **不碰。** 请求和回答都不是 transcript 条目，不进检查点；一个因为别的原因续跑的 run，重跑调用时服务器自然会再问 |

**为什么是 10 分钟，不用 `suspend_after` 的 60 秒。** `suspend_after` 之所以能短，是因为暂停不丢东西：卡片还在，答了就续。这里到点是作废，60 秒不够用户去查一个资源路径。所以它有自己的时限：`Elicitations(timeout=)`，`lovia web` 给 600 秒，`create_app` 默认 `None`（一直等，和它的 `suspend_after` 默认一致）。规则仍然只有一条，不看有没有标签页在场。

**为什么不暂停**（初稿是暂停）。2025 版的请求悬在一条活连接的一个活请求上，run 一暂停就留不住，只能"回 `cancel`、续跑时重跑调用、服务器再问、拿存好的回答顶上"。这带来两条说不圆的限制（重跑会重做服务器提问前做过的事；同一连接多个调用在跑时不知道该暂停谁）和四处耦合（`waiting.kind`、preanswer、续跑带批准、关服时暂停）。作废的代价只是多一轮对话。而 2026-07-28 版有 `requestState`：存下来、带着回答重发，不必重跑——真要"过后再答"，等那时做才是对的。

## 5. 耦合清单

目标：删掉 `web/elicitations.py`、`elicitation-card.js`、一条路由、两个帧、一个字段，功能就没了，别处不留痕迹。

| 模块 / 机制 | 关系 | 具体 |
| --- | --- | --- |
| `runtime/`、`runner.py`、`events.py`、`exceptions.py` | 不碰 | handler 拿到的 `RunContext` 是工具 `invoke` 本来就收到的 |
| 停止、Send now、工具超时 | 只读现有行为 | 依赖"调用任务被取消"这一个事实，`finally` 收尾 |
| `RunSuspended`、`web/waiting.py`、续跑 | 不碰 | 初稿有，已砍 |
| approvals、权限模式、grant | 不碰 | |
| 检查点、transcript、Session、compaction | 不碰 | |
| `plugins/mcp.py` | 新增接入点 + 两处小改 | 新：`elicitation` 字段、给 `ClientSession` 的回调、在跑调用的登记。改：`_call` / `_invoke_once` 多收一个 `ctx`（私有）；`-32042` 的错误信息和 `hint` |
| `web/mcp.py` | 新增接入点 | `server_for(cfg, elicitation=None)`；`SettingsMCP.setup` 按 `is_task_run()` 决定传不传。保留连接不受影响：handler 是同一个对象，归属靠 `ctx` |
| supervisor、重放缓冲 | 用现有接口 | `announce()` → `_publish_frame`（`supervisor.py:1256`–`1267`），只把参数类型从 `MCPUnavailable` 放宽。supervisor 不认识 elicitation |
| `web/sse.py` | 新增 | `LegFrame` 联合里加两个帧类型，`event_to_sse` 加两个分支 |
| `api/chat.py`、`schemas.py` | 新增 | 一条路由、一个请求模型 |
| `app.py`、`default.py`、`api/deps.py` | 接线 | 一个参数、一次构造、一行 `desk.publish = …` |
| `chat.js` | 新增接入点 | 一次 `init…()`，两个帧的分发 |
| `GET /api/runs` 的 `waits_on`（`api/sessions.py:403`） | **改现有行为（可砍）** | `kind` 枚举多一个值，`_live_waits_on` 多一个分支，状态变化时发一次 `run_status`。连带 `web/bridge.py` 要确认它跳过不认识的 `kind`（它的 `Ask.kind` 只有两种，`bridge.py:118`）。砍掉的代价：表单在别的对话里等着时，侧栏不亮点 |
| subagents | 只读 | `is_task_run()` |
| bridge | 不接 | bridge 对话里的表单只能到页面上答，没人答就 10 分钟作废；模型随后会在对话里说它缺什么 |
| 设置页、`config.json` | 不碰 | 没有开关 |
| `window.lovia`、`lovia.d.ts`、扩展 `ctx` | 不碰 | `.d.ts` 若列了帧名的联合，补两个名字 |

唯一"改了别人"的是 `waits_on` 那一行；我建议留，Neo 可以砍。

## 6. 三种人各自的体验

**填表的人**——已写进 §3：标题就是"发给谁"；默认值预填，确认类表单一次回车；原生校验和键盘；不抢焦点；最后一分钟有提示；失效后卡片上有一句怎么办；别的对话里等着时侧栏亮点。

**MCP 服务器作者：**

- `docs/{en,zh}/mcp.md` 新一节以一个完整的 FastMCP 例子开头（工具里 `ctx.elicit()` 确认版本和路径，十来行）——这就是最初那个问题的答案。
- 一张表说清 lovia 会回什么：提交 → `accept`；点拒绝 → `decline`；停止、10 分钟没答、显示不了的 schema → `cancel`；子任务里 → 能力不声明。作者据此写备选路径（没有能力就从工具参数里要）。
- 三条写法建议：先问后做；给 `default` 和 `title`；字段少。
- 调试：每次请求和回答各记一条 INFO 日志——服务器名、字段名、action、耗时，**不记值**。页面上卡片和工具卡片本来就看得到。不另做调试面板。

**库用户：**

- 最短路径是文档里的配方，不是新 API（lovia 没有任何内置的控制台交互，审批也没有）：

  ```python
  async def ask(req, ctx):
      if req.url:
          print(f"[{req.server}] {req.message}\n  {req.url}")
          return {} if input("Open it? [y/N] ") == "y" else "decline"
      fields = (req.schema or {}).get("properties", {})
      print(f"[{req.server}] {req.message}")
      return {k: input(f"  {s.get('title', k)}: ") for k, s in fields.items()}
  ```

- 错误都带得上 `hint` 或一句可操作的话：`-32042` 而没有 handler（§1）；`-32042` 且用户已打开链接（告诉模型办完再调）；handler 返回了错的东西（warning 里写明该返回什么）；共用连接上分不清 run（warning 里写明每个 run 用自己的连接）。

**嵌入方（`create_app`）：**

- 和 `question_channel` 一样两头各交一次；`desk.ask` 被调用而 `desk` 没交给 `create_app` 时，回 `cancel` 并记 warning："pass `elicitations=` to `create_app`"。
- 想自己画界面：两个帧加一个接口都在 `http-api.md` 里，不需要 lovia 的卡片。
- `Elicitations(timeout=None)` 一直等；多用户部署（每用户一个 `create_app`）各有各的登记处。

## 7. 安全

- **服务器身份**：卡片标题写服务器名，用的是用户在配置里起的名字，不是服务器自报的。
- **服务器写的文字**（`message`、`title`、`description`、选项）：纯文本，不解析 markdown，不出可点链接。
- **表单不收机密**：规范禁止服务器用表单要密码和密钥，客户端查不出来。能做的：永远不画密码框，始终有"拒绝"，标题写明发给谁。
- **内容不落盘、不进模型**：回答只经 `POST` 到登记处再到服务器；不进 transcript、检查点、重放缓冲、日志。`message` 也进不了模型的上下文，所以不是新的注入通道。
- **只在调用中回答**（§2）：空闲的保留连接弹不出表单；同一连接一次一个待答（SDK 的接收循环顺带限了流）。
- **URL**：完整显示、主机名加重、punycode 警告；只接受 `http(s)`；只在用户点击时由浏览器打开，`noopener,noreferrer`；服务端不预取；URL 不给模型（`-32042` 的错误信息里也不带）。
- 接口走 `GuardedRoute`。

## 8. 公开契约、测试

**契约**（全是新增）：

- `lovia.plugins.mcp`（`stability.md:23`）：`Elicitation`、`ElicitationHandler`；`MCPServer` / `MCPConnection` 的 `elicitation` 字段。
- `lovia.web`：`Elicitations`（承诺构造和 `ask`）；`create_app(elicitations=)`。
- HTTP：`POST /api/chat/elicit`、两个 SSE 帧、`waits_on.kind` 的新值、一个错误码。`stability.md:35` 已说加东西不算破坏；枚举多一个值在 `http-api.md` 里单提一句。
- 文档成对改：`docs/{en,zh}/mcp.md`、`web-settings.md` 的 MCP 节、`web-ui.md`、`http-api.md`、两份 README 的 MCP 那一行、cheatsheet 一对；设计稿进 `docs/design/mcp-elicitation.md`。

**测试：**

- core（`ScriptedProvider` + 进程内 FastMCP 服务器）：不传 handler 不声明能力；三种回答原样到服务器；`ctx` 是提问那个 run 的；handler 抛异常或返回错值 → `cancel`；调用被取消时 handler 被取消、连接还能接着用；没有调用在跑 → `cancel` 且 handler 没被调；两个 run 共用连接 → `cancel`；经 `call_mcp_tool` 的延迟工具同样成立；URL 请求带着 `url` 到 handler；`-32042` 有 / 无 handler、同意 / 拒绝四种情况的错误文字和 `hint`。
- web：登记处单测（超时、`publish` 未接、停止后不留待答）；接口测试（404、提交、拒绝、任一标签页答完广播）；任务对话的连接不带 handler；非 `http(s)` 的 URL 不出卡片；JS 单测测"schema → 字段"（`node --test`）；一个 Playwright 文件：填表回车提交、拒绝、刷新后卡片还在、URL 卡片点开。之后照例真浏览器验收加截图。

## 9. 不做

| 不做 | 为什么 |
| --- | --- |
| 没人答时暂停、过后续答 | §4：2025 版只能靠重跑调用来做，限制和耦合都不值；2026 版有 `requestState`，那时再做 |
| `elicitationId` 跟踪、完成通知、`-32042` 后自动重试 | §1：可选或将消失；模型重试就够 |
| web 服务端对着 schema 校验回答 | 表单已经约束了输入，服务器自己会校验 |
| core 里的 `ElicitationChannel`（仿 `HumanChannel`）、内置的控制台 handler | 一个可调用对象加一段配方就够 |
| 把 elicitation 并进 `ask_human` | 那边是一句话加几个选项，回答是字符串；这边是带类型的表单，回答是对象 |
| core 的新事件类型、异常字段 | 库用户有 handler 就够；帧是 web 的事 |
| `MCP(...)` 或 `Agent` 级的默认 handler；每服务器的开关 | 钩子只放一处；有 handler 就有能力 |
| 等人时暂停工具超时 | 一句文档 |
| 为精确归属把同一连接上的调用串行化 | web 搜索就是并行的 MCP 调用 |
| 绕开 SDK 让接收循环不被阻塞 | 要碰私有 API；影响只限提问的那条连接 |
| 单个枚举字段画成一排按钮（一点即答） | 多一种形态；单选加回车已经够快。草图阶段可以再看 |
| 子任务的表单送到父对话；bridge 转发 | 没人看着；表单在聊天软件里没有好的形态 |
| 把答过的表单留在历史里 | 得把用户填的值存下来，与"内容不落盘"相悖 |

## 已定（Neo，2026-12-18）

1. `waits_on.kind` 加 `"elicitation"`（侧栏亮点）：留。
2. 时限 10 分钟，写死在 `default.py`，不进设置页。

## 实施记录（PR 1，core）

与本稿不同的地方：

| 本稿 | 实际 | 为什么 |
| --- | --- | --- |
| 测试用进程内 FastMCP 服务器 | 用原有的 stdio 桩服务器（`tests/plugins/mcp_stub_server.py`，裸 JSON-RPC），给它加了提问、调用外提问、`-32042` 和回报能力声明 | CI 用 SDK 1.x 和 2.x 各跑一遍 `tests/plugins/test_mcp.py`，桩不依赖 SDK；FastMCP 在两个大版本里位置和接口不同。两个大版本都在本地跑过（1.27.1、2.3.0） |
| "调用结束，名下的 handler 任务立刻取消" | 一个问题可能属于几个同时在跑的调用（同一个 run 并行调同一个服务器）；**最后一个**结束时才取消 | 否则一个不相干的兄弟调用先结束，就会把别人的问题取消掉 |
| `__all__` 加 `Elicitation`、`ElicitationHandler` | 还有 `ElicitationAnswer` | handler 的返回类型，写类型标注的人用得到 |
| INFO 日志记"服务器名、字段名、action、耗时" | 记服务器名、模式（form / url）、action | 字段名和耗时没有人要用；值仍然不记 |
| 两份 README 各改一行、cheatsheet 一对 | 没改；改了 `api-reference.md` 一对里 `lovia.plugins.mcp` 那一行 | README 和 cheatsheet 只把 MCP 当作一个插件名提到，没有列它的选项，加一句进去不成话。指南在 `docs/{en,zh}/mcp.md` 的新一节 |
| `stability.md` | 没改 | 它说的是"这些模块 `__all__` 里的名字"，不逐个列 |

顺带确认的两件事：SDK 2.x 的 `ClientSession` 同样收 `elicitation_callback`；`-32042` 的 URL 不进错误文字，测试里有断言。

## 实施记录（PR 2，web）

界面先出了草图，Neo 点头后改了两句话：显示不了的表单写"它要填的内容这里显示不了，只能拒绝。"（不承诺助手会解释）；因停止而失效的卡片第二行写"运行已停止"。

与本稿不同的地方：

| 本稿 | 实际 | 为什么 |
| --- | --- | --- |
| `elicitation` 帧是 `{id, server, message, schema, url, expires_at}` | 多一个 `timeout`（秒） | 失效那句话里的"10 分钟"取自它，不写死在页面里：`create_app` 的时限由嵌入方定 |
| 停止时，卡片由 `elicitation_resolved{cause: "cancel"}` 关闭 | 按停止的那个页面自己关卡片：流结束而不是断线时，还开着的卡片一律按"运行已停止"收起（`closeElicitations`）。别的标签页仍然靠这一帧 | 用户点停止时页面先冻结并断开自己的流（#348），这一帧到不了它。审批卡片也是这样处理的 |
| "schema → 字段列表"是 `elicitation-card.js` 里的纯函数 | 单独一个文件 `chat/elicitation-fields.js`（不 import 任何东西），卡片 import 它 | `node --test` 要能直接 import；卡片模块会带进 DOM 和 API 客户端 |
| 链接卡片"打开之后留到这次调用结束" | 留到下一个 `tool_result` 或流结束 | 帧里没有调用 id（服务器的提问本来就不指名调用）；并行调用时可能早收起几秒，不值得为此加字段 |
| 多选的 `minItems` / `maxItems` 交给浏览器原生校验 | 页面自己数，用 `setCustomValidity` 报在第一个勾选框上 | 浏览器不校验一组 checkbox |
| 失效的一句话固定为"10 分钟内没有回答" | 时限是整分钟时写分钟数，否则写"没有及时回答" | 同第一行 |
| `GET /api/runs` 的 `waits_on` 带调用的 `name` / `arguments` | `kind: "elicitation"` 时 `id` 是请求的 id，`name` 是服务器名，`arguments` 为 `null` | 提问不指名调用；页面只用 `kind` 和 `id` |
| 两份 README、cheatsheet 各一行 | 没改 | 同 PR 1：README 的 web 一节只列五个特点，小功能进指南（`web-ui.md`、`web-settings.md`、`web-server.md`、`http-api.md` 各一对） |
| `lovia.d.ts` 加两个帧名 | 没改 | 它不列帧名 |

确认过的事：

- 桥（`web/bridge.py`）从 `approval_required` 帧和名为 `ask_human` 的 `tool_call` 帧里取要转发的问题，不读 `waits_on`，也不认识这两个新帧：它不转发 elicitation，无需改动。
- 任务对话不拿 handler（`SettingsMCP.setup` 里 `is_task_run()`）：服务器在握手时就看不到这项能力。
- 问题卡片和这张卡片共用外框的类名 `lv-question`；输入框"替开着的问题作答"的选择器排除了 `lv-elicit`。
- 填的值不在任何帧里（两个帧的测试里有断言），提交的标签页只在内存里留着回显。

## 修订记录（第 2 版，2026-12-18）

| 改了什么 | 为什么 |
| --- | --- |
| **版本**：两个 PR 共用一个版本，只在最后一个 PR 升到 1.1.0 | Neo：版本号不要太密。PR 1 不改版本，合并不触发发布 |
| **URL 模式改为做**，并入 PR 1（core）和 PR 2（卡片），原 PR 3 取消 | Neo：简单就顺手做。评估：卡片约 70 行；SDK 本来就强制声明 `url`，不做反而要撒谎。`-32042` 也接了最小的一种（约 20 行），因为它是 2025 版 OAuth 的主流写法，不接则 URL 到不了任何人眼前。`elicitationId`、完成通知、自动重试仍不接 |
| **没人答：暂停改为到点 `cancel`**；删掉 preanswer、`waiting.kind="elicitation"`、续跑带批准、关服时暂停，以及 core 里 `RunSuspended` 的透传 | 主会话的意见 (a)，我认为对：初稿那两条限制是真的，四处耦合也正是 Neo 第 3 点要砍的；丢的只是一轮对话。但 60 秒对"作废"太短，所以没有沿用 `suspend_after`，给了独立的 10 分钟时限（§4 说了理由） |
| **砍掉 web 服务端的 schema 校验** | 主会话的意见 (b)，同意：改用浏览器原生表单校验，零代码；值的形状由请求模型管 |
| 工具超时不停表：不变 | 主会话的意见 (c)，一致 |
| **新增 §5 耦合清单** | Neo 第 3 点。结论：core 只动一个文件；web 除 `waits_on` 一处外都是新增或接线。登记处改为靠注入的 `publish` 回调发帧，不 import supervisor；停止和超时靠 core 取消 handler 任务，supervisor 不需要通知登记处 |
| **新增 §6 三种人的体验**，并改了卡片：标题即"发给谁"（去掉底部那行灰字）、原生 `<form>` 和键盘、不抢焦点、最后一分钟提示、失效后的一句话、显示不了的 schema 有明确卡片 | Neo 第 4 点 |
| 给服务器作者：文档以 FastMCP 例子开头、一张"lovia 会回什么"的表、不记值的 INFO 日志 | Neo 第 4 点；例子也正好回答最初的问题 |
| 给库用户：控制台 handler 作为文档配方而不是 API；四处错误带 `hint` 或可操作的话 | Neo 第 4 点；lovia 没有任何内置控制台交互，不为这一个开先例 |
| "待 Neo 定"从三条变两条 | URL 和续跑带批准两条已有结论；bridge 一条随"不暂停"消解（表单到点作废，模型在对话里说明） |
