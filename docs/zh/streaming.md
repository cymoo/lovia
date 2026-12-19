# 流式输出

需要边运行边更新界面时，使用 `Runner.stream()`。文本增量、工具调用、审批和终止状态都会
成为类型化事件；[钩子](observability.md)也复用同一套事件类型。

| 需求 | 入口 |
| --- | --- |
| 只关心最终结果 | `await Runner.run(...)` |
| 向用户实时展示文本、Tool 和审批状态 | `Runner.stream(...)` |
| 不消费流，但要记录或响应事件 | `AgentHooks` |

```python
from lovia import Runner, events

handle = Runner.stream(agent, "用一段话解释上下文窗口。")

async for ev in handle:
    match ev:
        case events.TextDelta(delta=d):
            print(d, end="", flush=True)
        case events.ToolCallStarted(call=c):
            print(f"\n[{c.name}...]", end="")
        case events.RunFailed(error=e):
            print(f"\n运行失败：{e}")

result = await handle.result()
```

事件是 `lovia.events` 中的普通数据类，可以使用 `isinstance` 或 `match` 进行筛选。
如果你想订阅一整个类别，每个事件都派生自六个基类之一：
`RunEvent`、`TurnEvent`（`agent`、`turn`）、`DeltaEvent`（`delta`）、`InputEvent`、
`ToolEvent`（`call`）和 `ContextEvent`。括号里是基类自带的字段，所以任何 `ToolEvent`
上都有 `ev.call`。基类表示事件关于什么，而不是结果如何：`ToolCallFailed` 是 `ToolEvent`，
`ModelCallRetrying` 是 `TurnEvent`，`RunFailed` 是 `RunEvent`。

## 事件流约定

下面三个保证决定了消费者应该怎么写：

1. **迭代不会因为运行失败而抛异常。** 每个流都会以且仅以一个终止事件结束：
   `RunCompleted` 或 `RunFailed`，然后停止。错误只会在 `await handle.result()`
   时变成异常。（任务取消和其他 `BaseException` 仍会传播。）
2. **Delta 在 `ModelCallCompleted` 之前都是临时的。** provider 中途失败后，runner
   可能丢弃已流出的部分输出并重启本轮；见下面的 `OutputDiscarded`。回复到一半被停止的运行
   直接到 `RunFailed`：已流出的内容不在 transcript 里，是否继续显示由你决定。
3. **同一轮里的工具事件会交错。** 工具默认并发执行，所以请用 `ev.call.id` 关联事件，
   不要靠相邻位置判断。

## 事件清单

### 运行与轮次生命周期

| 事件 | 字段 | 何时出现 |
| --- | --- | --- |
| `RunStarted` | `agent` | 第一轮之前，出现一次；运行在准备阶段就失败时没有 |
| `TurnStarted` | `agent`, `turn` | 每轮，在模型调用前。从一轮中间恢复的运行会再次开始这一轮，但不再调用模型 |
| `TurnEnded` | `agent`, `turn` | 每个完整走完的轮次，在工具完成后；被打断的轮次直接到 `RunFailed` |
| `RunCompleted` | `result` | 终止事件：运行成功 |
| `RunFailed` | `error` | 终止事件：运行结束但没有结果 |

`RunFailed` 不一定是出错，看 `error` 就知道是哪种：

```python
from lovia.exceptions import RunCancelled, RunSuspended

match ev:
    case events.RunFailed(error=RunCancelled()):
        print("已停止")
    case events.RunFailed(error=RunSuspended() as e):
        print("等待答复：", e.call)  # 有了答复再恢复运行
    case events.RunFailed(error=e):
        print("失败：", e)
```

### 模型输出

