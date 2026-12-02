# 多 Agent

lovia 提供 Handoff、Agent-as-tool 和 Subagents 三种组合方式，不引入编排 DSL。

## 按任务选择方式

| 你的任务 | 使用 | 目标 Agent 看到什么 | 结果如何返回 |
| --- | --- | --- | --- |
| 让专家接手后续对话 | Handoff | 完整对话历史 | 专家在同一次 Run 中继续回答 |
| 主 Agent 需要先拿到子任务结果 | Agent-as-tool | 本次委派的提示词 | 作为 Tool 结果返回 |
| 独立任务可以在后台完成 | Subagents | 本次委派的提示词 | 稍后送回父对话，也可主动等待 |

## Handoff

```python
from lovia import Agent, Runner

billing = Agent(name="billing", instructions="处理账单问题。", model="<model>")
support = Agent(name="support", instructions="处理技术问题。", model="<model>")

triage = Agent(
    name="triage",
    instructions="把用户转给合适的专家。",
    model="<model>",
    handoffs=[billing, support],
)

result = await Runner.run(triage, "我被重复扣款了。")
print(result.final_agent.name)   # "billing"
```

`handoffs` 中的每个条目都会注册为 `transfer_to_<name>` 工具。工具名会被规范成
Provider 接受的格式：仅使用 ASCII，最长 64 个字符，必要时附加稳定的摘要后缀。
模型调用这个工具后，运行循环会切换到目标 Agent 并继续。

**目标 Agent 可以看到哪些内容。** Handoff 会把对话历史一并移交，包括此前的消息、
工具调用和工具结果。只有开头的系统提示会按目标 Agent 重新生成，其中包含它自己的
instructions、Workspace、插件和结构化输出约束。运行级 `extra_instructions` 也会
重新应用到 Handoff 到达的每个 Agent。

**还会改变什么。** 系统会重新解析目标 Agent 的 Provider、工具、插件和 Workspace，
并执行各插件的 `setup()`；同时触发 `HandoffOccurred` 事件，交给移交双方的 hooks。
运行本身则保持不变：`max_turns`、预算、取消令牌、Mailbox、Session、Checkpoint，
以及初始 Agent 配置的重试策略和上下文策略都会沿用。

### 自定义 Handoff

需要自定义移交工具时，可以用 `Handoff` 包装目标 Agent：

```python
from lovia import Agent, Handoff

triage = Agent(
    name="triage",
    model="<model>",
    handoffs=[
        Handoff(
            target=billing,
            description="账单：退款、重复扣款、发票、支付方式。",
            on_handoff=lambda args, ctx: audit_log(ctx.session_id, args.get("reason")),
        ),
        support,   # 也可以直接传入 Agent
    ],
)
```

| 字段 | 默认值 | 用途 |
| --- | --- | --- |
| `target` | 必填 | 要转交给哪个 Agent |
| `name` | `transfer_to_<slug>` | 覆盖工具名 |
| `description` | 通用移交说明 | **路由依据**。父 Agent 需要在相似专家间选择时，应写清目标专长 |
| `on_handoff` | `None` | Handoff 发生时调用的同步或异步回调 `(args, ctx)`；`args` 包含模型可选填的 `reason` |

默认 `description` 只有 Agent 名称，信息很少。需要可靠路由时，应明确填写目标 Agent
擅长处理的问题。

### Handoff 语义

