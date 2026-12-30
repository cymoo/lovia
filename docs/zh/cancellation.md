# 取消与运行中引导

运行开始后仍可控制它：`CancelToken` 请求停止，`Mailbox` 在下一个 Turn 开始时加入新的
用户指令。

| 目标 | 通道 | 何时生效 |
| --- | --- | --- |
| 尽快停止当前 Run | `CancelToken` | 模型回复和运行中的 Tool 立即切断；其余在下一个安全点 |
| 补充或修正要求 | `Mailbox` | 下一个 Turn 开始时 |

## 取消

```python
from lovia import Agent, CancelToken, Runner

agent = Agent(name="analyst", model="<model>")
token = CancelToken()
handle = Runner.stream(agent, "执行一项较长的分析。", cancel_token=token)

# 可从事件处理器、请求处理器或另一个协程调用：
token.cancel("用户点击停止")
# 已持有 handle 时等价于：handle.cancel("用户点击停止")
```

Run 抛出 `RunCancelled`，事件流以 `RunFailed` 结束。有三样东西会被立即切断，其他部分在
下一个安全点停下（见下）。

- **正在流式输出的模型回复**，或者还在等的回复：发给 Provider 的请求被关闭，这一轮在 Run 里
  什么都不留，没有写了一半的回答，也没有拼了一半的 Tool 调用。最后的回答也一样。恢复时这次
  调用会重新发起。被切断的调用花掉的（它的输入，和已经生成的输出）不计入 Run 的 `usage`：
  Provider 在回复结束时才报告用量。
- **正在进行的[压缩](context.md)**：写到一半的摘要被丢弃，它的 token 同样不计入用量；之前已写完的
  摘要保留，下次压缩从那里继续。
- **仍在运行的异步 Tool 调用**：它收到 `CancelledError`（shell 命令的整个进程组被杀掉），
  不留结果，恢复时按 `Tool.idempotent` 结算——幂等的 Tool 重跑，其余的得到
  "Interrupted: … outcome is unknown"。如果 Tool 里有一步必须做完，就捕获 `CancelledError`、
  做完这一步、再重新抛出。

即使调用方没有传入 Token，`ctx.cancel_token` 也始终存在，因此 Hook 和 Tool 可以停止自己
所在的 Run。Agent-as-tool 子 Run 会继承父 Token，一次取消可以停止整棵调用树。

取消无法中断同步 Tool 的工作线程：它可能在 Run 结束后继续完成，其副作用仍可能发生。请求
关闭之后 Provider 怎么做也不由它决定，多数会停止生成。自定义 Provider 在等下一块数据的地方
收到 `CancelledError`，和任何任务被取消时一样；让它传出去。

安全点包括：每轮开始、每次模型调用之前、每次 Tool 调用（执行前与结果落地后）以及重试退避期间。**最后的回答**已经读完之后才到的
取消没有后续安全点，Run 会正常完成。

## 在运行中追加指令

用户在 Agent 工作过程中补充要求时，使用 `Mailbox`：

```python
from lovia import Agent, Mailbox, Runner

agent = Agent(name="analyst", model="<model>")
mailbox = Mailbox()
handle = Runner.stream(agent, "分析这些日志。", mailbox=mailbox)

mailbox.push("重点检查 14:00 左右的 5xx 峰值。")
result = await handle
```

Runner 在每个 Turn 开始时逐条取出此刻已排队的消息，并把每条作为普通用户消息持久化；如果
[输入护栏](guardrails.md)拒绝了某一条，这条消息会被丢弃，Run 继续。`push()` 不会打断当前
正在进行的模型请求或 Tool 阶段；要提前结束 Tool 阶段，用下面的 `interrupt`。

