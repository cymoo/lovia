# HTTP API

内置聊天页面和 JSON + SSE API 相互独立。你可以关闭页面，只保留接口，再接入自己的前端。
服务启动后，访问 `/api/docs` 可查看交互式 API 文档。

| 集成方式 | 适合场景 |
| --- | --- |
| `create_app(agent, ui=False)` | 独立服务，只关闭内置页面 |
| `create_app(...)` | 需要完整 ASGI 应用，但由自己启动服务器 |
| `app.mount(prefix, create_app(...))` | 已有应用，需要把 lovia 挂在某个路径前缀下 |

## 只提供 API

关闭内置页面：

```python
from lovia.web import create_app

app = create_app(agent, ui=False)   # 没有 GET /，也没有 /static；只有 API
```

可以直接运行它，也可以挂载到自己的 FastAPI 应用中（见下文）。

### 挂载 `create_app()` 应用

`create_app()` 构建的应用（带页面或 `ui=False`）可以挂在你自己应用的某个路径前缀下。
Starlette 只运行外层应用的 lifespan，被挂载应用的 lifespan 永远不会启动，而且没有任何提示，
因此要在外层 lifespan 中进入它：

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI

lovia_app = create_app(agent, ui=False)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 自己的启动逻辑
    async with lovia_app.router.lifespan_context(lovia_app):
        yield
    # 自己的关闭逻辑

