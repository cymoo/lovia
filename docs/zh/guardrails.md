# 护栏

提示词不能替代程序化校验。护栏（guardrail）有否决权：**输入护栏**在每条用户消息进入
Run 之前检查它，**输出护栏**在返回最终答案前检查结果，[**工具护栏**](#工具护栏)在每次工具
调用执行前检查它。

```python
from lovia import Agent


async def no_email_addresses(message, ctx):
    if "@" in message.text:
        return "不允许包含邮箱地址。"


async def must_cite(output, ctx):
    if "source:" not in str(output).lower():
        return "缺少来源引用。"


agent = Agent(
    name="researcher",
    model="<model>",
    input_guardrails=[no_email_addresses],
    output_guardrails=[must_cite],
)
```

| 规则检查什么 | 放在哪里 |
| --- | --- |
| 用户（或别的来源）发给 Agent 的内容 | 输入护栏 |
| 最终答案 | 输出护栏 |
| 对你自己写的 Tool 的调用 | 这个 Tool 自己的 [`permission`](tools.md#工具审批) |
| 对任何 Tool 的调用，包括插件的、MCP server 的 | [工具护栏](#工具护栏) |

## 护栏接口

护栏可以是任意可调用对象，同步和异步均可：

- **输入**：以 `fn(message, ctx)` 调用，每条即将进入 transcript 的用户消息调用一次：Run 的
  开场输入，以及之后 [mailbox](cancellation.md#在运行中追加指令) 送来的每一条。`message` 就是
  这一条消息：`message.text` 是文字，`message.content` 含附件，`message.origin` 说明
  [是谁产生的](cancellation.md#输入是谁产生的)。在它之前已被接受的内容在 `ctx.entries` /
  `ctx.messages` 里。
- **输出**：以 `fn(output, ctx)` 调用，`output` 是运行的最终输出。它在解析/校验后运行，所以如果
  使用类型化 [`output_type`](structured-output.md)，你检查的是校验后的对象，不是原始文本。

两种方式表示拒绝：

- **返回理由**：非空字符串，或用 `True` 表示通用理由。`None`、`False`、`""` 表示通过；
- **抛 `GuardrailTripped("reason")`**。

输出护栏还有第三种回答：**返回 `Continue("反馈")`**，意思是“现在还不行，原因是这个”。Run 不会
结束，而是带着这段反馈回到模型（见[下文](#把-run-送回去)）。

拒绝之后发生什么，取决于被拒的是什么：

| 被拒的 | 结果 |
| --- | --- |
| 开场输入里的一条消息 | Run 在任何模型调用之前结束：`Runner.run` 抛出 `GuardrailTripped`，stream 以携带该错误的 `RunFailed` 结束。不写 Checkpoint |
| mailbox 里的一条消息 | 这条消息被丢弃，Run 继续。stream 里出现 [`InputRejected`](streaming.md#模型输出)，带着这条消息的 token、origin 和你给的理由，不带内容。模型不会被告知 |
| 最终输出 | Run 结束：`GuardrailTripped`，与开场输入相同 |

**被拒的输入不会到达模型**，也不会写进之后的 Run 会读回来的地方：transcript、Checkpoint、
Session 都不会有。这是护栏的承诺。有两件事不在承诺之内：你给的理由是公开的（它出现在错误、
事件和日志里，要不要在里面引用原文由你决定）；发送者自己的界面仍可能显示他发出的内容。

拒绝是边界：不会重试。如果答案应该接着改而不是被拒掉，输出护栏改为返回 `Continue`。

### 把 Run 送回去

```python
from lovia import Agent, Continue


async def tests_pass(output, ctx):
    failed = await run_tests(ctx.workspace)
    if failed:
        return Continue(f"还有 {len(failed)} 个测试失败：\n{failed.summary}")


agent = Agent(name="coder", model="<model>", output_guardrails=[tests_pass])
```

模型认为自己做完了，检查说还没有。`Continue` 把反馈作为 Runner 自己的一条消息写进 transcript
（`origin="runtime"`，界面可以据此把它和用户说的话区分开），Run 再走一个 Turn。它是真实的
记录：resume 和 Session 都会保留它。

- **有上限。** 每次 Run 最多 `Agent.output_continue_limit`（默认 `3`）轮。用完之后仍被送回的答案
  会以 `GuardrailTripped` 中止；`0` 表示一轮也不允许。这些轮次同样消耗 Run 的 `max_turns` 和预算。
- **能继续才要求。** `Continue("…", required=False)` 只在 Run 还能继续时生效；没有轮次或没有 Turn
  可用时，答案直接算通过。适合宁可放行、也不愿由自己让 Run 失败的检查。
- **多个护栏。** 按顺序执行。遇到拒绝立即结束，即使前面已有 `Continue`；否则所有 `Continue` 的
  反馈合成一条消息。
- **它管的是“能不能算完成”，不是显示。** 答案的文字在任何输出护栏看到之前就已经流式发给消费者了。
- **用在调用方做不到的地方。** 脚本里围着 `Runner.run` 写个循环可以达到同样效果。`Continue` 是给
  由 lovia 替你运行的 Agent 用的：子 Agent、Agent-as-tool、定时任务或 web 里的 Run，那里没有地方
  写这个循环。内置的例子：[`Subagents`](multi-agent.md) 的 Agent 想在子任务还在运行时收尾，会被
  送回去。

两种护栏都会收到实时 `ctx`（[`RunContext`](concepts.md#runcontext访问运行状态)），因此可以读取
租户信息（`ctx.deps`）、用量（`ctx.usage`）或运行记录（`ctx.entries`）。护栏按列表顺序运行，
以第一个违规为准。[插件](plugins.md)也可以贡献护栏；它们与 Agent 自身的护栏一起被询问，
中止仍由运行循环负责。

## 工具护栏

Tool 的 [`permission`](tools.md#工具审批) 决定的是**这一个** Tool 能不能执行，适合你自己写的 Tool。
别人写的 Tool 它管不到：插件带来的，或者一个 MCP server 带来的六十个。工具护栏可以：这次 Run 里
每一次工具调用都会问到它。

```python
from lovia import Agent, Verdict

WRITES = {"create_issue", "merge_pull_request", "delete_branch"}


def read_only(call, args, ctx):
    if call.name in WRITES:
        return Verdict("deny", "这个对话是只读的。")


agent = Agent(name="triage", model="<model>", plugins=[github],
              tool_guardrails=[read_only])
```

- **以 `fn(call, args, ctx)` 调用**，同步异步均可：`call.name` 和 `call.id` 说明是哪次调用，
  `args` 是解析后的参数。两者都是这个护栏自己的拷贝，改了也不影响任何东西。
- **回答的方式与 `permission` 相同**：`"deny"`、`"ask"`，或带理由的
  [`Verdict`](tools.md#工具审批)（`ask` 还可以带上授权覆盖的范围）。`None` 表示没意见。注意这里
  返回的字符串是判定而不是理由；要给理由就写 `Verdict("deny", "原因")`。
- **只能收紧。** 所有护栏和 Tool 自己的 `permission` 里，最严的那个生效。`"allow"` 等于没意见：
  Tool 自己要询问的调用，它放行不了。
- **之后走的是 Tool 原有的路径**：`deny` 会作为一条错误结果连同你的理由告诉模型，Run 继续；`ask`
  进入[审批](tools.md#工具审批)流程。
- **在审批之前、Tool 执行之前。** 模型请求一次调用时判定一次，Tool 重试时不会再判。
- **经由另一个工具调用的工具，按它自己来判。** 按需加载的 MCP server 是通过 `call_mcp_tool`
  调用的；护栏被问到的是那次调用指向的工具和它的参数，只问一次。规则按工具的名字写即可，不用管
  它是怎么被调到的。

三点要注意：

- **护栏自己出错，等于拒绝**：抛异常，或者返回的不是一个判定（`bool` 不算：`True` 有人读成
  “允许”，有人读成“询问”）。
- **同一次调用可能被问到不止一次。** 恢复的 Run 会重新判定它挂起时的那次调用；用户改了设置后，
  服务层对等待中的审批做[重新判定](tools.md#工具审批)时也会。同一个 Turn 里排在前面的调用可能还
  在执行。请根据这次调用和当前的状态来回答，不要在护栏里计数或扣配额。
- **只做判定，不做改写**：参数不改，结果也不改。要改变你自己的 Tool 收到或返回的内容，用
  [工具策略](tools.md#工具策略)。

## 常见写法

**只检查人输入的内容**：输入护栏会被问到每一条 user 角色的消息，不论是谁产生的。子 Agent 的
报告、定时任务的指令也是这样进来的。按 origin 决定管不管：

```python
async def no_card_numbers(message, ctx):
    if message.origin == "user" and looks_like_a_card(message.text):
        return "这里不接受银行卡号。"
```

**用专门模型筛查**：guardrail 可以是 async，因此可以调用自己的分类器：

```python
screen = Agent(name="screen", model="<model>", output_type=bool,
               instructions="如果请求在寻求法律建议，回答 true。")

async def no_legal_advice(message, ctx):
    result = await screen.run(message.text)
    if result.output:
        return "我们不能提供法律建议。"
```

**强制 schema 表达不了的输出不变量**：必须有引用、禁用短语、最大长度：

```python
async def short_enough(output, ctx):
    if len(str(output)) > 2_000:
        return "回答超过 2,000 字符限制。"
```

**做到目标达成为止**：也就是编程 CLI 里的 `/goal`。模型每次想收尾时，由一个小模型对照条件
判断答案，没达成就带着缺的东西把 Run 送回去：

```python
from pydantic import BaseModel

from lovia import Agent, Continue
from lovia.workspace import Workspace

GOAL = "tests/ 下的测试全部通过，并且答案里引用了测试输出。"


class Judged(BaseModel):
    met: bool
    missing: str


judge = Agent(name="judge", model="<small model>", output_type=Judged,
              instructions="判断答案是否表明目标已经达成。只认答案里引用出来的证据。")

async def goal_met(output, ctx):
    judged = (await judge.run(f"目标：{GOAL}\n\n答案：\n{output}")).output
    if not judged.met:
        return Continue(f"目标还没有达成：{judged.missing}", required=False)


agent = Agent(name="coder", model="<model>", workspace=Workspace.local("."),
              output_guardrails=[goal_met], output_continue_limit=10)
```

裁判只看答案，别的都看不到，所以想要什么证据就写进条件里（“引用了测试输出”）。条件能靠运行
什么东西来检查时，就直接运行，像[上面](#把-run-送回去)的 `tests_pass` 那样：检查比判断可靠。
`required=False` 让轮次用完时最后的答案算通过，而不是让 Run 失败；想放得更长就调大
`output_continue_limit`，`max_turns` 和预算仍然管着它。裁判的调用是它自己的 Run，花费不算在
coder 的预算里。

**想脱敏而不是拒绝？** 护栏只有通过/失败，不能改写值。脱敏应该放在数据流经的位置：
工具参数/结果用[工具策略](tools.md#工具策略)，输入用你自己的预处理。

## 边界

- **护栏自己出错，等于拒绝。** 输入护栏抛出 `GuardrailTripped` 以外的异常，或返回既不是理由
  也不是 `None` 的值时，消息会被拒绝，理由是一句通用的话；异常原文只记在 debug 日志里，因为
  它可能引用了输入。（停止，即 `RunCancelled`，不算拒绝；先发出的停止优先于之后才返回的判定。）
- **护栏可能被问两次。** 用同一个 `run_id` 重新开始的 Run 会再检查一遍输入。护栏应该回答
  “现在这样行不行”，不要在里面计数或扣配额。
- **历史不会重审。** 输入护栏只看到新消息：system prompt、Session 历史、你自己传入的
  assistant / tool 消息都不看。恢复的 Run 的输入也不看：只有开场输入通过之后才会有快照。
- **排队的消息否决不了已经在等的工作。** 恢复时先完成它挂起时的工具调用，再取 mailbox。随着
  审批卡的回答一起来的消息，是在那张卡对应的工具执行之后才被检查的。
- **子 Agent 的报告还有别的入口。** `wait_subagents` 会把还在排队的报告作为工具结果直接返回，
  输入护栏看不到。
- **输出护栏不会在 [checkpoint 重放](sessions-and-checkpoints.md#run_id-是幂等键)时运行。**
  它们已经在原始完成时运行过；重放直接返回已存结果。但在它们判定期间被**打断**的 Run 不一样：
  答案已经保存，resume 会把同一份答案再交给它们，而不是让模型重新回答。所以输出护栏也可能对
  同一份答案被问两次。
- **输出护栏自己出错，等于拒绝。** 它抛出 `GuardrailTripped` 以外的异常，或返回契约之外的值，
  Run 都会以 `GuardrailTripped` 结束。
- **护栏自己发起的 Agent 运行**（LLM 评审）不计入这次 Run 的用量、预算和超时。优先用真实信号，
  比如测试的退出码；只有模型才能判断的事再交给评审。
- **护栏延迟就是运行延迟。** 输入护栏在模型调用前执行；LLM 筛查护栏会增加一次完整往返。
  把快检查放在列表前面。
- **工具结果和流式文本不在护栏范围内。** 没有护栏能看到 Tool 返回了什么，或流式输出中的答案
  文字：你自己的 Tool 可以用[工具策略](tools.md#工具策略)包一层，流式文本请在消费者里过滤。

## 延伸阅读

- [工具审批](tools.md#工具审批)：每个调用的门禁
- [评测](eval.md)：输出护栏在开发期的对应物
- 示例：[`13_guardrails.py`](../../examples/13_guardrails.py)