| 操作 | 效果 |
| --- | --- |
| `token = mailbox.push(content)` | 把内容排到下一个 Turn；token（字符串）是它的名字 |
| `mailbox.push(content, origin="...")` | 同上，并说明是谁产生的（见下） |
| `mailbox.push(content, token="...")` | 同上，用你自己给的 token：要唯一，这样 push 之前就知道它 |
| `mailbox.remove(token)` | 撤回尚未被取走的内容 |
| `mailbox.interrupt(token)` | 让 Run 不等手上的 Tool，马上读排队的消息 |
| `mailbox.pending()` | 查看队列里的内容，不取走：每项带 `content`、`origin`、`token` |
| `mailbox.drain()` | 取出队列里的全部内容（同样的条目） |
| `ctx.mailbox.push(content)` | 从 Tool 或 Hook 内追加指令 |

`TurnStarted` Hook 紧接在该 Turn 取 mailbox 之前执行，因此 Hook 中 push 的内容会进入同一 Turn；
其他位置 push 的内容进入下一 Turn。每条消息都由一个带着它 token 的事件了结：进入 Run 时是
[`InputInjected`](streaming.md#模型输出)，被护栏拒绝时是 `InputRejected`。

调用方提供的 Mailbox 在 Run 结束后仍可交给下一次 Run；Runner 自动创建的默认 Mailbox 则无法
再次访问。Agent-as-tool 子 Run 会获得自己的 Mailbox。

`interrupt(token)` 点名一条还在排队的消息，请 Run 马上读。Run 像停止时那样结束 Tool 阶段：
正在跑的调用被切断，还没开始的不再执行；但 Run 不结束，而是给这些调用各写一个错误结果，
然后进入下一个 Turn，照常取走所有排队的消息。跑到一半被切断的调用得到
"Interrupted: a new message arrived before this tool returned; its outcome is unknown…"，
没开始的得到 "Not run: …"，这些结果以 `ToolCallCompleted(interrupted=True)` 发出。模型正在写的
回复会先写完，它要调的 Tool 不再执行。被切断的调用可能还在做的事（同步 Tool 的线程、远程进程），
限制和停止时一样。和停止一样，它不切断调用前的关卡：正在等护栏或批准的调用会等到有答复，
然后不执行。批准由谁在等，就该由谁结掉（web 界面会这样做）。

消息已不在队列里，或没有 Run 在读这个 Mailbox 时，它返回 `False`。返回 `True` 表示请求成立，
直到消息被取走或撤回，或 Run 结束。Run 若不再有下一个 Turn 就结束了（最终回答、`return_direct`
Tool、`max_turns`），消息照常留在队列里。

### 输入是谁产生的

user 角色的消息并不都是用户输入的：子 Agent 的报告、定时任务的指令、Runner 自己的输出修复
提示，都以同样的方式到达模型。因此每条输入都带一个 `origin`：

| `origin` | 由谁产生 |
| --- | --- |
| `"user"` | 使用 Agent 的人 |
| `"agent"` | 另一个模型：Agent-as-tool 的提示、子 Agent 的任务、`send_to_subagent` |
| `"subagent"` | 子 Agent 交回的报告 |
| `"scheduler"` | 定时任务的触发（`lovia web`） |
| `"runtime"` | Runner 自己，例如输出修复的提示、回复被截断的提示 |
| `None` | 不知道：有 origin 之前的记录，或调用方自己构造、没有说明的历史 |

没有写 origin 的新输入算作用户的：传给 `Runner.run` 的字符串或普通 `user(...)` 消息，以及
不带参数的 `mailbox.push(content)`。替别人说话的代码要写明：`user(prompt, origin="agent")`、
`mailbox.push(note, origin="my-plugin")`（插件用自己的名字；上面五个是 lovia 的）。
`Message.origin`、`InputEntry.origin` 和 `InputInjected.origin` 都带着它，经过 Session
和 Checkpoint 也不丢。

origin 是给检查、界面和审计用的标签，由提供输入的代码声明。它不改变发给模型的内容，也不会让
内容获得更高的权限。

## 延伸阅读

- [预算与限制](budgets.md)：达到资源上限时自动停止
- [流式输出](streaming.md)：观察取消和注入消息
- 示例：[`14_reliability.py`](../../examples/14_reliability.py)、
  [`16_steering.py`](../../examples/16_steering.py)