app = FastAPI(lifespan=lifespan)
app.mount("/lovia", lovia_app)            # API 位于 /lovia/api/...
```

这个 lifespan 负责 API 背后的后台机制：启动时把上个进程遗留的 `running` 运行记录标记为中断，
并启动定时任务轮询；关闭时让进行中的 Run 停在可恢复的 checkpoint，并关闭各对话的工作区及其
后台进程。它还会进入构建应用时传的 `lifespan=`，以及 `default_app()` 在 run 进行时保持机器
不休眠的那一层。不接入它，定时任务永远不会触发。

外层应用也要用到存储时（管理视图、搜索），自己创建并传进去：
`store = ChatStore.sqlite(path); create_app(agent, store=store)`，不要再从应用上把它取回来。

既没有 `token` 也没有 `auth` 的应用会被当作本机自用：对 `Host` 和 `Origin` 都是本机的请求，
它提供在文件管理器中显示、用编辑器打开这两个操作（`/api/info` 的 `desktop`），作用在服务器
自己的桌面上。登录由外层应用负责时，也要给被挂载的应用传 `auth=`（同一个依赖，或一个直接
返回的依赖），让它按有鉴权的应用提供服务。

## 认证

通过 `create_app(token=...)` 或 `create_app(auth=...)` 配置认证后，所有 API 路由都需要认证。
`serve(agent)` 绑定非回环地址且未指定认证方式时，会自动生成 token。

普通请求以及 `POST /api/chat/stream`、`POST /api/chat/reconnect` 应发送
`Authorization: Bearer <token>`。`GET /api/events` 使用 `EventSource`，无法自定义请求头，
内置 UI 因此通过 `lovia_token` cookie 认证。`GET /healthz` 由 `create_app` 在认证依赖之外提供，
无论使用 `token` 还是 `auth` 都保持开放。凭据缺失或错误时，
服务端返回 `401`，错误码为 `server_token`；模型 Provider 拒绝 API Key 则是另一回事，
会以运行错误 `provider_auth` 出现。

`lovia web` 或 `serve()` 在回环地址上运行、既没有 `token` 也没有 `auth` 的应用不要求凭据：脚本直接调用即可。
`Host` 不是本机的请求，以及别的网站或端口上的页面发来的请求（看 `Origin`），会得到 `403`
`local_origin_required`；见 [Web 安全](web-security.md#本机上的-lovia-web)。

`/api/docs` 和 `/api/openapi.json` 由 FastAPI 本身提供，不属于上述业务路由，默认保持
公开；其中只包含接口定义，不包含会话或工作区数据。如需限制访问，请在应用层另行处理。

## 错误

API 路由抛出的错误都使用同一种响应体：

```json
{"detail": {"code": "session_not_found", "message": "session not found", "hint": "..."}}
```

客户端应根据 `code` 判断错误类型，不要匹配 `message` 的文字；`hint` 出现时是建议的处理方式。
有两类例外沿用 FastAPI 自身的格式：请求校验失败（422，`detail` 是列表），以及自定义
`auth=` 依赖抛出的错误。[内置浏览器客户端](#内置浏览器客户端)的 `apiError(response)`
会把这三种格式统一处理。

| 错误码 | 状态码 | 含义 |
| --- | --- | --- |
| `invalid_request` | 400 / 422 | 输入格式错误或为空，被路由拒绝 |
| `server_token` | 401 | 缺少 server token，或 token 无效 |
| `local_origin_required` | 403 | 服务绑定回环地址且未配置认证时，来自非本机 `Host` 或别的 Origin 页面的请求 |
| `path_denied` | 403 | 工作区策略拒绝访问该路径 |
| `agent_not_found` | 404 | 没有以该名称提供服务的 Agent |
| `session_not_found` | 404 | 聊天不存在 |
| `schedule_not_found` | 404 | 定时任务不存在 |
| `model_not_found` | 404 | 模型配置不存在 |
| `mcp_server_not_found` | 404 | 设置里没有这个名字的 MCP 服务器 |
| `extension_not_found` | 404 | 没有装这个 id 的扩展 |
| `file_not_found` | 404 | 工作区文件或目录不存在 |
| `version_not_found` | 404 | 文件没有这个版本，或这个版本没有内容（`hint` 说明原因） |
| `turn_not_found` | 404 | rewind 或 fork 指定的用户 Turn 不存在 |
| `image_not_found` | 404 | 该 Tool 结果位置没有可提供的图片 |
| `ui_data_not_found` | 404 | 本聊天中没有该 ref 对应的组件数据 |
| `approval_not_found` | 404 | 没有匹配的待审批请求 |
| `question_not_found` | 404 | 没有匹配的待回答 `ask_human` 问题 |
| `elicitation_not_found` | 404 | 这个对话里没有这个 id 的 MCP 服务器请求在等（已回答、已超时，或运行已停止） |
| `process_not_found` | 404 | 后台进程不存在 |
| `run_not_found` | 404 | 没有可取消或可重连的 Run |
| `feature_unavailable` | 404 / 501 | 服务端或 Agent 不具备该功能（工作区、Memory、checkpointer、提问通道或 `rewind`） |
| `run_active` | 409 | 该聊天已有 Run 在执行 |
| `run_stopping` | 409 | 已停止的 Run 仍在收尾，请稍后重试 |
| `run_waiting` | 409 | 对话的 Run 因审批而暂停：回答审批卡片即可续跑，也可以停止它 |
| `run_interrupted` | 409 | 对话的 Run 因达到上限或出错而停下：向对话发一条消息即可接着运行（reconnect 和带 `busy="reject"` 的流式请求会被拒绝） |
| `run_unfinished` | 409 | 该聊天的上一个 Run 被中断且仍可恢复；复制整个聊天要等它结束 |
| `task_chat_read_only` | 409 | 这是子任务的对话，不接受人发来的消息、插话、附件和回退，定时任务也不能续它：指令请在派生它的对话里发。它的审批、提问、停止和重连与其他对话一样 |
| `nothing_to_fork` | 409 | fork 结果会是空的：该位置之前没有已完成的历史 |
| `run_cancelled` | 409 | 阻塞式 Turn 的 Run 被停止（取消、删除聊天或服务端关闭） |
| `agent_unregistered` | 409 | 中断的 Run 所属 Agent 已不再提供服务 |
| `schedule_not_fired` | 409 | 定时任务暂时无法触发 |
| `model_exists` | 409 | 该 id 的模型配置已存在 |
| `mcp_server_exists` | 409 | 同名的 MCP 服务器已存在 |
| `model_in_use` | 409 | 默认聊天模型不能删除 |
| `config_read_only` | 409 | `config.json` 不可写（比如只读挂载） |
| `workspace_locked` | 403 | 工作区设置由 `lovia web` 的启动方式固定，或 `--readonly` / `--no-workspace` 拒绝新命令（stdio MCP 服务器、扩展） |
| `workspace_not_allowed` | 409 | 服务端不允许对话在这个目录里工作（`hint` 写明是哪条约束）；只拒绝，不换目录 |
| `workspace_missing` | 409 | 对话的目录已不存在 |
| `workspace_unassociated` | 409 | 早于目录绑定的旧对话：先关联一个目录（`POST /api/sessions/associate`） |
| `workspace_fixed` | 409 | 对话已经绑定了目录，目录不能再改 |
| `workspace_not_found` | 404 | 工作区列表里没有这一项（固定的几项不能移除） |
| `workspace_unreachable` | 502 | 连不上远程位置所在的主机，无法确认目录或读写其中的文件（`hint` 里是它的报错） |
| `workspace_io_error` | 500 | 工作区所在的系统没能完成读写，比如磁盘已满；`message` 是系统的报错。操作系统权限不足则是 403 `path_denied` |
| `version_damaged` | 409 | 文件版本存下的内容与记录不符：磁盘上的副本被改过 |
| `file_moved` | 409 | 文件版本对应的路径现在指向了另一个文件（符号链接改了） |
| `file_changing` | 409 | 还原过程中文件又被保存，连续三次 |
| `extension_busy` | 409 | 有扩展正在安装或更新：等它结束，或取消它 |
| `extensions_from_source` | 403 | 服务正从源码运行一个扩展（`--dev-extension`），不管理任何扩展 |
| `attachment_io_error` | 500 | 上传的文件没能存进对话的附件目录，比如磁盘已满；`message` 是系统的报错 |
| `launch_failed` | 502 | 系统的文件管理器或编辑器启动工具（`open`、`xdg-open`）拒绝了请求；`message` 是它的报错 |
| `file_too_large` | 413 | 超过工作区读取或上传上限 |
| `unsupported_file_type` | 415 | 不支持内联预览，或扩展名不允许上传 |
| `too_many_runs` | 429 | 已达到并发 Run 上限 |
| `shutting_down` | 503 | 服务正在停止：不再启动或恢复 Run |
| `run_failed` | 500 | 阻塞式 Turn 的 Run 失败，`message` 为其错误 |
| `transcription_failed` | 502 | 语音转写服务拒绝了这段录音、超时或连不上；`message` 说明是哪一种，并带上它的状态码和报错。不会透传服务自己的状态码：它的 401 说的是它的密钥，不是调用方的 |

## 端点

| 方法与路径 | 用途 |
| --- | --- |
| `GET /healthz` | 存活检查，在 `token` 和 `auth` 下都保持开放 |
| `GET /api/info` | 标题、Agent 列表、默认 Agent、版本和[功能开关](#功能开关) `features`；对话可以选择权限模式时（`create_app(workspaces=)`）还有 `workspace_modes: {modes, default}`，否则为 `null`；服务能在自己的桌面上显示文件时还有 `desktop: {reveal, edit}`（`reveal` 取 `finder`、`explorer` 或 `folder`），否则为 `null`。`take_seconds` 是转写服务接受的最长语音输入秒数，服务端不知道时为 `null`。`update: {latest, command}` 是更新的 lovia 版本和升级它的命令，只在 `lovia web` 命令行启动的服务上有（否则为 `null`，已是最新或还没查到时也是） |
| `GET /api/agents` · `GET /api/agents/{name}` | 查看 Agent 的 instructions、工具和能力（`workspace`、`vision`：模型能否看图） |
| `POST /api/chat` | 执行一次**阻塞式** Turn → `{output, direct, session_id, usage}`：托管 Run，请求等待其结束（[详见](#阻塞式-turn)）；`direct` 与聊天流 `run_completed` 中的相同 |
| `POST /api/chat/stream` | **SSE**：启动 Run，或连接到 Session 中正在执行的 Run（新消息会作为追加指令注入）。对话的上一个 Run 被中断时（达到上限、出错或服务关闭），消息会让那个 Run 接着运行：在下一轮读到这条消息，各项上限从此处重新计算；`POST /api/chat` 也是如此 |
| `POST /api/chat/reconnect?session_id=` | **SSE**：重新连接，或从 Checkpoint 恢复中断的 Run |
| `POST /api/chat/approve` | 处理未决审批：`{session_id, call_id, decision, remember?, scopes?, reason?}` → `{ok, remembered, resumed}`。回答一个因这条请求而暂停的运行（`suspended`）时，会带着回答把它续跑起来，此时没有客户端连着（`resumed: true`）：用 `POST /api/chat/reconnect` 接上。`POST /api/chat/answer` 对暂停中的 `ask_human` 问题也是如此（返回 `{ok, resumed}`）。`remember`（仅允许时）同时为这条请求自己的每个 `scopes` 在本对话各记一条“总是允许”——传了 `scopes` 时只记其中列出的，只能缩小、不能扩大（列出请求没有的范围 → `400 invalid_request`，本次不做任何决定）；`reason`（仅拒绝时）会传给模型。授权先落库再唤醒运行，同范围的下一条调用不会在此期间再问；一个都没选、请求没有 scopes 或保存失败时 `remembered` 为 false（本次允许照常生效） |
| `POST /api/chat/elicit` | 回答 MCP 服务器在工具调用中途向对话用户提的问题（`elicitation` 帧）：`{session_id, id, action, content?}` → `{ok}`。`action` 是 `accept` 或 `decline`；`content` 是接受表单时按属性名给出的值（字符串、数字、布尔值、字符串列表），链接不带。服务端不按表单的 schema 校验，那是 MCP 服务器的事。请求已不在等时返回 `404 elicitation_not_found`；应用没有传 `elicitations=` 时返回 `404 feature_unavailable` |
| `POST /api/chat/cancel?session_id=` | 取消正在执行的 Run（保留已完成的 Turn） |
| `POST /api/chat/inject` / `uninject` | 为正在执行的 Run 排队或撤回[追加指令](cancellation.md#在运行中追加指令)。`inject` 返回 `{accepted, id}`；`accepted` 只表示已排队，之后 Run 的 `input_injected` 或 `input_rejected` 帧会带着这个 `id` 说明结果。想在收到回应之前就知道 `id`，可以自己传一个（唯一的字符串）。`uninject` 接收 `{session_id, id}`，是 **UI 内部接口**（不属于[稳定 API](stability.md)） |
| `POST /api/chat/send_now` | **UI 内部接口**（不属于[稳定 API](stability.md)）：让正在执行的 Run 马上读到等待中的插话，而不是等进行中的工具调用结束：`{session_id, run_id, id}`（`id` 是一条等待中插话的）→ `{accepted}`。进行中的调用会被中断，各自以一个说明"有新消息到达"的错误 `tool_call_completed` 结束；正在等批准卡片、或者发卡之前正在等 Agent 的 `approval_handler` [审核](web-ui.md#审批)的调用，会被拒绝。`run_id` 不是这个对话正在执行的 Run（或是子任务的）、或插话已被读到或撤回时，返回 `accepted: false` |
| `GET /api/sessions?q=&limit=&offset=&per_workspace=&archived=` | 列出或搜索对话（置顶优先，支持分页）。`per_workspace=N`（**UI 内部接口**，不属于[稳定 API](stability.md)）改为按目录分页：全部置顶对话，加上每个目录最近的 `N` 个，对话多的目录不会把别的目录挤出去（没有目录的对话全部返回）。默认不含已归档的对话；`archived=true` 改为只列已归档的，搜索（`q`）两者都包含，每行的 `archived` 标明是哪一种。搜索结果先列标题含 `q` 的对话，再列用户或助手说过它的对话，后者带 `snippet`，即所说内容的片段，以及说这句话的条目 `entry`：`{run, index}`，即所在运行的 id 和它在该运行条目中的位置，可直接交给 [`openChat(id, { entry })`](web-extensions.md#打开到某条消息)（标题命中时两者都为 `null`）；`limit` 和 `offset` 把两部分当作一个列表分页。`DELETE` 清空全部对话 |
| `GET /api/runs` | 正在运行的服务端托管任务，以及因审批而暂停的任务（`status: "waiting"`，不占运行槽位）。`run_id` 与该 Run 的生命周期事件和运行记录一致，自动续跑和恢复后都不变。`pending_approval` 是状态为 `blocked_on_approval` 或 `waiting` 的运行正在等待的请求，结构与它的 `approval_required` 帧相同（否则为 `null`）——页面可以在那个运行的对话之外提供审批，web UI 就这样在对话里显示子任务的审批；用该运行的 `session_id` 调 `POST /api/chat/approve` 回答。`waits_on`（`{kind, id, name, arguments}`，否则为 `null`）说明运行在等人做什么——`approval` 审批卡片、ask_human 的 `question`，或其他工具的等待（`call`）——以及对应的调用：它的 id、工具名和 JSON 参数文本（超过 4 KB 时为 `null`，和对话详情里的 `approvals` 一样）。`elicitation` 是 MCP 服务器自己在调用中途提的问题，不对应某个调用：`id` 是 `elicitation` 帧的 id，`name` 是服务器名，`arguments` 为 `null`。页面据此提醒用户，每个调用提醒一次，不必去读对话。`step`（`{name, args}`，两次调用之间为 `null`）是正在执行的工具调用，只带简短的标量参数，够显示一行 |
| `GET /api/sessions?parent={id}` | 对话的子任务。每行另有 `spawn_id`（它的 `spawn_subagent` 调用的 `tool_call_completed` 里的 `task`）、`last_run_status`，以及 `last_run_seconds` 和 `last_run_ended_at`（最近一次运行结束后的耗时和结束时间） |
| `GET /api/sessions?ids={id},{id},…` | 这些对话的行，按请求的顺序返回，形状与列表相同：子任务对话（带 `parent_id` 和它的 `last_run_*`）和已归档的对话也照样返回。没有对应对话的 id 不出现在结果里，即该对话已删除。最多 100 个 id；与 `q` 或 `parent` 同时给出时返回 400，分页参数和 `archived` 不起作用 |
| `GET /api/sessions/{id}/summary` | **UI 内部接口**（不属于[稳定 API](stability.md)）：对话的摘要，即不带 transcript 的子任务详情 → `{prompt, step, report, error}`：最初的任务说明、正在执行的工具调用、没有运行时的最后回答，以及最近一次运行失败的原因（一个[运行错误](#运行错误)，否则为 `null`）。404 `session_not_found` |
| `GET /api/runs/history?session_id=&source=&since=&run_id=&limit=&offset=` | 查询持久化的[运行记录](#运行记录)，按开始时间倒序；`since` 按结束时间过滤，`run_id` 查询单个 Run，`limit` 最大 500 |
| `GET /api/events` | **SSE**：订阅进程级生命周期事件（不重放历史事件） |
| `GET` / `PATCH` / `DELETE /api/sessions/{id}` | 查看 transcript；重命名、置顶、归档或切换 `workspace_mode`；删除（连同其后台任务和绑定它的定时任务；[用量会留下](#运行记录)）。`{"title": ""}` 清空标题，之后也不会再自动生成。`{"archived": true}` 把对话收起来而不删除任何内容（同时取消置顶）；置顶它，或用户再发一条消息，就会恢复。`{"background_cleared": [<标记>, …]}` 是网页界面的「清除已结束」（**UI 内部接口**，不属于[稳定 API](stability.md)）：后台任务页签要隐藏的、这个对话里已结束的子任务和命令的完整列表（`cmd:<进程 id>`，或 `task:<id>@<结束时间>`，这样子任务下一次结束时会重新显示），最多 1000 项，重复的会去掉；不删除任何东西，`[]` 恢复全部显示，对话详情里也带这个字段。每条用户消息带 `ref`（`"<run_id>:<n>"`，`run_id` 是它所在 Run 的那一[段](#运行记录)），刷新和回退后不变；其 Run 结束之前为 `null`。它还带消息级的 `origin`，即[谁产生的](cancellation.md#输入是谁产生的)（后台任务的报告是 `"subagent"`；有 origin 之前的记录为 `null`）。已结束 Run 的每条消息都带 `at`：`{run, first, last}`，即它由所在运行的哪些条目组成（一条回答包含它的推理、文字和工具调用）。这样一个 `entry` `{run, index}` 就能找到对应的消息：`run` 相同且 `first ≤ index ≤ last` 的那条；找不到说明该条目已不存在（被回退截掉了）。Run 结束之前以及上下文压缩卡片上，`at` 为 `null`。每次 Run 的最后一条回答带 `duration`（秒）；记录了用时的 Run，其消息时间戳为真实时间。带 `direct: true` 的 `tool` 消息就是其 Run 的回答：[`return_direct`](tools.md#结果直接作为回答return_direct) 工具的结果（此时 `duration` 在发起调用的那条助手消息上）。`cut: true`（1.5.2 起）表示 Run 的回答在输出 token 上限处被截断：它标在该 Run 最后一条不是工具结果的消息上，即那条不完整或为空的回答；回答什么都没留下时，则是它前面的那条消息。来自另一个对话的聊天带 `origin`：`kind` 为 `"fork"`（分支）或 `"spawn"`（由那个对话的 agent 用 `start_session` 启动）；定时任务触发时新建的对话为 `"schedule"`（带 `schedule_id` 而不是 `session_id`，`title` 是任务名称）；列表中的 `origin_kind` 与之一致。存储里没有的 id（来自另一个数据库，或已删除）也返回一份空占位，带 `exists: false`；用它发第一条消息就是新开一个对话。`last_error`（一个[运行错误](#运行错误)，否则为 `null`）是对话最后一次 Run 的错误：它彻底失败且之后没有再运行过时才有，内容就是当时 `run_failed` 事件所说的，供之后打开的页面显示。`approvals` 按调用 id 给出每个请求过审批的调用的结论：`{name, arguments, outcome, cause, reason, scopes, decided_at}`——`arguments` 是调用的 JSON 参数文本（超过 4 KB 时为 `null`），用来区分复用同一 id 的调用；`outcome` 为 `"approve"`、`"deny"`、`"cancel"`（运行被停止）、`"superseded"`（立即发送：新消息先到，`cause` 为 `"cancel"`）或 `"auto"`（由记住的授权放行，此时 `cause` 为 `null`），`cause` 与 `approval_resolved` 的相同（`"reviewer"` 搭配 `"approve"`：由 Agent 的审查器批准，没有出卡片），`reason` 是用户拒绝时给的原因。同一 id 只保留最后一次结论；模型看不到这些 |
| `GET /api/sessions/{id}/todos` | 当前 [Todo 列表](todo.md)，从 Transcript 重建 |
| `POST /api/transcribe` | 请求体直接是一个音频文件，返回 `{text}`：把一段录音转成文字，供语音输入使用（实验性，见[稳定性](stability.md#不作承诺)）。页面发 `Content-Type: audio/wav`；`audio/ogg`、`audio/mpeg`、`audio/mp4`、`audio/webm`、`audio/flac`（以及 `audio/x-wav`、`audio/x-m4a`、`audio/opus` 等常见别名）原样转给转写服务。上限 10 MiB，边接收边检查；服务端不保存录音。服务端没有配置转写时为 404 `feature_unavailable`（`/api/info` 的 `features.transcription`），其他媒体类型为 415，超过上限为 413，空请求体为 422，转写服务出错为 502 `transcription_failed` |
| `POST /api/sessions/{id}/rewind` | 从某条用户消息起删除后续内容；用它的 `ref` 指定，或用 `user_turn`（它在用户消息中的索引，从 0 开始）；被删掉的工具调用启动的子任务和后台进程会一并停止（任务不送回报告，任务对话保留）；`ref` 已不在聊天中时返回 404，运行中返回 409，不支持 `rewind` 时返回 501。回退成功后发出 `session_rewound` |
| `POST /api/sessions/{id}/fork` | `{ref?}` → `{session_id}`：把聊天已完成的历史复制成一个新的独立聊天；给 `ref` 时只复制到该用户消息之前，不给则复制整个聊天。新聊天的详情带 `origin: {kind: "fork", session_id, ref, title, exists}`；删除任一聊天都不影响另一个。fork 复制的是对话，不是工作区：文件保持当前状态。有 Run 正在运行、正在收尾或可恢复时，复制整个聊天返回 409 |
| `GET /api/sessions/{id}/grants` | **UI 内部接口**（不属于[稳定 API](stability.md)）：这个对话记住的授权：`[{scope, context, created_at, active}]`——在另一个 agent 或工作区根目录下给出的授权 `active` 为 false（列出但不生效）。后台子任务与它所在任务树最上层的对话共用授权：在任一处点的“总是允许”都记在那个对话上，子任务列出（和撤销）的也是那个对话的 |
| `DELETE /api/sessions/{id}/grants?scope=&context=` | **UI 内部接口**：撤销一条授权 → `{removed}`；之后同范围的调用会再问，已经批准的调用不受影响 |
| `GET /api/sessions/{id}/export?format=md\|json\|txt` | 导出聊天。JSON 中的 `tool` 消息与对话详情一样带 `direct`；Markdown 和纯文本把这样的结果作为助手的回答 |
| `GET /api/sessions/{id}/ui-data/{ref}` | UI 组件的完整 props，由本聊天运行中的 `put_ui_data` 保存（[详情](web-extensions.md#大块数据)） |
| `GET` / `POST /api/schedules`, `GET` / `PATCH` / `DELETE /api/schedules/{id}`, `POST .../run` | [定时运行](web-server.md#定时任务)：列出、创建、改时间/暂停、删除、立即触发。定时任务用 `last_status`（`"ok"`、`"error"`，还没有一次触发结束时为 `null`）和 `last_error`（一个[运行错误](#运行错误)，没有错误时为 `null`）报告最近一次触发的结果 |
| `GET /api/schedules/{id}/runs` | 按时间倒序列出定时任务的[运行记录](#运行记录)；因上一次运行仍在进行而跳过的触发，`status` 为 `"skipped"`。删除定时任务时，只删掉没有启动 Run 的触发记录；它启动过的 Run 仍留在各自对话的历史里 |
| `POST /api/schedules/preview` | **UI 内部接口**（不属于[稳定 API](stability.md)）：`{trigger_kind, trigger_expr}` → `{next_fires, utc_offset}`：假如现在保存，接下来三次的触发时间，以及服务器的 UTC 偏移（秒）；触发器无效时返回 422 |
| `GET /api/workspace` · `/files` · `/file` · `/raw` | **UI 内部接口**（不属于[稳定 API](stability.md)），下面的 `/api/workspace/*` 路由也都是：读取 Agent [工作区](workspace.md)中的文件；带 `?session_id=` 时读该对话的目录，带 `?root=` 时读还没发送的草稿的目录（按新对话的规则校验） |
| `GET /api/workspace/paths` | **UI 内部接口**：目录下的所有文件 → `{paths, truncated}`：相对根目录、已排序，就是输入框 `@` 菜单的列表。经文件面板的只读视图调用 Agent 自己的 `list_files('.', pattern='**/*')`——在 Git 工作区里遵守忽略规则，不含点开头的文件、`denied_paths` 屏蔽的文件和目录；远程对话在远端主机上执行。上限 20000 条（目录也计入），被截掉时 `truncated` 为真。`?hidden=1` 额外列出目录树里能看到的点开头文件（从不含 `.git`；被忽略和被屏蔽的文件仍不列出），供“文件”标签页的转到文件使用。`?session_id=` / `?root=` 同文件面板 |
| `POST /api/workspace/changes` | **UI 内部接口**：`{paths}`（最多 500 个，按对话里工具调用的写法）→ `{git, head, truncated, uncounted, files: [{path, is_dir, touched, status, old_path, added, removed, size, mtime, base}]}`：仍然存在的路径按修改时间倒序（`touched: true`）；目录在 git 仓库里时，后面是 `git status` 在该目录下看到的其余未提交改动，最多 200 项（`truncated` 表示还有更多）。`status` 取 `modified`、`added`、`untracked`、`deleted`、`renamed` 或 `null`；`added` / `removed` 是相对 `base` 的行数：`version`（带 `?session_id=`、服务器保留旧版本时，对话的文件相对本对话第一次改它之前存下的版本，删掉的文件也列出）或 `head`（相对 `HEAD`；`head: true` 表示仓库已有提交）。按版本计数时一次列表最多读几 MB，`uncounted` 表示有的行没有计数。`?session_id=` / `?root=` 同文件面板 |
| `POST /api/workspace/reveal` · `/edit` | **UI 内部接口**：`{path}`（`.` 表示根目录）→ 204：在本机文件管理器中选中该项（Finder、资源管理器；Linux 上打开所在文件夹），或用编辑器打开文件——该类型的关联应用是已知编辑器时用它，否则用纯文本编辑器，所以文件绝不会被执行（仅 macOS 和 Windows）。只在没有鉴权的服务上提供（`/api/info` 的 `desktop`，否则为 `null`，也没有这两个路由），且请求的 `Host` 和 `Origin` 必须是本机；读取规则同文件面板，远程工作区返回 404 `feature_unavailable`。`?session_id=` / `?root=` 同文件面板 |
| `GET /api/workspace/diff?path=&old=` | **UI 内部接口**：`{path, diff, binary, truncated}`：该文件相对 `HEAD` 的 unified diff（`old` 是重命名前的路径，这样移动按一次改名比较），按工作区的 shell 输出上限截断。不在 git 仓库里或仓库还没有提交时返回 404 `feature_unavailable` |
| `GET /api/originals?session_id=` · `GET /api/originals/content?session_id=&key=&version=&download=` · `GET /api/originals/diff?session_id=&key=&version=&end=` · `POST /api/originals/counts` · `POST /api/originals/restore` | **UI 内部接口**（不属于[稳定 API](stability.md)）：对话里 `write_file` / `edit_file` 改过的文件之前的版本，由 CLI 的服务保存（`default_app`，`/api/info` 的 `features.originals`；否则没有这几个路由）。列表返回 `{entries: [{key, workspace, path, versions: [{id, turn, at, label, task, source, kind, existed, kept, reason, sha, size}]}]}`，含对话自己和它的子任务的（用子任务的 id 列出的是顶层对话的）。`content` 是某个版本的内容，响应方式同 `/raw`。`diff` 返回 `{path, diff, binary, truncated}`：该版本与文件当前内容的对比，带 `end` 时是到版本 `end` 为止（一条消息自己的改动）；任一侧不是 UTF-8 时 `binary`，任一侧超过 1 MB 或 2 万行时 `truncated` 且没有 diff；内容完全相同时是空 diff，两个标记都不设。`counts` 接收 `{session_id, spans: [{key, start, end}]}`（最多 500 个），返回 `{counts: [{added, removed} | null], uncounted}`：每一段从版本 `start` 到版本 `end`（`null` 表示到文件当前内容）增删了多少行，即"已编辑文件"卡片上的数字；某一侧没有可数的文本（没保留、二进制、太大、id 不存在）时为 `null`，这次请求的读取预算用完时 `uncounted`。`restore` 接收 `{session_id, key, version, spare?}`，返回 `{path, undo}`：把文件写回这个版本，写之前先把当前内容存成一个版本，`undo` 是它的 id（还原到它就是撤销；文件原本不在、被重新建出时为 `null`）。`spare` 是一组版本 id（一批还原里前面几次的 `undo`），保存这次的内容时不会为腾空间清掉它们，超出配额也一样。对话或它的子任务有 run 在跑或正在停止、部署不允许写（`--readonly`）、路径现在指向别处时拒绝；版本的下载仍然可用 |
| `POST /api/sessions/{id}/attachments` | multipart 的 `file` → `{name, mime, kind, size}`：把一个附件存进对话的附件目录（和聊天记录放在一起，不在工作区里）；受扩展名白名单和大小上限约束，重名时换一个 `name`，消息再以 `attachments: [{name, mime, kind}]` 引用它。`{id}` 可以是还不存在的对话——草稿的 id，第一次发送时用它新建对话——必须是 32 位小写十六进制（否则 422）。对话的 Agent（草稿用 `?agent=` 指明）没有工作区时只接受图片（PNG、JPEG、GIF、WebP，否则 415 `unsupported_file_type`），因为没有文件工具，图片直接发给模型；工作区绑定的是调用方自己打开的 session 时，返回 404 `feature_unavailable`：那个 session 由所有对话共用，没法只让某一个对话的附件保持只读 |
| `GET /api/sessions/{id}/attachments/{name}?download=` | 按 `name` 取一个附件：图片和 PDF 内联显示，`download=1` 时任何文件都作为下载（同 `/api/workspace/raw`）。fork 和子任务读的是源对话的（共用同一个目录）；对话删除后返回 404 |
| `GET /api/sessions/{id}/processes` | **UI 内部接口**（不属于[稳定 API](stability.md)），下面三个进程路由也是：对话的[后台进程](workspace.md#后台进程) ，最早的在前 → `[{process_id, command, title, status, exit_code, cwd, started_at, ended_at, ended_by, output_chars, last_line}]`，`title` 是模型给这次 shell 调用写的 `description`（没写时为 `""`），`status` 为 `running` / `exited` / `killed`；`ended_by` 为 `exit`、`user`（下面的 kill 接口）、`model`、`task_end`（启动它的子任务结束了）、`rewind`（回退删掉了启动它的工具调用）、`shutdown`（服务停止）、`closed`（工作区会话关闭，比如对话换了目录）或 `lost`（到主机的连接断开）。已结束的进程留有记录，服务重启后仍会列出（每个对话保留最新 30 条；客户端自定的 id 不是 32 位十六进制时不留记录）。列出时不读取输出，不影响模型自己的读取 |
| `GET /api/sessions/{id}/processes/{process_id}/output?after=&limit=` | **UI 内部接口**：进程输出的一页 → `{text, base, next, eof}`。偏移量按字符计，从进程启动算起；`base` 是还保留的最早的偏移量，大于 `after` 时 `text` 从 `base` 开始。跟随运行中的进程：从 `next` 继续请求，直到 `eof`。`limit` 最大 262144（默认值）。404 `process_not_found` |
| `GET /api/sessions/{id}/processes/{process_id}/log` | **UI 内部接口**：保留的全部输出，以文本文件下载。404 `process_not_found` |
| `POST /api/sessions/{id}/processes/{process_id}/kill` | **UI 内部接口**：结束一个后台进程 → 刷新后的列表。没读过的输出和退出状态留给模型：下一次的状态提醒会告诉它进程已被结束。进程不存在或没有活动会话时返回 404 `process_not_found` |
| `GET /api/workspaces` | **UI 内部接口**（不属于[稳定 API](stability.md)），下面的 `/api/workspaces` 路由也都是。启用 `create_app(workspaces=)` 时：新对话可选的目录，`{workspaces: [{id, root, name, kind, last_used_at}], default, can_add, roots}`。`kind` 为 `"default"`（Agent 自己的目录，新标签页从这里开始）、`"general"`（通用工作区）或 `"added"`；前两种没有 `id`，始终在列表里。`can_add` 表示能否添加其他目录；只允许部分目录时，`roots` 列出允许的目录树 |
| `POST /api/workspaces` · `DELETE /api/workspaces/{id}` | **UI 内部接口**：`{path}` → 该项：添加一个存在且允许的目录（解析符号链接）· 从列表移除一项（文件和对话都保留；之后在那里新建对话会重新加入列表） |
| `PATCH /api/workspaces` | **UI 内部接口**：`{root, name}` → 该项：给列表里的目录起一个显示名（不动目录本身；`""` 恢复目录自己的名字）。通用目录的名字由页面决定，不能改 |
| `GET /api/workspaces/dirs?path=` | **UI 内部接口**：输入目录时的补全：按输入的写法返回子目录路径（保留 `~`），只限可添加的范围。带上 `&host=`（远程位置键的前半段，如 `ssh://box`）时列出的是那台主机上的目录；主机不在允许范围内或连不上时返回空列表 |
| `POST /api/sessions/associate` | **UI 内部接口**（不属于[稳定 API](stability.md)）：`{session_ids, root}` → `{associated, root}`：把还没有目录的旧对话（`workspace_root: null`）关联到一个目录，关联后不能再改；单个对话也可以用 `PATCH /api/sessions/{id}` 的 `workspace_root`。对话里正有运行在另一个目录进行（比如定时任务在 Agent 自己的目录里跑）时，返回 `run_active`，等它结束后再关联 |
| `GET /api/skills?agent=` | **UI 内部接口**（不属于[稳定 API](stability.md)）：一次 run 能看到的技能 → `[{name, description}]`，顺序同提示词索引：先按 run 的方式构造 agent（包括[工作区切换](web-ui.md#工作区)的项目钩子），再取每个 `Skills` 插件的 catalog，过滤和同名优先级照常生效。已有对话用 `?session_id=`，即将在某目录打开的草稿用 `?root=` |
| `GET` / `PUT` / `DELETE /api/memory?agent=&layer=&session_id=&root=` | **UI 内部接口**（不属于[稳定 API](stability.md)）：读取 / 替换 / 清空 [Memory Notes](memory.md#记忆如何写入) → `{content, used, budget, layer, scope_key}`。`layer` 取 `user`（默认：Agent 记住的关于用户的内容）或 `project`：`session_id` 指定的对话所在的项目（用的是该对话的 Agent 的记忆，与 `agent` 无关），或即将在 `root` 打开的草稿的项目（按新对话的规则校验），都不带则是 Agent 自己目录的项目；`scope_key` 是这个项目的键（`user` 层为 `null`）。`PUT` 接收 `{content}`，返回实际存下的内容。`DELETE` 彻底忘掉一个项目——它的 Notes 和对话归档，不可恢复——并返回清空后的 Notes；只能用于 `layer=project`（否则 400 `invalid_request`）。Agent 没有记忆、或它的记忆不按项目划分却请求 `layer=project` 时返回 404 `feature_unavailable`；对话不属于任何项目时返回 400 `invalid_request`；对话不存在时返回 404 `session_not_found` |
| `GET /api/config` · `POST /api/config/models` · `PUT`/`DELETE /api/config/models/{id}` · `PUT /api/config/roles` · `PUT /api/config/search` · `PUT`/`GET /api/config/skills` · `PUT /api/config/assistant` · `PUT /api/config/voice` · `POST /api/config/test` · `POST /api/config/mcp` · `PUT`/`DELETE /api/config/mcp/{name}` · `PUT /api/config/mcp/{name}/enabled` · `GET /api/config/mcp/{name}/secrets` · `GET`/`PUT /api/config/project/mcp` · `POST /api/config/mcp/test` | **UI 内部接口**，服务于 CLI 内置的设置界面，不属于[稳定 API](stability.md)：CLI 的[模型配置](web-settings.md#模型配置与切换)、[Skill 目录](web-settings.md#skills)、[MCP 服务器](web-settings.md#mcp-服务器)与[助手的设置](web-settings.md#助手)。`GET /api/config` 以及 `models`、`roles`、`test` 这几条路由在 `/api/info` 报告 `features.chat_model` 时存在，其余的仅当它报告 `features.settings` 时存在。密钥只写不读（`null` 保留、`""` 清除；读取返回 `{set, hint}`）；MCP 的 `env` 和 `headers` 值读取时打码，原样发回的打码值保留已存的值；`…/secrets` 返回单个服务器未打码的值（设置里的“显示密钥”），需本机访问或带令牌。写入会整体校验、持久化并热切换所服务的 Agent。`GET /api/config/skills` 返回逐目录的发现报告 |
| `GET`/`POST /api/extensions` · `POST /api/extensions/resolve` · `POST /api/extensions/{id}/update` · `POST /api/extensions/cancel?job=` · `POST /api/extensions/{id}/enable`、`/disable`、`/restore` · `DELETE /api/extensions/{id}` · `POST /api/extensions/restart` | **UI 内部接口**（不属于[稳定 API](stability.md)）：设置 → [扩展](web-settings.md#扩展)——列表（`{boot, job, extensions}`：服务进程自己的标识；正在进行或上一个结束的安装 / 更新，`{id, action, target, state, code, message}` 或 `null`；以及 `[{id, version, source, status, enabled, restart, error, from_source}]`，`status` 为 `running` / `error` / `pending` / `disabled` / `removed`）、安装器实际收到的来源、安装和更新（都答 `202` 和这个 job，在后台继续）、取消它、启用或停用、卸载或撤销卸载、重启。仅在未带 `--no-extensions` 启动的 `lovia web` 上存在，或[自己的应用](web-writing-extensions.md#在自己的应用里)挂上了它们时（`features.extensions`；那里没有 `restart`，见 `features.restart`）；一次只安装或更新一个（`409 extension_busy`）；所有改动都在下次启动时生效。用 [`--dev-extension`](web-writing-extensions.md#从源码运行) 启动时，列表只有那个项目的一行（`from_source: true`，`source` 是它的目录），所有改动都答 `403 extensions_from_source`。`restart` 答 `202`，随后服务像 Ctrl+C 那样收尾，再用自己的命令行重新启动（正在安装时答 `409 extension_busy`） |

`POST /api/chat` 和 `/api/chat/stream` 的请求体为 `{message, session_id?, agent?, attachments?, context?}`，
`POST /api/schedules` 同样接受 `context`。`context` 是一个不超过 64 KB 的 JSON 对象，即
`create_app(run_deps=...)` 以 `trigger.client_context` 收到的客户端上下文（见[运行依赖](web-server.md#运行依赖)）。
加入一个进行中运行的消息不会改变那次运行的上下文。

服务端启用了 `create_app(workspaces=)` 时（`features.workspace_switch`），新对话的请求可以带
`workspace_root`——它的目录，绝对路径（`~` 会展开），按服务端的 `roots` 校验（不带则用 Agent 自己的目录）——
以及 `workspace_mode`（`"readonly"`、`"coding"` 或 `"trusted"`，须在 `/api/info` 的
`workspace_modes.modes` 之中）。目录在对话的整个生命周期内不变，每次运行前都会重新校验：服务端不再允许的目录
会被拒绝（409 `workspace_not_allowed`），不会被换掉。已有对话也保持自己的模式，
用 `PATCH /api/sessions/{id}` 修改，立即生效：进行中的运行和对话的子任务也随之切换。会话里还返回 `workspace_root`（`null` 表示对话早于目录绑定）。会话里返回的是保存的 `workspace_mode`，
以及每次切换都会加 1 的 `workspace_mode_rev`：同一对话的模式有多份报告时（列表、详情、`PATCH` 的响应、事件），
无论到达顺序如何，版本号更大的那份更新。服务端已不提供的模式，按它下方最宽的可用模式运行。

在模型由设置页配置的服务端上（`features.chat_model`），对话的请求可以带 `model`——某个已配置模型档案的 `id`，
或 `null` 表示默认模型——这次运行就用它。新对话会把它作为自己的模型；已有对话只有这条消息的运行用它（不带时用对话自己的）。
`PATCH /api/sessions/{id}` 修改对话自己的模型，从对话的下次运行起生效（`null` 表示重新跟随默认）。未知的 id 会被拒绝
（400 `invalid_request`）。会话里返回 `model`，跟随默认时为 `null`；保存的 id 对应的档案已被删除时，按默认模型运行。

`/api/chat/stream` 还接受 `busy`，决定对话已有 Run 在执行时如何处理这条消息：`"inject"`（默认）
把它作为追加指令注入该 Run；`"reject"` 改为返回 409 `run_active`，绝不注入——用于必须单独
启动一次 Run 的消息，例如排队到本轮结束后再发送的 follow-up。请求到达时对话已经忙碌，会在执行
任何逻辑、写入任何数据之前拒绝；期间另有 Run 启动时同样拒绝，既不注入，也不启动新 Run。

### 功能开关

`/api/info` 的 `features` 说明这个服务端具备哪些能力。每个键都是布尔值，且总是存在：

| 键 | 为 true 的条件 |
| --- | --- |
| `checkpointing` | 存储带 checkpointer：被中断的 Run 留有 checkpoint，可以恢复。不带时，被停止切断的 Run（在模型回复或 Tool 中途）不会在对话里留下任何内容 |
| `titles` | 新对话会自动生成标题 |
| `transcription` | `POST /api/transcribe` 配置了转写服务；在 CLI 的服务端上，设置里可以在运行期间开关 |
| `workspace` | 至少有一个 Agent 带工作区：`/api/workspace/*` 有文件可读 |
| `memory` | 至少有一个 Agent 带 Memory 插件：`/api/memory` 有 Notes 可读 |
| `rewind` | Session 存储支持截掉对话的尾部：`POST /api/sessions/{id}/rewind` 可用（否则 501） |
| `settings` | lovia 助手的设置在页面里配置：存在它的 `/api/config/*` 路由（仅 `default_app()` 和 `lovia web`） |
| `chat_model` | 模型在设置页里配置，对话可以从中自选：存在模型的 `/api/config` 路由，聊天请求和 `PATCH /api/sessions/{id}` 可以带 `model`（`default_app()`，以及 `create_app(settings_dir=)`） |
| `workspace_switch` | 对话可以选目录和权限模式（`create_app(workspaces=)`）：`/api/workspaces`，以及聊天请求里的 `workspace_root` / `workspace_mode` |
| `originals` | 存在 `/api/originals` 路由：对话改过的文件之前的版本 |
| `extensions` | 能从页面管理扩展：存在 `/api/extensions` 路由 |
| `restart` | 服务能自己重新启动：存在 `POST /api/extensions/restart`（仅 `lovia web`） |

定时任务（`/api/schedules`）和生命周期事件（`/api/events`）每个服务端都有，没有对应的开关。

### 生命周期事件

`GET /api/events` 使用 GET + `EventSource`，推送以下事件：

| 生命周期事件 | 数据 |
| --- | --- |
| `run_started` | `{session_id, run_id, agent, source}` |
| `run_finished` | `{session_id, run_id, status, error, source}`：`error` 是一个[运行错误](#运行错误)，Run 正常完成或暂停等待时为 `null`。事件发出时，该 Run 的[运行记录](#运行记录)已经写入 |
| `run_status` | `{session_id, run_id, status}`：运行开始（`blocked_on_approval`）或结束（`running`）等待审批，或者开始、结束等待 `ask_human` 的问题或 MCP 服务器的提问（此时 `status` 仍是 `running`）；请求本身和 `waits_on` 见 `GET /api/runs` |
| `session_created` | `{session_id, agent, title, workspace_root?}`——agent 把对话开在另一个目录时（`start_session(workspace=)`）带 `workspace_root`，这个目录可能还不在文件夹列表里 |
| `session_retitled` | `{session_id, title}`：标题被清空后 `title` 为 `null` |
| `session_updated` | `{session_id, pinned, archived}`：对话被置顶、取消置顶、归档或取消归档 |
| `session_deleted` | `{session_ids, all}`：对话被删除：一个对话连同它的后台任务（`session_ids`），或全部对话（`all: true`，`session_ids` 为空） |
| `session_appended` | `{session_id}`：没有 run 时向对话追加了内容（停止后暂存的子任务报告）；重新拉取该会话即可 |
| `session_rewound` | `{session_id}`：对话被回退了（`POST /api/sessions/{id}/rewind`），尾部的消息被截掉；重新拉取该会话即可 |
| `session_workspace_changed` | `{session_id, workspace_mode, workspace_mode_rev, workspace_root}` |
| `processes_changed` | `{session_id, running}` — 对话有后台进程启动或结束，重新获取进程列表 |
| `config_changed` | `{configured, model, profile_id, name}`：重新拉取 `/api/config` 即可同步 |

事件流不重放历史；客户端每次连接或重连时，
应先通过 `/api/sessions` 和 `/api/runs` 获取一次当前状态，再处理后续事件。订阅者处理过慢时，
服务端会关闭连接，客户端仍按上述流程恢复。如需补查断线期间已经结束的 Run，可调用
`/api/runs/history` 并传入 `since`。

### 运行记录

`/api/runs/history` 和 `/api/schedules/{id}/runs` 返回运行记录：每个 Run 一条，从第一段到结束，
恢复后仍是同一条。

| 字段 | |
| --- | --- |
| `run_id` | 该 Run 的流和生命周期事件里的 id，即它第一段的 id |
| `session_id` | Run 所在的对话；定时任务的触发没有启动 Run 时为 `null`，对话已删除的 Run 也为 `null` |
| `agent`、`source` | 运行它的 agent，以及由什么启动：`"user"` 或 `"schedule:<id>"` |
| `status` | `running`、`waiting`（暂停等待卡片）、`completed`、`failed`、`cancelled`、`interrupted`，或 `skipped`（触发没有启动 Run） |
| `error` | 一个[运行错误](#运行错误)；正常完成、仍在运行或等待的 Run 为 `null` |
| `started_at`、`finished_at` | epoch 秒；运行中 `finished_at` 为 `null` |
| `usage` | 这个 Run 的用量，没有调用过模型时为 `null`：`input_tokens`（含缓存部分）、`output_tokens`、`cache_read_tokens`、`cache_write_tokens`、`total_tokens`，都是该 Run 各次模型调用之和；已知时还有 `last_input_tokens`（最后一次调用的提示长度）和 `context_window`（为那次调用做预算所依据的窗口） |
| `model` | Run 所用模型的名称，与 `/api/agents` 的 `model` 是同一个值；无法确定名称时为 `null`，0.9.453 之前的记录也为 `null` |
| `model_label` | 设置 → 模型里这个模型现在的名字，请求时读取：改了名的配置，以往的 Run 也随之改名；没有配置用到它，或服务器没有模型设置（`create_app` 未传 `settings_dir=`）时为 `null` |

- **一个 Run 有一段或多段。**Run 运行期间排队、到它结束时还在等待的消息，会开启同一个 Run 的新一段：
  对 agent 来说它是一次独立的运行，有自己的 id，即[钩子](observability.md#事件钩子)里的 `ctx.run_id`，
  以及它所含消息的 `ref`、`at` 和 `entry` 里的 `run`；记录仍挂在第一段的 `run_id` 下。恢复运行不会开启新段。
  Run 的第一段，两个 id 相同。
- **`model` 是最近一段的模型。**失败后换了模型再继续的 Run 仍是同一条记录，它的全部用量都记在新模型名下。
  两个模型配置用同一个模型名时，读到的是同一个名字。
- **记录先写。**收到 `run_finished` 时，该 Run 的记录里已经有最终的 `status` 和 `usage`：用
  `/api/runs/history?run_id=` 读取。
- **翻页。**`since` 按 `finished_at` 过滤，排序按 `started_at`，所以翻页期间结束的 Run 可能返回两次，
  但不会漏：按 `run_id` 去重即可。
- **删除对话会删掉它的全部内容；每次运行的 token 数、时间和模型会留下，用于用量统计；删除全部对话会一并删除。**
  留下的记录 `session_id` 和 `error` 都为 `null`；Run 当时还没结束的，`status` 为 `cancelled`；
  没有用量的 Run 不留记录。

### 运行错误

Run 没有正常完成的原因，在 API 的各处都是同一个对象：运行记录（`/api/runs/history`、
`/api/schedules/{id}/runs`）、`run_finished` 事件和对话摘要里的 `error`，以及对话和定时任务上的
`last_error`；没有错误时为 `null`：

```json
{"message": "Incorrect API key provided", "code": "provider_auth"}
```

`message` 是给人看的文字。`code` 总是存在，取值是聊天流 `run_failed` 事件所用的[运行错误码](#聊天-sse-流)之一。
被停止的 Run 是 `cancelled`。没有更具体错误码的记录也用 `internal`：没能启动 Run 的定时触发（原因见
`message`），以及在记录错误码之前写下的旧记录。

聊天流自己的 `run_failed` 事件是另一种内容更多的结构（见下文）。

### 其他行为

- 同一 Session 中已有 Run 正在执行时，再次发起聊天流会连接到现有 Run，而不是另起 Run
  或报错。
- Workspace 的浏览和读取路由始终以只读方式访问工作区，不受 Agent 自身模式影响，并沿用
  Agent 的 `denied_paths`；附件上传写入的是对话自己的附件目录，不是工作区。文件列表会过滤 `__pycache__`、
  `*.pyc`、`venv`、`node_modules` 等可重新生成的内容。目录列表（`/api/workspace/files`）
  会显示点开头的文件，但不含 `.git`，也不含读取规则不允许的（`.env`、凭据文件）。

### 阻塞式 Turn

`POST /api/chat` 与聊天流启动同样的托管 Run，并在 Run 结束后返回结果。因此在整个 Turn
期间 Run 都占用该聊天：同一聊天的另一个 `/api/chat` 返回 409 `run_active`；聊天流的消息、
子 Agent 的报告或定时任务的触发都会作为追加指令注入这个 Run，此时 `output` 是 Run 最后的
回答。`/api/chat/cancel`、删除聊天或服务端关闭都会停止它（409 `run_cancelled`）；失败返回
500 `run_failed`；它也计入并发 Run 上限（429）。客户端中途断开不会停止它：Run 会像断开的
聊天流一样执行完毕并写入聊天。

阻塞式 Turn 的审批请求没有客户端能看到，因此需要审批的 Tool 调用不会等待决定：由 Agent 的
`approval_handler` 决定，否则拒绝——与 [`Runner.run`](tools.md#工具审批) 相同。

## 聊天 SSE 流

`POST /api/chat/stream` 和 `/api/chat/reconnect` 返回 `text/event-stream`。每条消息由
`event:` 和 `data:` 组成，对应 Runner 的[类型化事件](streaming.md#事件清单)；`data:`
使用 JSON 编码。Runner 发出的事件沿用原名，写成 snake_case：`ToolCallStarted` 就是
`tool_call_started`。没有内容可显示的事件不发帧（`RunStarted`、`ModelCallStarted`、
`TurnEnded`）；下表其余的名字是服务器自己的。不要和 `/api/events` 为所有对话的 Run 发送的
[`run_started`、`run_finished`](#生命周期事件) 混淆。

字段后的 `?` 表示该字段可能不存在。

| SSE 事件 | 数据 |
| --- | --- |
| `session` | `{session_id, run_id}`：每个聊天流的第一条事件，标明对话和所跟随的 Run（即其生命周期事件中的 `run_id`） |
| `snapshot` | `{session_id, status, entries}`：重连时的当前状态，包含已完成的 Turn |
| `text_delta` | `{delta}` |
| `reasoning_delta` | `{delta}` |
| `output_discarded` | `{}`：清除当前 Turn 已显示的增量内容 |
| `model_call_completed` | `{message, usage}`：完整的模型回复；`usage` 是这次模型调用的用量，`last_input_tokens` 即它的提示长度；已知时 `context_window` 是为它做预算所依据的窗口（运行记录保留最后一个） |
| `input_injected` | `{content, turn, origin, token}`：`origin` 是[谁产生的](cancellation.md#输入是谁产生的)——`"user"`，或后台任务报告的 `"subagent"`、定时任务触发的 `"scheduler"`。`token` 是这条消息的 id：`/api/chat/inject` 返回的或由调用方给定的 `id` |
| `input_rejected` | `{token, origin, reason, turn}`：[输入护栏](guardrails.md)拒绝了一条排队的消息。消息被丢弃，Run 继续；这个帧不带内容，`token` 说明是哪一条 |
| `tool_call_started` | `{id, name, arguments, elapsed?}`：`arguments` 是原始 JSON 字符串。`elapsed` 是该调用已运行的秒数，只出现在 `/api/chat/reconnect` 重放的、仍在运行的调用上；实时帧没有这个字段，因为调用刚开始 |
| `tool_call_progress` | `{id, message, progress, total}`：运行中的调用 `id` 进行到哪了（[工具进度](tools.md#报告进度)）。每条取代该调用的上一条；`tool_call_completed` 之后不会再来。`message` 是自由文本，可以多行（最多 16,384 个字符）；`progress`、`total` 为数字或 `null` |
| `tool_call_completed` | `{id, name, output, is_error, images?, arguments?, task?}`：`images` 列出 `{index, mime_type}`，图片本身通过 `GET /api/sessions/{id}/tool-images/{call_id}/{index}` 获取。出错时带上该调用的 `arguments`：没开始执行就被拒绝的调用（被规则拒绝、工具不存在、参数格式错误等）不会先发 `tool_call_started`。`task` 是这次调用启动或续跑的子任务的 `spawn_id`（`spawn_subagent`、`send_to_subagent`）；会话的 `tool` 消息里也有 |
| `tool_call_failed` | `{id, name, type, message, hint?}`：调用 `id` 抛出了错误（`type` 是它的类名）。Run 继续：随后是该调用的 `tool_call_completed`，带着告诉模型的内容 |
| `todo` | `{call_id, name, todos}`：结构化 todo 更新，替代该调用的 `tool_call_completed` |
| `approval_required` | `{id, name, arguments, reason, scopes, granted, expires_at}` → 通过 `POST /api/chat/approve` 回答。`reason` 是为什么要问（除了“不在允许清单上”之外没什么特别时为空）；`scopes` 是“总是允许”会放开的范围——全部列出、一起记住（`[]` = 不提供）；`granted` 为 true 表示已有授权替用户答了——显示一行提示而不是卡片；`expires_at`（epoch 秒，`null` = 不过期）是无人回答时不再在线等待的时刻：运行就此暂停 |
| `approval_resolved` | `{id, approved, cause, superseded?}`——请求 `id` 已有结论：`cause` 为 `user`（任一标签页的回答）、`cancel`（运行被停止；或 `POST /api/chat/send_now` 把没人回答的卡片拒掉，此时带 `superseded: true`：新消息先到，调用没执行；运行何时读到它看 `input_injected`）或 `policy`（等待期间对话切换了权限模式，由新模式允许或拒绝），或 `reviewer`（总是 `approved: true`：[发卡之前先问的](web-ui.md#审批) Agent `approval_handler` 批准了这一次调用；之前没有 `approval_required`，客户端要为这个 id 新建一条记录）。发给所有连接中的客户端，并随当前 Turn 回放，卡片一旦有结论就不再可点 |
| `suspended` | `{id}`——运行停在调用 `id` 上等待回答：审批卡片到 `expires_at` 仍无人回答、`ask_human` 的问题在 `suspend_after` 内无人回答，或者工具自己把回答延后。事件流结束，没有 `run_completed` 或 `run_failed`。卡片仍然有效；之后随时回答它（`POST /api/chat/approve` 或 `POST /api/chat/answer`，重启后也可以）都会续跑。期间该对话的 `GET /api/sessions/{id}` 以 `waiting` 带上它（`kind` 为 `approval`、`question`，或 `call`：其他工具的等待，往对话发消息即可续跑），`GET /api/runs` 把这个运行列为 `waiting` |
| `turn_started` | `{turn, agent}` |
| `model_call_retrying` | `{attempt, max_attempts, delay, message}`：模型调用遇到暂时性错误，`delay` 秒后进行第 `attempt + 1` 次尝试 |
| `context_compacting` | `{active}`：上下文策略开始（`true`）或结束（`false`）耗时的[压缩](context.md)工作；总是成对出现，`false` 先于 `context_compacted` |
| `context_compacted` | `{reason, reactive, summary, tokens_before, tokens_after, detail, position, usage}`：[上下文压缩](context.md)通知；`position` 是本次运行在它之前已有的条目数，`usage` 是它的摘要调用花掉的用量（`{input_tokens, output_tokens, cache_read_tokens, cache_write_tokens}`，没有调模型时为 `null`） |
| `refs` | `{refs, entries}`：刚结束的 Run 中各条用户消息的 `ref`，按顺序排列；`entries` 与之一一对应：`{question, answer}`，即这条消息和它的回复中第一条回答的 `{run, index}`（没有回答时为 `null`），与刷新后 `at.first` 给出的位置相同；在 `run_completed` 之前发送。未配置 checkpointer 时不发送；Run 中含有流里从未显示过的用户条目（结构化输出的修复提示）时也不发送，下次加载对话时会补上 |
| `timing` | `{finished_at, duration}`：刚结束的 Run 在其 segment 中记录的完成时间（epoch 秒）和用时（秒），实时显示因此与刷新后一致；在 `run_completed` 之前发送。segment 未记录用时时不发送 |
| `mcp_unavailable` | `{servers}`，即 `[{name, error}]`：Run 开始时没连上的“设置 → MCP”服务器；Run 不带它们的工具继续。只在实时流中发送，刷新后不重放 |
| `elicitation` | `{id, server, message, schema, url, timeout, expires_at}`——[MCP 服务器在工具调用中途问用户](mcp.md#向用户提问的服务器) → 用 `POST /api/chat/elicit` 回答。`server` 是它的名字（没有时为 `null`），`message` 是它的原话，纯文本。两种情况二选一：`schema` 是要填的表单（MCP 的扁平 JSON Schema；没有 `properties` 就是一次确认），`url` 为 `null`；或者 `url` 是请用户打开的 `http(s)` 链接，`schema` 为 `null`。`timeout` 是它等多少秒，`expires_at`（epoch 秒）是到期时间；一直等到调用结束时两者都是 `null`。Run 还在时 `/api/chat/reconnect` 会重放它；它不进 transcript |
| `elicitation_resolved` | `{id, action, cause}`——请求 `id` 已有结果：`action` 是告诉 MCP 服务器的回答（`accept`、`decline` 或 `cancel`），`cause` 是 `user`（任一标签页回答）、`timeout`（没人及时回答）或 `cancel`（调用先结束了：运行被停止）。不带任何值：用户填的内容只交给服务器。停止运行的那个客户端要自己关掉卡片，它的流在这一帧之前就结束了 |
| `run_completed` | `{output, usage, direct?, cut?}`：Run 给出了回答。随后流结束；如果还有排队的消息，处理它们的下一次 Run 会接在同一条流上。`direct`（只会是 `true`）：`output` 是这次运行最后一个工具结果，来自 [`return_direct`](tools.md#结果直接作为回答return_direct) 工具，页面把它画成回答。`cut`（同样只会是 `true`；1.5.2 起）：回答在输出 token 上限处被截断，`output` 不完整或为空 |
| `run_failed` | `{type, message, code, status_code?, retryable?, hint?}`：Run 结束但没有回答，被停止（`code` 为 `cancelled`）或失败；总是流的最后一条 |

`run_failed` 事件的 `code` 标明错误类别；`status_code` 和 `retryable` 来自 Provider 错误，
`hint` 来自带有提示的 lovia 错误：

| 运行错误码 | 含义 |
| --- | --- |
| `provider_auth` | Provider 拒绝了凭据（401 / 403） |
| `provider_not_found` | Provider 没有这个模型或地址（404） |
| `rate_limited` | Provider 限流（429） |
| `overloaded` | Provider 过载（503 / 529） |
| `timeout` | Provider 请求超时 |
| `network` | 与 Provider 的连接失败 |
| `provider_error` | 其他 Provider 错误 |
| `context_overflow` | 提示词超出模型的上下文窗口 |
| `budget_exceeded` | 触发了 `RunBudget` 限制 |
| `max_turns` | Run 达到 `max_turns` 仍未完成 |
| `cancelled` | Run 被取消 |
| `guardrail` | Guardrail 拒绝了输入或输出 |
| `output_invalid` | 输出无法解析为 Agent 的 `output_type` |
| `internal` | 其他错误 |

聊天流不使用 Last-Event-Id。连接中断后，客户端重新 POST `/api/chat/reconnect`，会依次收到
最新的 `snapshot`、当前 Turn 的事件回放和后续实时事件；尚未处理的 `approval_required`
也会重放，仍在运行的每个调用再补一条最新的 `tool_call_progress`。如果客户端处理过慢导致连接关闭，恢复方式相同。以 `:` 开头的注释行是保活信号，
应直接忽略。

何时重连：对话的 `GET /api/sessions/{id}` 带有非空的 `active_run_id` 时，说明有 run 在跑；
`/api/chat/approve` 或 `/api/chat/answer` 返回 `resumed: true` 时，说明一个挂起的 run 刚被恢复，
还没有客户端连着。两种情况都 POST `/api/chat/reconnect` 来跟上它。

客户端必须忽略不认识的内容：名字未知的 SSE 事件（这里和 `/api/events` 都是）、负载或 JSON
响应里的未知字段、`/api/info` 的 `features` 里的未知 key。任何版本都可能新增这些，不算破坏性变更。

## 内置浏览器客户端

`lovia/web/static/js/core/api.js` 是零依赖客户端，封装了聊天、Session、定时任务、Workspace 和
Memory 等接口。解析 JSON 的方法在请求失败时抛出带有 `status`、`code` 和 `hint` 的 `Error`。
流式方法（`streamChat`、`reconnect`）和不返回数据的操作（`approve`、`answer`、`cancel`、
`deleteSession`、`deleteAllSessions`）则直接返回原始 `Response`；失败时可用
`apiError(response)` 构造同样的 `Error`，该函数也已导出，可用于自己的 `fetch` 调用。
`readSSE(response)` 用于异步遍历流中的 `{event, data}`。

```js
import { api, readSSE } from "./api.js";

const res = await api.streamChat({ message: "hello" });
for await (const { event, data } of readSSE(res)) {
  if (event === "text_delta") render(data.delta);
}
```

可以把它复制到自己的前端里，也可以将其作为其他语言客户端的参考实现。代码量很小，便于移植。
它和页面的其他 JavaScript 模块一样不在[稳定范围](stability.md)内。

## 客户端类型

`/api/openapi.json` 描述了所有路由，`components.schemas` 里还有每种 SSE 负载。从运行中的
服务器生成 TypeScript 类型，每次升级后重新生成：

```bash
npx openapi-typescript http://127.0.0.1:5683/api/openapi.json -o lovia-api.d.ts
```

OpenAPI 无法描述事件流，所以每条流的事件是一个 schema，它的属性把事件名映射到负载类型：
`/api/chat/stream` 和 `/api/chat/reconnect` 是 `ChatStreamEvents`，`/api/events` 是
`LifecycleEvents`。配合[内置客户端](#内置浏览器客户端)的 `readSSE`：

```ts
import type { components } from "./lovia-api";

type ChatEvents = components["schemas"]["ChatStreamEvents"];
type ChatFrame = { [K in keyof ChatEvents]: { event: K; data: ChatEvents[K] } }[keyof ChatEvents];

const res = await api.streamChat({ message: "hello" });
for await (const frame of readSSE(res) as AsyncIterable<ChatFrame>) {
  if (frame.event === "text_delta") render(frame.data.delta);
  else if (frame.event === "tool_call_started") showCall(frame.data.name, frame.data.arguments);
  // 其他事件（包括更新版本新增的）：忽略
}
```

这些类型描述的是生成它们时的服务器。更新的服务器可能发送类型里没有的事件、字段和 `features`
key：处理认识的，忽略其余的，正如[聊天 SSE 流](#聊天-sse-流)的要求——所以不要对
`frame.event` 写穷尽式 `switch`。

## ChatStore

`ChatStore` 组合了 API 所需的几类存储：保存 transcript 的 `Session`、保存标题、时间戳、
置顶状态和可恢复 `active_run_id` 的 `ChatMeta` 表，以及 checkpointer、定时任务表和运行记录表。
`ChatStore.sqlite(path, wal=True)` 将这些数据放进同一个文件，并使用 WAL 模式，
使共用该文件的几个存储不必互相排队（见 [Web 服务](web-server.md)）；`ChatStore.in_memory()` 适合
测试和演示；`ChatStore(session=..., meta_path=...)` 可以接入自定义 `Session` 后端，
同时保留聊天元数据功能。

## 使用建议

- **API 不做限流，也不默认认证。** `create_app(token=...)` 可以加上 token
  验证，`serve()` 在非回环地址上从不匿名开放 API（见[认证](#认证)）。单一共享 token 只适合单用户场景；多用户身份、权限和配额应由网关
  负责。`cors_origins` 默认为空，只有显式配置后才会发送 CORS 响应头。
- **聊天 SSE 由 POST 发起。** `/api/chat/stream` 和 `/api/chat/reconnect` 需要使用
  `fetch` + reader，不能使用原生 `EventSource`；`GET /api/events` 则专门供
  `EventSource` 使用。
- **`tool_call_completed` 里的 `output` 是字符串**：模型收到的渲染结果
  （[`ToolCallCompleted.output`](streaming.md#工具与审批)），不是工具的原始返回值。结构化结果
  通过专门的帧（`todo`）或 [UI 组件](web-extensions.md#ui-组件)到达客户端。
- **`snapshot` 按 Turn 记录，不按 token 记录。** 如果在回复中途重连，服务端会重新发送
  当前 Turn 已产生的 delta。客户端应按 Turn 做幂等渲染，或在收到 `snapshot` 后清空当前
  Turn 的临时内容。

## 延伸阅读

- [Web 服务端](web-server.md)：承载这些路由的服务端配置
- [流式输出](streaming.md)：同一套事件的进程内形式
- 示例：[`27_web_api.py`](../../examples/27_web_api.py)