| 事件 | 字段 | 何时出现 |
| --- | --- | --- |
| `TextDelta` | `delta` | assistant 文本片段 |
| `ReasoningDelta` | `delta` | reasoning/思考片段，仅限会暴露它的 provider；适合折叠显示或弱化显示，不要依赖它做行为判断 |
| `ModelCallStarted` | `agent`, `turn`, `provider`, `entries`, `tools`, `settings`, `response_format`, `injected` | 一次模型调用即将发出：[它发出的内容](observability.md#模型收到了什么) |
| `OutputDiscarded` | `agent`, `turn` | 本轮已流出的 delta 作废；清掉你渲染的内容，之后会有一条新的流 |
| `ModelCallRetrying` | `agent`, `turn`, `error`, `attempt`, `max_attempts`, `delay` | 模型调用遇到暂时性错误；按[重试策略](retries.md)，`delay` 秒后进行第 `attempt + 1` 次尝试 |
| `ModelCallCompleted` | `agent`, `turn`, `entries`, `usage`, `context_window`, `finish_reason` | 模型调用成功，回复已完整组装：包含它产生的新 `TranscriptEntry`、这次模型调用的 `Usage`（`input_tokens` 即它发出的提示长度）、上下文策略为它做预算所依据的窗口（未知时为 `None`），以及 provider 结束这次调用的原因（`"length"`：在 `max_tokens` 处截断；provider 没说时为 `None`） |
| `InputInjected` | `content`, `turn`, `origin`, `token` | 一条输入作为用户消息加入运行：轮次开头的 [mailbox](cancellation.md#在运行中追加指令) 消息，或运行自己把回答退回重写的提示（`origin="runtime"`，没有 `token`），后者在该轮结束前发出。`origin` 是[谁产生的](cancellation.md#输入是谁产生的)，`token` 是 `push` 返回的那个 |
| `InputRejected` | `token`, `origin`, `reason`, `turn` | [输入护栏](guardrails.md)拒绝了一条 mailbox 消息：消息被丢弃，Run 继续。不带内容，`token` 说明是哪一条 |

当 runner 通过重试从 provider 的中途流式错误中恢复时，会触发
`OutputDiscarded`
（见 [`RetryPolicy.restart_on_partial`](retries.md)）。持久化
transcript 不受影响；它只由已完成轮次组装出来。

### 工具与审批

| 事件 | 字段 | 何时出现 |
| --- | --- | --- |
| `ToolCallStarted` | `call` | 工具真正执行前 |
| `ToolCallProgress` | `call`, `message`, `progress`, `total` | 运行中的调用[报告了进度](tools.md#报告进度)；取代它的上一条 |
| `ToolCallCompleted` | `call`, `result`, `is_error`, `output`, `interrupted` | 调用结束 |
| `ToolCallFailed` | `call`, `error` | 某个调用范围内的非终止错误（运行继续） |
| `ApprovalRequired` | `call`, `reason`, `scopes`, `.approve()` / `.reject()` / `.suspend()`, `.review()`（agent 的 `approval_handler` 给出的[建议](tools.md#工具审批)）, `.recheck()` | 一个带门禁的工具正在等待决策 |

UI 最容易写错的地方：

- 调用可能在执行前被拒绝：未知工具、参数格式不对、审批被拒。这时会发出
  `ToolCallCompleted(is_error=True)`，但**不会**先发 `ToolCallStarted`。不要假设成对出现。
- `ToolCallCompleted.result` 是原始返回值，方便类型感知的消费者使用；`.output` 是模型
  实际收到的渲染字符串。
- 完成事件按**完成顺序**到达，不按请求顺序。
- `ToolCallCompleted(interrupted=True)` 是 [`Mailbox.interrupt`](cancellation.md#在运行中追加指令)
  提前结束这批调用时，Run 自己写的错误结果：调用跑到一半被切断（结果未知），或根本没开始；
  `.output` 说明是哪种。
- `ToolCallProgress` 是状态而不是增量：每个调用只显示最新一条，并在该调用的
  `ToolCallCompleted` 时丢掉（之后不会再来）。每个调用每秒最多四条；从不存储。
- `ToolCallFailed` 携带异常，供观测使用；模型看到的是配套的
  `ToolCallCompleted(is_error=True)` 字符串。终止运行的失败是 `RunFailed`，不是
  `ToolCallFailed`。
- 处理 `ApprovalRequired` 时，可以在循环继续交还控制权给 runner 前调用
  `ev.approve()` 或 `ev.reject()`；也可以稍后通过 `handle.approvals` 处理。
  当本轮需要答案而请求仍未处理时，默认会**拒绝**，所以没处理审批的 UI 不会卡住运行。
  同一轮里其他调用会在事件流停在审批事件处时继续执行。完整流程见[工具审批](tools.md#工具审批)。

### 上下文

| 事件 | 字段 | 何时出现 |
| --- | --- | --- |
| `ContextCompacting` | `active` | [上下文策略](context.md)宣布了耗时工作（摘要调用）且仍在进行（`True`），随后完成或失败（`False`） |
| `ContextCompacted` | `notice` | [上下文策略](context.md)为本轮生成了压缩后的 view；紧接着的 `ModelCallStarted.entries` 就是它 |

`ContextCompacting` 总是成对出现，并在 `ContextCompacted` 或终止事件之前关闭，UI 可以据此显示
“正在压缩”，而不是看起来卡住。很快完成的压缩两个都不发。

`ContextCompacted.notice` 是 JSON-safe 的 `CompactionNotice`（原因、是否 reactive、
压缩前后 token、策略生成的 `detail` 行、可选 summary、`position`：本次运行在它之前已有的条目数，
以及 `usage`：策略自己调模型（摘要）为它花掉的用量，已计入运行总用量；没有调模型时为 `None`）。
Web UI 重新加载已完成 session 时，在同一位置回放的也是同一个对象。

## 常见模式

**渐进文本 + 工具状态**：快速开始里的循环就是这个模式。并发工具 spinner 要用
`call.id` 维护 map。

**审批 UI**：遇到 `ApprovalRequired` 时暂停，展示 `ev.call.name` 和
`ev.call.arguments`，然后调用 `ev.approve()` / `ev.reject()`：

```python
async for ev in handle:
    if isinstance(ev, events.ApprovalRequired):
        ok = await confirm_dialog(ev.call.name, ev.call.arguments)
        ev.approve() if ok else ev.reject()
```

**服务端分发**：把事件转发给自己的消息总线或 SSE 编码器。内置
[HTTP API](http-api.md) 正是这样做的；`lovia/web/sse.py` 是一个可用的转换参考。

**没有 UI 时的可观测性**：即使无人读取事件流，同一套事件也会传递给
[钩子](observability.md)。采集指标时更推荐使用钩子，让观测逻辑不依赖事件流的消费者。

## 使用建议

- **一个 handle 只能迭代一次。** 第二个 `async for` 会抛 `RuntimeError`；如果多个
  消费者都需要事件，请在下游自行分发。
- **放弃的 stream 不是已完成运行。** 中途 `break` 会停止驱动运行；之后
  `handle.result()` 会报告被放弃，而不是返回结果。需要结果时，请迭代到终止事件，
  或直接 `await handle`。想让 run 当场停下（连同正在跑的工具），请在读取事件的那个 task
  里关闭迭代器（`async with contextlib.aclosing(aiter(handle)) as stream:`）；直接
  `break` 的话，run 要等 handle 被回收才关闭。带 checkpoint 的 run 在第一个回合开始后
  这样关闭，会存为 interrupted，用同一个 `run_id` 再调用一次就能接着跑。
- **在 `ModelCallCompleted` 前把 delta 当临时内容渲染。** 一次 `OutputDiscarded`
  就能让处理不严谨的 UI 把同一段话显示两遍。

## 延伸阅读

- [运行 agent](running.md)：handle 和 result 的用法
- [工具审批](tools.md#工具审批)：处理审批的所有方式
- [可观测性](observability.md)：同一套事件，作为 hooks 使用
- 示例：[`03_streaming.py`](../../examples/03_streaming.py)
