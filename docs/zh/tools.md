# 工具

`@tool` 将带类型信息的 callable 包装为 `Tool`，并生成 JSON Schema。Runner 统一处理参数校验、
并发、重试、超时和输出截断。

```python
from typing import Annotated

from pydantic import Field

from lovia import tool


@tool
async def lookup_order(order_id: str) -> str:
    """根据订单号查询订单。"""
    return f"{order_id}: 已发货"


@tool(strict=True)
def search_docs(
    query: Annotated[str, "搜索关键词"],
    limit: Annotated[int, Field(ge=1, le=10)] = 5,
) -> list[str]:
    """搜索内部文档。"""
    return []
```

通过 `Agent(tools=[...])` 挂载工具。同步函数在线程池中执行，不会阻塞事件循环；
`async def` 函数则会被直接 `await`。

先按 Tool 的行为选择保护措施：

| Tool 特征 | 建议配置 |
| --- | --- |
| 纯读取、彼此独立 | 保持默认并发 |
| 写入或其他不可重入副作用 | `parallel=False` |
| 临时故障可以安全重试 | `retries=` 与 `timeout=` |
| 崩溃后可以安全地再调一次（读取、查询） | `idempotent=True` |
| 结果本身就是成品回答（条款原文、报告） | `return_direct=True` |
| 涉及费用、发送或删除 | `permission="ask"` |
| 读写工作区里的 `path` | [`permission=path_permission("read")`](workspace.md#在代码和自定义工具中使用) |
| 可能返回大量内容 | `max_output_chars=` |

## Schema 推导

模型会看到 `name`、`description`，以及参数的 JSON Schema：

- **name**：默认是函数名，除非 `@tool(name=...)` 覆盖。
- **description**：来自 docstring（或 `@tool(description=...)`）。这是模型判断
  **什么时候**调用工具的唯一依据，请写给模型看，而不是写给同事看。
- **parameters**：来自类型标注。默认值让参数变成可选；`Annotated[T, "text"]`
  添加纯字符串描述；`Annotated[T, Field(...)]` 携带完整 Pydantic 约束
  （边界、pattern、描述）。Pydantic model、dataclass、`TypedDict`、literal、
  union 都可以作为参数类型。
- **`strict=True`**：让 provider 在模型写调用时就按 schema 约束（OpenAI 的
  `function.strict`、Anthropic 的 `strict`）。见[严格工具](#严格工具)。

参数会在函数运行前按签名校验（并转换类型）。无效参数不会进入你的代码，而是变成
`InvalidToolArguments` 错误结果，带一个紧凑的校验消息（签名里没有的参数名会被点出，
并列出真正的参数名），让模型修正调用。确定性的
参数错误不会重试。

### 严格工具

不开 `strict` 时，schema 只是建议：模型通常会照做，不照做的调用由校验拦下。
`@tool(strict=True)` 改由 provider 来约束，参数一定能解析，也一定符合 schema。

严格工具发出时带 `"strict": true`（OpenAI 是 `function.strict`，Anthropic 是工具上的
`strict`），schema 也换成 strict mode 接受的形式：

- 每一层的每个参数都必填。有默认值的参数也由模型给出，默认值写进它的描述。
- 任何位置都不允许多余的键（`additionalProperties: false`）。
- strict mode 没有的限制（`ge=`、`le=`、`min_length=`、`max_length=` 等）同样写进描述。
  按签名做的校验仍然会检查它们。

有些签名没有严格形式，`@tool(strict=True)` 会在模块加载时抛 `UserError`：

| 无法表达 | 换成 |
| --- | --- |
| `dict[str, X]`：键事先不知道 | 键值对 model 的列表 |
| `Any`、不带类型参数的 `list` 或 `dict` | 写明的类型 |
| 递归 model | 扁平的 model |
| tuple、discriminated union | model、普通的 `A \| B` union |

`tool.parameters` 里存的就是严格形式，想看模型收到什么就看它。背后的函数是
`lovia.schema.strictify(schema)`：返回严格的副本，或者 `None`。

这个标记会发给所有端点。不认识它的端点要么忽略，要么拒绝请求；遇到后者就不要开
`strict`。Anthropic 限制一次请求最多 20 个严格工具，这些工具里 union 类型（`X | None`）
的参数合计最多 16 个，所以只给调用出错代价高的工具开，不要全开。

## 接收运行上下文

把一个参数标注为 `RunContext`（名字随意），runner 就会注入本次运行的实时句柄：
依赖、transcript、usage、mailbox、cancel token。

```python
from lovia import RunContext, tool


@tool
async def save_note(ctx: RunContext, text: str) -> str:
    """为这段对话保存一条笔记。"""
    await db.save(ctx.session_id, text)
    return "已保存"
```

这个上下文参数不会出现在模型看到的 Schema 中。最多只能有一个参数带此标注，
否则会抛 `UserError`。相关字段见[核心概念](concepts.md#runcontext访问运行状态)。

## 错误语义

工具抛出异常**不会**结束运行。runner 会捕获它，把 `"Tool error: ..."` 字符串作为
本次调用结果返回给模型，让模型自己调整：换参数重试、选择另一个工具，或解释问题。
如果你想主动控制这条错误消息，可以抛 `ToolError`（可带 `hint=`）。

三个异常是特殊的：

- `InvalidToolArguments`：确定性错误；不重试，直接变成错误结果。
- `RunCancelled`：运行级信号；会重新抛出并结束运行。
- `BudgetExceeded`：按来源不同有不同语义。由本次运行自己的预算抛出时，会在下一个安全点结束
  运行；如果发生在被委派的 [agent-as-tool](multi-agent.md#agent-as-tool) 子运行里，
  它是可恢复的委派失败，会变成工具错误结果。

## 并发执行与屏障

模型在同一轮请求多个调用时，工具**默认并发执行**。顺序敏感的工具可以关闭并发：

```python
@tool(parallel=False)
async def apply_migration(name: str) -> str:
    """执行数据库迁移；不能和其他工具并发。"""
    return "applied"
```

`parallel=False` 会让这个调用成为**执行屏障**：本轮已经在跑的调用先完成，
这个工具单独运行，然后剩下的调用继续。一轮里如果全是屏障工具，就会退化成完全串行执行。

实践中重要的细节：

- 内置工作区 mutator（`write_file`、`edit_file`、`shell`）默认 `parallel=False`；
  只读工具保持并发。
- Preflight（预算检查、审批、参数校验）总是按请求顺序串行执行，所以审批提示
  和预算计数在并发执行时仍然确定。
- 结果按完成顺序 checkpoint 并追加进 transcript；下游都通过 `call_id` 配对调用和
  结果，所以顺序只影响展示。同一轮里如果有调用重复使用了同一个 id（provider 的
  怪癖），这一轮就串行执行，保证结果按请求顺序配对。
- 不同调用的流式事件会交错；用 `ev.call.id` 关联
  （见[流式输出](streaming.md#工具与审批)）。
- `parallel=` 控制的是**执行**。请求侧的对应项，也就是模型是否可以在同一轮发出
  多个工具调用，是 `ModelSettings.parallel_tool_calls`
  （见 [Provider](providers.md#modelsettings)）。
- 每个调用（屏障也一样）都在自己的 task 里运行：工具设置的 `ContextVar` 只留在
  这次调用里，工具里的 `asyncio.current_task()` 也不是运行本身的 task。

## 报告进度

耗时的调用可以在运行中说明进行到哪了。在工具函数体里调用
`lovia.tools.progress_reporter()`，会得到一个绑定到这次调用的函数：

```python
from lovia.tools import progress_reporter

@tool
async def crawl(urls: list[str]) -> str:
    """抓取每个页面。"""
    report = progress_reporter()
    for i, url in enumerate(urls):
        report(f"fetching {url}", i, len(urls))
        ...
    return "done"
```

每次报告都会变成一个 [`ToolCallProgress`](streaming.md#工具与审批) 事件，并**取代**
该调用的上一条：`message` 是此刻要展示的内容（自由文本，需要的话可以多行——给出
整段输出尾部，而不是增量），`progress`、`total` 是可选的计数。Web UI 在调用卡片上
显示最后一行（`shell` 调用的进度就是它的输出，显示最后五行），[自定义卡片](web-customizing.md)
能拿到全部内容。调用运行超过两秒后，卡片上还会显示已运行的时长。

- 这个函数可以带到工作实际发生的地方：另一个 task、线程（同步工具就在线程里跑）、
  库的回调。它从不抛异常。
- 间隔不到 0.25 秒的报告会合并成最新的一条；投递尽力而为——调用返回前一刻的报告
  可能发不出去。
- `message` 最多 16,384 个字符，超出时保留尾部。
- 调用结束后，以及不在运行循环执行的调用里（直接调用工具函数、测试），这个函数
  什么也不做。
- 进度不会写进 transcript、checkpoint 或会话。

MCP 工具会把服务器发来的进度通知报告出来（见 [MCP](mcp.md)）。

## 重试与超时

```python
@tool(retries=2, timeout=10.0)
async def flaky_lookup(key: str) -> str:
    """从一个偶尔抖动的服务读取数据。"""
    ...
```

- `retries`：首次失败后的重试次数（默认 `0`）；两次尝试之间是指数退避，最大 5s。
  `None` 表示继承 agent 的 `default_tool_retries`。
- `timeout`：每次尝试的秒数；`None` 表示继承 agent 的 `default_tool_timeout`
  （默认无超时）。
- 取消、预算耗尽和参数无效永不重试，因为重试不会改变这些条件。
- 工作区里会改动状态的工具（`write_file`、`edit_file`、`shell`、`kill_process`）
  设了 `retries=0`，`default_tool_retries` 不会重跑它们：一次失败的改动可能已经
  发生了。你自己有副作用的工具也建议这样设置。

## 被打断的调用与 `idempotent=`

run 可能在工具运行时停下：被取消、服务重启、进程崩溃。
[恢复](sessions-and-checkpoints.md#恢复运行的过程)这个 run 时，没有结果的调用分两种：

- **还没开始**（排在屏障后面、在等审批）：照常执行。
- **可能已经开始**：只有工具声明可以重跑时才再执行。否则它的结果会说明 run 在工具
  返回前停下、结果未知，由模型决定下一步：先核实，或者再调一次。

```python
@tool(idempotent=True)
async def get_order(order_id: str) -> dict:
    """查询订单。"""
    ...
```

`idempotent=True` 声明：用同样的参数再调一次，不会再改变什么，返回的结果也同样有用，
比如读取和查询。默认是 `False`，所以扣费、发送、发帖这类工具不会被悄悄重放。内置工具
在成立的地方设了它：读取类（`read_file`、`list_files`、`grep_files`、`web_fetch`、
`web_search`、`now`、记忆的 `recall` 等）、`ask_human`、`todo_write` 和
`cancel_subagent` 是幂等的；`shell`、`write_file`、`edit_file`、`read_process_output`、
`kill_process`、记忆的 `remember` / `forget` 和其余子代理工具不是。MCP 工具按
它的 `readOnlyHint` / `idempotentHint` 注解来定（见 [MCP](mcp.md)）。

抛出 `RunSuspended` 的工具是在要求之后再调一次：恢复时不管这个标记，都会从头重跑。

## 结果直接作为回答：`return_direct=`

有些结果本身就是成品：合同条款原文、查询结果表、专家 Agent 的回答。
`return_direct=True` 让 run 以这个结果原样结束，不再让模型转述一遍：

```python
@tool(return_direct=True)
def lookup_clause(n: int) -> str:
    """原样返回合同条款。结果会原样展示给用户，请单独调用。"""
    ...
```

只有当这一轮**恰好一个**调用、指向这样的工具、且结果不是错误时，run 才这样结束。
一轮两个调用、工具抛异常、参数不合法、审批被拒，都照常交回模型。结束时：

- `RunResult.output` 是结果文字原样（空字符串也算），`RunResult.direct` 为 `True`。
  `finish_reason` 是这一轮的（比如 `"tool_calls"`）。
- 输出 guardrail 照常判它；`Continue` 会把结果和反馈交给模型再走一轮。
- 结果作为工具结果留在历史里，下一次 run 模型会看到它，只一份。`max_output_chars`
  会截断它，会话的 `trim_tool_results()` 之后也可能把它缩短。
- 模型在同一轮写的文字留在 transcript 里，不进回答。
- 不能与结构化输出同时使用：`output_type` 不是 `str` 的 run 带着这样的工具，
  启动时抛 `UserError`。

`Agent.as_tool(return_direct=True)` 让专家的回答成为 run 的回答。在 docstring 里写明
"结果会原样展示给用户，请单独调用"，模型就很少把它和别的调用放在一轮。

在 `lovia web` 里，这个结果就是回复：以 Markdown 显示在折叠的步骤下面，随回复一起复制，
导出和摘要里也算作助手的回答。结果是 [UI 组件](web-extensions.md#ui-组件) 或带图片时，由展开的卡片显示，
不另画一份。

## 输出截断

工具输出写入 transcript 前会先限长：优先使用工具级
`@tool(max_output_chars=...)`，否则使用 agent 的 `max_tool_output_chars`
（默认 **200,000 字符**，这是防止异常输出占满上下文的安全上限，而非内容管理策略）。超出上限的输出会保留
头部和尾部，并标明省略了多少内容；原始返回值会被丢弃。

这是一项经过权衡的有损处理：从源头控制内存、Checkpoint 和 Session 的开销。
`recall_tool_result` 看到的也是截断版本。某个工具如果必须保留完整输出，应该把内容写到
[工作区](workspace.md)，然后返回路径。（这和[上下文压缩](context.md)不同；压缩是
无损、只作用于 view 的。）

返回结构化文本（比如 JSON）的工具会被从结构中间截断。`lovia.tools.output_limit()` 给出当前
这次工具调用的上限（不在工具调用中、或没有上限时为 `None`），这样的工具可以先检查剩余空间，
用一个模型能据以调整的错误失败：

```python
from lovia import ToolError
from lovia.tools import output_limit

out = json.dumps(rows)
if (limit := output_limit()) is not None and len(out) > limit:
    raise ToolError(f"{len(out):,} chars; the cap is {limit:,}", hint="filter the rows")
```

Web UI 的 `ui_result` 对它的信封就是这样做的。

## 结果渲染器

模型收到的是字符串。默认规则是：字符串原样通过，其他值 JSON 序列化（Pydantic model、
dataclass、enum、日期、path 都会处理）。可以按工具或按 agent 覆盖：

```python
@tool(result_renderer=lambda rows, ctx: format_as_markdown_table(rows))
async def top_customers(n: int = 10) -> list[dict]: ...
```

解析顺序：工具自己的 `result_renderer`，否则 agent 的 `tool_result_renderer`，否则默认
渲染器。渲染器只处理**成功**结果；runner 生成的 `"Tool error: ..."` 字符串会绕过
它们。原始、未渲染的值仍然会通过 `ToolCallCompleted.result` 到达观察者。

### 返回图片

工具返回内容片段（content part）时，不经渲染器，原样交给模型：可以是一个 `ImagePart`，也可以是
字符串和片段混合的列表：

```python
from lovia import ImagePart, tool

@tool
async def screenshot(url: str) -> list:
    """截取页面。"""
    return ["页面渲染结果：", ImagePart.from_path(await capture(url))]
```

不需要再做别的：不收图的模型（[`supports_vision`](providers.md#openai-provider)）
在每张图片的位置看到一行说明文字。`@tool(returns_images=True)` 是可选的，只对工作区或
Plugin 提供的工具起作用：标注后，这个工具不再提供给不收图的模型，省掉一次看不到结果的调用。
`Agent(tools=...)` 里的工具总会提供。

## 工具审批

每个 Tool 都带一个 `permission`：`"allow"`（默认）直接执行，`"ask"` 交给人决定，
`"deny"` 拒绝。它可以是常量、带理由的 `Verdict`，或接收已解析参数和实时 Run Context 的谓词。
（想给不是你写的 Tool 定规则，比如插件的、MCP server 的，就给 Agent 配一个
[工具护栏](guardrails.md#工具护栏)：每次调用都会问到它，它和 Tool 自己的 `permission` 里更严的
那个生效。）

```python
from lovia import Agent, Runner, Verdict, events, tool


def refund_policy(args, ctx):
    cents = args["amount_cents"]
    if cents > 1_000_000:
        return Verdict("deny", "Refunds above 10,000 USD go through finance.")
    if cents > 5_000:
        return Verdict("ask", f"Refund of {cents / 100:.0f} USD exceeds the 50 USD limit.")
    return "allow"


@tool(permission=refund_policy)
async def refund(order_id: str, amount_cents: int) -> str:
    """执行退款。"""
    return "refunded"


agent = Agent(name="support", model="<model>", tools=[refund])
handle = Runner.stream(agent, "为订单 A123 退款 60 美元。")

async for event in handle:
    if isinstance(event, events.ApprovalRequired):
        print(event.reason)  # "Refund of 60 USD exceeds the 50 USD limit."
        event.approve()  # 或 event.reject("改用店内积分")

result = await handle.result()
```

总是要问的工具写 `@tool(permission="ask")` 就够了。判定需要 I/O（查一次库、问一次远端）时，
谓词可以写成 `async def`，调用会等它返回。谓词返回决定或 `Verdict`，
**不接受 `bool`**（含义太容易反过来；返回 bool 会被当作非法判定，调用被拒并发出
`ToolCallFailed` 事件）。

`deny` 判定不会到人那里：模型收到 `Tool refund was denied by policy: <理由>`，什么都不会执行。
`ask` 判定让 Runner 发出 `ApprovalRequired`——带着判定的 `reason`（除了“不在允许清单上”
之外没什么特别时为空）和 `scopes`（“总是允许”会放开的范围；串起来的 shell 命令可能有多个，
一起授权；为空表示不该提供这个选项）——并按以下顺序取得决定：

1. 流式消费者调用 `event.approve()` 或 `event.reject(reason)`。理由会以
   `Tool refund was not approved: <理由>` 的形式到达模型，让它换做法而不是重试。
2. Agent 的 `approval_handler(request, ctx)`——参数是待决的 `ApprovalRequired`——返回
   `True` / `"allow"`、`False` / `"deny"`、`Approval(False, reason)`，或 `"ask"`：本处理器不作决定。
   每个请求只调用它一次：在这里，或者更早，由先用它审核的消费者调用（见下文）。
3. 没有任何一方决定时拒绝调用；审批始终 fail closed。

如果决定来自 Web 端点、机器人或另一个异步任务，可使用 `RunHandle` 的带外通道：

```python
handle.approvals.approve(call_id)
handle.approvals.reject(call_id, reason="今天不行")
handle.approvals.suspend(call_id)  # 稍后再答（见下文）
handle.approvals.release(decision=False)  # 拒绝所有仍在等待的调用
```

内置服务端通过 SSE 和 `POST /api/chat/approve` 暴露同一流程。Workspace 的 `ask` 判定和
配置了 `permission` 的 MCP Tool 也使用这个通道。

消费者在请求等待期间改了权限（比如服务层切换了对话的模式）时，可以让它重新判定：`await request.recheck()`
用调用的参数再跑一次工具自己的检查，返回新的 `Verdict`——`allow` 或 `deny` 可以用 `approve()` / `reject()`
结算，`ask` 表示仍需人来决定。

有自己审批流程的消费者（聊天页面、机器人、命令行程序）可以在给人看任何东西之前，先问一下 Agent 的
`approval_handler`：`await request.review()` 返回 `"allow"`（批准这一次调用）或 `"ask"`（继续自己的流程）。
它只给建议，不结算任何东西，之后照常调用 `approve()` 或去问人：

```python
async for event in handle:
    if isinstance(event, events.ApprovalRequired):
        if await event.review() == "allow":
            event.approve()
        else:
            await show_my_card(event)  # approve() / reject() / suspend()
```

处理器拿到的是这个 run 自己的上下文，以及一份不带通道的请求副本：在副本上调用 `approve()`、`reject()`
或 `suspend()` 会报错。只有明确的批准才是 `"allow"`——`True`、`"allow"`，或表示批准的 `Approval`；
拒绝、`"ask"`、非法值、异常、没有处理器，一律是 `"ask"`。审核过的请求不会再交给处理器：没人结算时按默认规则拒绝。
审核员只做判定、不要有副作用，调用外部服务时自设超时；`lovia web` 对 `async def` 审核员最多等 10 秒，
之后照样发卡片（见[审批](web-ui.md#审批)）。

“记住批准”（“本对话中总是允许 `git push`”）是消费者的事，以 `request.scopes` 为键；
程序化版本就是五行 `approval_handler`：

```python
granted: set[str] = set()


def remember(request: events.ApprovalRequired, ctx) -> str:
    covered = request.scopes and set(request.scopes) <= granted
    return "allow" if covered else "ask"


agent = Agent(..., approval_handler=remember)
# 用户批准并勾选“总是”时：granted.update(request.scopes)
```

权限在预检阶段判定，每次模型请求判一次（重试不重判），并保持请求顺序。谓词或 handler
抛异常时会拒绝调用。非流式 `Runner.run()` 无法消费事件，必须设置 `approval_handler`，
否则 `ask` 的调用会被拒绝。审批决定不会持久化，因此恢复未完成的调用时会再次询问。

### 稍后再答

现在没人能回答时（定时运行、等用户回复的机器人），可以把请求暂停，而不是让运行一直挂着：
`event.suspend(reason)`、`handle.approvals.suspend(call_id)`，或在 `approval_handler` 里调用
`request.suspend()`。已经在跑的调用会先跑完并存档，然后运行抛出 `RunSuspended`（事件流以
`RunFailed` 结束，和预算用尽一样）。被暂停的调用不写结果，所以配置了 checkpointer 时运行处于
`interrupted`，用同一个 `run_id` 续跑会重新判定这个调用；仍然需要审批时，再回答（同一个 call id 的
`ApprovalRequired` 会再来一次，记录审批的 Hook 要按一次算）：

```python
from lovia import Approval, CheckpointOptions, Runner, RunSuspended

answers: dict[str, Approval] = {}  # 你自己的存储


def handler(request, ctx):
    if (answer := answers.pop(request.call.id, None)) is not None:
        return answer
    request.suspend("等用户回复")


agent = agent.clone(approval_handler=handler)
checkpoint = CheckpointOptions(checkpointer, run_id)
try:
    result = await Runner.run(agent, text, checkpoint=checkpoint)
except RunSuspended as suspended:
    await ask_the_user(suspended.call)  # 这次处理到此结束

# 之后用户回答了：
answers[call_id] = Approval(True)
result = await Runner.run(agent, text, checkpoint=checkpoint)  # 续跑
```

续跑时重新判定：期间权限变成 `allow` 的调用直接执行，变成 `deny` 的被拒绝。

工具也可以用同样的方式把自己的回答延后：`raise RunSuspended("等 CI 跑完")` 让运行停在这个调用上
（不重试，也不写结果），续跑时再执行一次这个工具。`ask_human` 就是通过 `HumanChannel.suspend`
这样做的。子运行的暂停（agent-as-tool 的审批）仍算作那个工具的错误。

## 工具策略

!!! note "实验性"

    `policies=` 可能在任何版本中变化。

如果要围绕**单次尝试**组合横切行为，如缓存、脱敏、限流、自定义鉴权，可以使用
策略 callable，而不是手写包装函数：

```python
async def cache_policy(invoke, args, ctx):
    key = ("search_docs", tuple(sorted(args.items())))
    if key in cache:
        return cache[key]
    result = await invoke(args, ctx)
    cache[key] = result
    return result


@tool(policies=[cache_policy])
async def search_docs(query: str) -> list[str]: ...
```

策略接收 `(invoke, args, ctx)`：链中的下一个可调用对象、**原始**（尚未校验的）
参数、本次运行上下文。它可以修改参数、短路、内部循环或转换结果。多个 policy 按列表
顺序组合（第一个在最外层）；框架重试和 timeout 包住**整条**链，所以每个 policy 每次
只看到一次尝试。参数校验发生在最内层、函数边界；需要转换后值的 policy 要自己校验。

如果门禁需要的是**人的决策**，而不是代码逻辑，请使用
[`permission` 流程](#工具审批)。

## 程序化构建工具

`@tool` 是 `Tool` dataclass 的便利封装。`Tool` 包含 `name`、`description`、
`parameters`、`invoke`，以及上面提到的 policy 字段。工具需要携带配置时，可以写一个
工厂函数直接返回 `Tool`；内置的 `web_search(impl)`、`web_fetch(impl)` 和
`ask_human(channel)` 都采用这种方式。如果还要附带提示词或生命周期，请用
[插件](plugins.md)打包。

## 使用建议

- **每个 agent 的工具名必须唯一**，不管来源是 agent 工具、插件还是工作区。
  冲突会在运行开始时抛 `UserError`。MCP 服务器给工具加前缀正是为了避免这个问题。
- **被取消的同步工具仍会继续执行。** 取消操作无法中断工作线程；即使运行已经结束，调用产生的副作用
  仍可能发生。长耗时或有副作用的工具尽量写成 `async def`。
- **policy 看到的是原始参数。** 默认值还没应用，类型也还没转换；在这一层请把 `args`
  当成不可信模型输出。
- **截断上限按渲染结果的字符数计算。** 200k 字符约等于 50k tokens。如果你的工具确实
  会合法返回更多内容，请提高上限或把载荷持久化到别处；直接丢掉中间内容更糟。

## 延伸阅读

- [内置工具](built-in-tools.md)：HTTP、搜索、时间
- [流式输出](streaming.md#工具与审批)：审批事件
- [插件](plugins.md)：把工具和 instructions、生命周期一起打包
- 示例：[`02_tools.py`](../../examples/02_tools.py)