- **只执行第一个 Handoff。** Handoff 工具始终作为[屏障](tools.md#并发执行与屏障)执行，
  不会与其他工具调用并发；同一轮里的第二个 Handoff 会在触发 `on_handoff` 之前
  被拒绝。
- **切换发生在当前轮次结束时。** 系统会先处理本轮剩余的工具结果，下一次模型调用
  才交给目标 Agent。
- **Handoff 后仍可恢复。** [Checkpoint](sessions-and-checkpoints.md) 会按名称记录
  当前 Agent；恢复时会从入口 Agent 的 Handoff 关系中找到它并继续运行。
- **Handoff 不会创建嵌套运行。** 无论连续移交多少次，始终只有一个 Run、
  一份 Transcript 和一套预算。

## Agent-as-tool

这是委派，不是移交：子 Agent 在独立的运行循环中处理任务，只能看到交给它的提示词，
无法访问父 Agent 的对话历史。完成后，结果会作为工具结果返回。

```python
summarizer = Agent(
    name="summarizer",
    instructions="用五个要点总结文本。",
    model="<model>",
)

manager = Agent(
    name="manager",
    instructions="需要总结时，把任务委派出去。",
    model="<model>",
    tools=[summarizer.as_tool(description="总结一段文本。")],
)
```

`agent.as_tool(*, name=None, description=None, max_turns=200, budget=None,
retry=None, context_policy=None)`：

- 工具默认名为 `ask_<slug>`，只接受一个由模型填写的参数 `input`，也就是交给子 Agent
  的提示词。`max_turns` 等执行策略由应用代码固定，不会暴露给模型。子 Agent 有自己的
  运行循环，因此尤其建议明确限制 `max_turns`。
- `budget` 每次调用都会复制一份，所以限制作用于每个子运行，而不是跨调用累计。
- 子运行会**继承**父运行的 `deps`、`cancel_token`（一次取消停止整棵树）和
  Tracer（子 Span 会加入同一条 Trace）；Token 用量会计入父运行的 `usage`。
- 子运行拥有**独立的 Mailbox**，不会与父运行共用。Mailbox 中的消息一经读取就会被消费，
  而且每条注入消息只应属于一段对话。
- 子运行耗尽预算时，父 Agent 会收到一个工具错误结果并决定如何处理。这属于可恢复的
  委派失败，不会直接结束父运行，详见[错误语义](tools.md#错误语义)。

## 后台子 Agent

Agent-as-tool 会让父 Agent 等待；`Subagents` 则把任务放到后台。
`spawn_subagent` 启动任务后立即返回任务 ID，子 Agent 在同一事件循环中并发执行，
父 Agent 可以继续工作。任务完成后，报告会在轮次边界作为用户侧消息进入对话，
不会变成属于较早一轮的工具结果。

```python
from lovia import Agent, Runner, Subagents

researcher = Agent(name="researcher", instructions="调研并输出报告。",
                   model="<model>", tools=[...])

agent = Agent(
    name="assistant",
    model="<model>",
    plugins=[Subagents([researcher])],   # 或用 Subagents() 克隆当前 Agent
                                         # （不包含 plugins 和 handoffs）
)
result = await Runner.run(agent, "调研 X 和 Y，然后对比总结。")
```

父 Agent 会获得四个工具；系统提示还会在每轮注明后台任务的当前状态：

- `spawn_subagent(prompt, agent=..., context=..., model=...)`：用一段无需依赖父对话的完整提示词启动子 Agent；
  子 Agent 看不到父对话。正在运行的任务达到 `max_concurrent` 后，新任务会被拒绝。
  设了 `allow_fork=True` 时，模型也可以传 `context="fork"`；设了 `models` 时，还可以给子 Agent 选模型（见下文）。
- `wait_subagents(ids=None, timeout_seconds=60)`：等待指定任务完成或超时，并收取
  已完成任务的报告。如果报告已经自动进入消息队列、但还没有被模型读取，它会从
  队列中撤回并直接返回，因此同一份报告不会出现两次。
- `send_to_subagent(id, message)`：给运行中的子 Agent 发消息——在其下一个回合开始时
  作为用户消息注入（补一条遗漏的约束、收窄范围），无需重启任务。子 Agent 没读到就完成或失败了，
  它的报告会说明并引用这条消息。每次 spawn 都有自己的
  [steering 邮箱](cancellation.md#在运行中追加指令)；`run_child` 覆盖实现会通过 `ChildSpec.mailbox` 拿到它，
  并必须把它接入实际运行子 Agent 的方式，子 Agent 没读到的留在里面。
  发给**已结束**的子 Agent 时，这条消息会让它接着做：同一个任务 id 再跑一段，带着之前做过、读过的
  全部内容，跑完照常送来新的报告（也计入 `max_concurrent`）。进程内运行时，子 Agent 的对话只在持有它的
  那个 Run 里保留；`run_child` 覆盖实现收到的是 `ChildSpec(continues=True)`，带着任务的 `spawn_id`，
  `prompt` 就是这条消息——Web 应用会在任务自己的对话里接着跑。之前的 Run 派出的任务，按子 Agent 的
  `Agent.name` 在发问的 Agent 的目录里找回；会互相 handoff 的 Agent，给它们的子 Agent 起不同的名字。
- `cancel_subagent(id)`：请求子 Agent 停止；被取消的任务不会产生报告。

`Subagents(agents=(), deliver=None, max_concurrent=4, max_turns=None,
budget=None, max_result_chars=16_000, instructions=None, allow_fork=False,
models=())`：

- `instructions=None` 按生命周期模式（见下文）加上内置提示：独立且有分量的工作、能并行的几路、
  需要独立视角的核对，交给子 Agent；几次工具调用或一次知道去哪查的查找就能完成的、和正在改的东西
  紧密相关的、需要和用户来回沟通的，自己做——拿不准就自己做。任务说明该写什么（目标、怎样算完成、
  哪些别碰、最终报告要包含什么）写在 `prompt` 参数的说明里。传 `""` 不加这段提示，其他字符串则替换它。
- 使用内置 runner 时，子运行继承父运行的 `deps` 和 Tracer，Token 用量也计入父运行的
  `usage`，这一点与 `as_tool` 相同。每个子 Agent 使用独立的取消令牌；
  `budget` 则在每次启动任务时复制一份。替换了 `run_child` 时，子运行的 deps 由替换实现自己决定（见下文）。
- `max_turns` 和 `budget` 是子运行的限制。保持 `None` 表示继承：在进程内是 runner
  的默认轮数上限（`200`），没有预算；在 Web 服务里是服务的 `max_turns` 和 `budget`。
  显式设置的值在两处都优先，对 Web 任务的每一段运行都生效（审批后的恢复、在任务对话里发的消息）。
  `run_child` 替换实现从 `ChildSpec.max_turns` / `ChildSpec.budget` 拿到它们，`None`
  表示用它自己的默认值。
- **`deliver` 决定任务是否能脱离当前 Run。** 默认不传 `deliver`：报告进入
  当前 Run 的消息队列；Run 结束时，尚未完成的任务会被取消。内置提示会要求模型
  在结束前等待这些任务，或明确取消它们；插件自带的一个[输出护栏](guardrails.md#把-run-送回去)
  负责兜底：子任务还在运行、或有报告还没被读到时给出的答案会被送回去（最多两次，而且只在 Run 还有 Turn 可用时；之后放行；
  执意收尾的模型仍会丢掉那部分工作，和以前一样）。这只管本来会正常完成的 Run；被挂起或中断的
  Run 仍会清理它的子任务。传入 `deliver` 回调后，报告全部交给
  回调处理，子 Agent 也可以在父 Run 结束后继续运行。这种方式主要供 Web 服务等
  托管场景使用，详见 [Web UI](web-ui.md#后台子-agent)。这种模式的内置提示告诉模型：子任务还在跑时
  可以结束回复——没有别的事可做时就结束，并说明启动了什么；只有本次回复的后续步骤需要结果时才调用
  `wait_subagents`。同一会话（`session_id`）里、
  用同一个 `Subagents` 实例的后续 Run，能看到前面的 Run 派出、仍在运行的子 Agent：状态提醒会列出它们，
  `send_to_subagent`、`cancel_subagent`、`wait_subagents` 对它们同样有效，
  `max_concurrent` 也按整个会话计数。此时如果用的是内置 runner，
  父 Run 结束后，子运行仍在使用父运行的同一个 `deps` 对象。所以不要在 deps 里放随运行
  结束就关闭的资源（比如数据库会话、请求级的客户端），或者在 `run_child` 替换实现里
  为子运行单独构造 deps。
- 默认模式下，子 Agent 无人值守运行。没有人处理的工具审批会被**自动拒绝**，
  因此应只给它配置无需人工审批的工具。在 Web UI 中，后台任务是可查看的独立会话，
  可以直接处理其中的审批。
- `Subagents()` 未指定 `agents` 时，会以当前 Agent 为模板，但移除 `plugins`
  和 `handoffs`。这样既不会递归派生，也不会共享插件状态；模型、指令、工具和
  Workspace 保持不变。
- `allow_fork=True` 让模型在每次 spawn 时可以选第二种子 Agent：`context="fork"` 让当前 Agent
  自己从父对话出发，记录截止到发出这次 spawn 的那一轮之前，再接上任务说明。适合依赖父对话
  已有结论的工作，或从同一起点并行分出的几路；`"fresh"`（默认）仍是白纸子 Agent。fork 保留父
  Agent 的工具、插件、`extra_instructions` 和上下文策略，所以第一个请求通常还能读到 provider
  的缓存；一条工具护栏拒绝它调用本插件的四个工具和所有 handoff，fork 因此只有一层。它不能和
  `agent` 一起用。fork 仍要读整段对话，所以 `context` 参数的说明告诉模型：几段背景就够时，
  用白纸并把背景写进任务说明。
- `models=["vendor:model", ...]` 让模型在每次 spawn 时从这个列表里给子 Agent 选一个模型：
  `spawn_subagent` 多一个参数 `model`，在 schema 里是这个列表的枚举（不在列表里的值不会派出任务，
  回复里列出可选的）。它对每一种子 Agent 都成立：白纸的自克隆、目录里的 `agent`、fork；子 Agent
  就是换到这个模型上的克隆。换了模型的 fork 仍是同一个 Agent、同一条护栏，但第一个请求要按全价
  重读整段对话，参数说明里会告诉模型这一点。后续消息留在同一个模型上，之前的 Run 派出的任务也是
  （从那次 spawn 调用的参数读回，只要这个模型还在列表里）。留空就没有 `model` 参数。也可以传一个
  名字 → 说明的映射（`models={"vendor:big": "慢，适合难的推理", "vendor:small": "快而便宜"}`）：
  可选的名字和顺序不变，带说明的模型在参数说明下面各占一行（说明里的换行折成空格，空说明不列）。上下文策略
  写死了 `context_window` 时，不要往列表里放窗口更小的模型：fork 沿用父运行的策略。
- `run_child` 是面向服务层的高级扩展点，用来接管子 Agent 的执行过程。它接收
  `ChildSpec` 并返回子运行的 `RunResult`；Web 层借此把任务交给自己的运行管理器。
  启动子运行时传 `user(spec.prompt, origin="agent")`：这段提示是父模型写的，直接传字符串会被记成
  [用户的输入](cancellation.md#输入是谁产生的)。
  应将它与 `deliver` 配套设置。若只替换 `run_child`，当前 Run 结束时，
  `Subagents` 无法取消由外部管理的任务。`ChildSpec.spawn_id` 全局唯一（`id` 即 `t1` 只在一个 session 内唯一：编号会在这个 session 的各次 Run 之间接着往下排），
  也写在 `spawn_subagent` 的结果里，UI 可以据此从这次调用找到它保存的子任务。`ChildSpec` 有意不带 deps：一个可能比父运行
  活得更久、或者在另一个进程里运行的子任务，需要自己的 deps。由替换实现来构造，就像
  Web 层通过 [`create_app(run_deps=...)`](web-server.md#运行依赖) 所做的那样，此时 trigger 的
  `source` 是 `"subagent:<session>"`（fork 的是 `"subagent:<session>:fork"`，它的任务对话从
  `ChildSpec.seed` 开始）。`ChildSpec.context` 说明这个任务是不是 fork，每一段都带；
  fork 的第一段还带 `ChildSpec.seed`：父对话（`entries`，作为一个 session segment 写入，
  `meta` 里放 `context_state`）、`extra_instructions` 和 `context_policy`，替换实现要把它们交给子运行。
  设了替换实现又打开 `allow_fork`，就是承诺它会这样做。
  `ChildSpec.model` 是这次 spawn 选的模型，每一段都带（没选就是 `None`）；`spec.agent` 已经在这个模型上，
  自己保存任务的替换实现按自己的方式落实它（Web 应用：记成任务对话的模型）。

## 组合更复杂的流程

链式调用、路由、并行处理、编排者—执行者和评估循环等更复杂的流程，都不需要额外的
框架抽象：在 `Runner.run` 外层用普通 Python 组合即可。
[`examples/workflows/`](../../examples/workflows/) 目录用一页代码实现了 Anthropic
*Building effective agents* 里的每个模式。

## 使用建议

- **为 Handoff 目标写清 `description`。** 如果两个专家都使用默认说明，路由 Agent
  几乎无法区分它们。遇到错误路由时，应先检查提示词和说明，再排查框架行为。
- **运行级 `output_type` 覆盖跟随 Run，而不是 Agent。**
  `Runner.run(..., output_type=...)` 指定的输出类型会应用到 Handoff 到达的每个 Agent。
  未指定时，各 Agent 使用自己的 `output_type`；如果分流 Agent 和专家的类型不同，
  输出约束会在移交后发生变化。
- **非 ASCII 的 Agent 名称会生成带摘要的工具名。**
  `transfer_to_agent_a1b2c3d4` 可以正常路由，但日志不易阅读。需要可读名称时，
  请设置 `Handoff(name=...)` 或 `as_tool(name=...)`。
- **Agent-as-tool 嵌套越深，成本越高。** 用量会逐层向上汇总，因此
  `result.usage` 表示整棵调用树的总用量；根 Run 的预算应按这个总量设置。

## 延伸阅读

- [工具](tools.md)：三种机制如何通过普通工具工作
- [Session 与 Checkpoint](sessions-and-checkpoints.md)：Handoff 后恢复运行
- 示例：[`07_handoff.py`](../../examples/07_handoff.py)，
  [`08_agent_as_tool.py`](../../examples/08_agent_as_tool.py)，
  [`30_subagents.py`](../../examples/30_subagents.py)，
  [`workflows/`](../../examples/workflows/)
