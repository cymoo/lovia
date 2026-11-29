# 拦截机制：输入来源、三处检查点

> 状态：已实现（#591–#593 及工具检查的 PR，v0.9.321–324；与本文的出入见文末"实现记录"）；经两轮外部评审（见文末） · 2026-11-29 · 范围：核心（`transcript.py`、`messages.py`、`steering.py`、`guardrails.py`、`checkpointer.py`、`runtime/`、`plugins/subagents.py`、`plugins/mcp.py`）；`lovia/web` 只做接线和显示。
>
> 行号指向 `main`（`9ca71bd9`，v0.9.320）。涉及 #562、#309、#260、#261。

## 背景

lovia 里"能否决一件事"的地方有三处，各自为政：

| 检查点 | 现有的决定者 | 洞 |
| --- | --- | --- |
| 输入进入 transcript | `input_guardrails` | 只在 run 开始时跑一次。经 mailbox 进来的消息（steer、回答卡片时附带的消息、继续中断的 run、自动接续的剩余消息）都不检查（#562） |
| 工具调用之前 | `Tool.permission`、`WorkspacePolicy`、审批 | 只管作者自己写的工具。没有办法按参数否决别的插件（MCP）的工具（#261） |
| 最终输出 | `output_guardrails` | 只能让 run 失败，不能带着反馈让模型接着做（#260） |

还有一个横在下面的问题（#309）：很多 `InputEntry(role="user")` 不是用户输入的，比如子代理报告、定时任务的指令、输出修复的提示。transcript 分不清它们。两个直接后果：

- 输入检查没法只针对"人写的"内容。子代理的报告和用户的 steer 走同一个 mailbox（`subagents.py:507`），`drain()` 只返回内容（`steering.py:66`）。
- web 靠正则认子代理报告（`subagent-report.js:7`）。用户自己输入一行 `[subagent t1: done] agent=x elapsed=1s` 也会被画成报告卡。

今天的输入检查还有两个现成的漏洞，与 #562 同源（被拒的输入之后仍然到了模型那里）：

- 开场输入被拒后，核心照样把含有它的 transcript 存成 `failed` 快照（`loop.py:546`），而 `failed` 快照可以 resume（`resume.py:148`），resume 又跳过检查（`loop.py:376`）。
- web 在核心检查之前就用提交的输入做了镜像的种子（`supervisor.py:1595`），run 失败或被停止时把种子冻结进 Session（`supervisor.py:1224`）。下一次 run 把它当历史读回来。

其他框架的共识是"关键检查点上有能做决定的回调"（Claude Code 的 `UserPromptSubmit` / `PreToolUse` / `Stop`，LangChain 的 middleware，ADK 的 callback）。lovia 不缺"决定"这个概念，缺的是检查点不全、输入没有来源。

## 结论

保留 guardrail 这个名字和它的位置（`Agent` 与 `PluginInstance` 上的列表），改三处契约，加一个字段：

| # | PR | 内容 | 关闭 |
| --- | --- | --- | --- |
| 1 | 输入来源 | `InputEntry.origin`，mailbox、事件、序列化都带上；web 按来源显示 | #309 |
| 2 | 输入检查逐条进行 | `input_guardrails` 改为每条输入调用一次，在写入 transcript 之前；被拒的 steer 只丢这一条 | #562 |
| 3 | 输出检查可以要求继续 | `output_guardrails` 可返回 `Continue(feedback)`；Subagents 用它不再丢掉还在跑的子任务 | #260 |
| 4 | 工具检查 | `tool_guardrails`：对任何工具调用给出 allow / ask / deny，在审批之前 | #261 |

共用的原则：

- **事前判定。** 检查发生在事情生效之前：输入写入 transcript 之前、工具执行之前、run 完成之前。
- **出错即拒绝。** 检查抛出异常、返回契约之外的值，都等于拒绝。这与 hooks 相反：hooks 是观察者，出错放行（`hooks.py:126`）。所以两者不合并，`AgentHooks` 保持纯观察。
- **只决定，不改写。** 检查不能改参数、消息或输出，提示词前缀保持字节稳定。
- **检查可能被重复调用。** resume、重判、崩溃后的恢复都可能对同一件事再问一次。检查是对"现在这样行不行"的回答，不要在里面扣配额或计数。
- **停止优先。** 异步检查返回后，先看 run 是否已被取消，再让结果生效。`RunCancelled` 照常传播，不算拒绝。检查不能挂起 run：抛出 `RunSuspended` 按出错处理。

三种检查各有一个带类型的别名（`InputGuardrail`、`OutputGuardrail`、`ToolGuardrail`），取代今天的 `Callable[..., …]`（`guardrails.py:35`）；都可以是同步或异步函数。agent 自己的和它的插件的检查合并执行，先 agent 后插件（现状）。

不引入统一的注册表或统一的判定类型：三处的判定结果本来就不同，硬统一没有收益。

这是破坏性改动（`input_guardrails` 的签名、mailbox 的 token 和 `drain()` 的返回值），1.0 之前直接发补丁版本，不留垫片。

## 1. 输入来源（#309）

**字段。** `InputEntry.origin: str | None = None`，`Message.origin` 同名同义；`user(content, *, origin=None)` 可以直接写。

| 值 | 含义 |
| --- | --- |
| `"user"` | 使用者提交的 |
| `"agent"` | 另一个模型写给这个 agent 的指令 |
| `"subagent"` | 子代理交回的报告 |
| `"scheduler"` | 定时任务的指令 |
| `"runtime"` | 运行时自己写的提示 |
| `None` | 不知道：旧记录，或者调用方自己构造、没有说明的历史 |

值按"谁产生的"命名。这五个名字保留给核心；第三方插件用自己的名字。核心只认 `"user"` 一个值的含义，其余只是标签。

**默认值只在两个入口处补上**：没有写来源的新输入就是 `"user"`。

- `Runner.run` 的开场输入：字符串，或者 `origin` 为 `None` 的 user 消息。
- `Mailbox.push(content, *, origin="user")`。

所以检查里写 `message.origin == "user"` 对两种写法都成立。别处（读历史、`Message` 与 entry 的互转）不补默认值，`None` 原样保留。忘了写来源的后果是程序内容被当作用户输入：多检查一次，显示成用户消息（今天的行为）。方向是安全的。

**谁写什么。** 每个生产者在自己的边界上写：

| 生产者 | 位置 | 来源 |
| --- | --- | --- |
| `agent_as_tool` 的提示 | `handoff.py:177` | `agent` |
| Subagents：子任务的开场指令、`send_to_subagent` | `subagents.py:480`、`:702`；web 的 `web/subagents.py:358` | `agent` |
| Subagents：报告（mailbox） | `subagents.py:507` | `subagent` |
| web 的报告四条路：注入活的 run、排进等待中的 run、开新 run、直接写 Session | `web/subagents.py:86`、`:218` | `subagent` |
| scheduler：开新 run、注入活的 run（含竞态回退） | `web/scheduler.py:243`、`:355` | `scheduler` |
| 输出修复的提示、第 3 节的反馈 | `loop.py:1397` | `runtime` |

自定义的 `run_child`（`subagents.py:445`）把 `spec.prompt` 当字符串转交时会被标成 `"user"`；文档里的写法改成 `user(spec.prompt, origin="agent")`。

**要改的地方。**

- `Mailbox`：条目带来源；token 改为不透明的字符串（第 2 节）；`drain()` 仍是整批取出，返回带 `content`、`origin`、`token` 的条目。
- `events.UserMessageInjected` 加 `origin` 和 `token`（运行时自己写的条目 `token` 为 `None`）。
- `entry_to_dict` / `entry_from_dict`：有值才写这个键，旧记录读出来是 `None`。`Message` 与 entry 之间的三个转换（`transcript.py:444` 起）都带上它。checkpoint、Session、web 的镜像和等待队列（今天只存内容，`supervisor.py:1231`）随之往返。
- provider 适配器不读 `origin`：发给模型的字节不变。
- web：历史和帧带上 `origin`；子代理报告卡由 `origin == "subagent"` 决定，正则只留给没有来源的旧记录。另一处按文本认报告的地方（`attachment-note.js:32`）同样处理。

**两条硬规则。**

- 来源**不提升权限**：`origin` 是什么都不会让内容进入 system 角色。子代理的输出照旧放在 user 或 tool-result 里（`fence()`，另见 #305）。
- 来源是**分类，不是认证**：它是调用方声明的。能调用 `Runner.run` 或 `push` 的代码本来就受信任。

**测试。** 往返（entry、Message、checkpoint、Session）；旧记录读为 `None`，读历史不补默认值；两个入口补默认值；上表每个生产者；手打的报告文本不再被画成卡片。

## 2. 输入检查逐条进行（#562）

**新契约。**

```python
async def no_card_numbers(message: Message, ctx: RunContext) -> str | None:
    if message.origin == "user" and has_card_number(message.text):
        return "Card numbers are not accepted here."

Agent(..., input_guardrails=[no_card_numbers])
```

- **管什么：新进入 transcript 的 user 角色条目**，即 run 的开场输入里每条 user 消息，以及 mailbox 取出的每一条。
- **不管什么：** system 提示词、调用方在开场输入里自带的 assistant / tool 消息、Session 里的历史、view injector 的临时内容、运行时自己写的条目、工具结果。
- `message` 是这一条候选消息，带 `content`（含附件；`message.text` 只是文字部分）和 `origin`。已经接受的内容在 `ctx.entries` 里（同一批里排在前面、已通过的也在）。
- 所有来源都会调用，检查按 `message.origin` 自己决定管不管。
- **返回值：** `None` 或 `False` 通过；字符串或 `True` 拒绝（字符串是理由）；其他值按出错处理。今天"假值都算通过"，一个意外的 `[]` 会被放行，这次收紧。

这也去掉了现在文档里的一个坑：检查拿到整段历史，三轮之前合法的内容会被再次判定（`docs/en/guardrails.md:99`）。

**保证的范围。** 被拒的输入**不会到达模型，也不会进入之后会重放给模型的存储**（transcript、checkpoint、Session）。这是唯一的承诺，下面的规则都是为它服务的。不在承诺之内的：

- 发送者自己的界面仍然显示他发的那条消息（气泡、临时标题）。那是他自己输入的。
- 检查返回的理由是公开的，会出现在事件、错误和日志里。理由里写不写原文由检查的作者决定。检查意外抛出异常时，对外只说"input guardrail failed"，异常原文只进 debug 日志。
- 输出候选和被拒工具调用的参数，在检查之前就已经随模型回合落盘（`loop.py:471`）。它们是模型自己的产出，不属于这条承诺。

**被拒之后。**

| 入口 | 结果 |
| --- | --- |
| 开场输入 | run 失败，`GuardrailTripped`，模型一次都不调用，不留快照 |
| mailbox 里的一条 | 丢掉这一条，发 `InputRejected(token, origin, reason)`。run 继续，其余消息不受影响 |

`InputRejected` 不带内容，发送者凭 `token` 认出是哪一条。为什么中途的消息不让 run 失败：run 已经做了的工作和副作用不该因为一条后来的消息作废。被拒这件事不告诉模型。

**开场：通过之前不落盘。**

- 开场的所有消息全部通过之后，才写第一个 checkpoint。通过之前结束的 run（被拒、检查中被取消）不留快照。用同一个 `run_id` 再来一次就是一次新的 run，输入重新检查。
- 新写的快照因此都是"开场已通过"的，resume 不重审。升级之前留下的 `failed` 快照没有这个保证，行为与今天相同（resume 不检查）；不为它做迁移。
- 开场检查移到 `run.start` 日志（`loop.py:361`，会打印输入的预览）之前。
- **web，只针对新开的 run：** 种子在看到第一个 `TurnStarted` 之前不算数；在那之前失败或被停止的，冻结时不写种子（`supervisor.py:690`）。resume 的种子来自快照（`supervisor.py:1702`），本来就是已通过的，照常冻结。

**mailbox：逐条处理。**

回合开始时，记下此刻队列里有哪些 token，只处理这些（检查期间新到的留到下一回合）。对每一条：

1. 条目留在队列里，跑检查；
2. 检查返回后，run 已被取消就停在这里，条目原样留着；
3. 按 token 移除。移除失败说明它在检查期间被撤回了，跳过；
4. 通过的写入 transcript 并发 `UserMessageInjected`，被拒的发 `InputRejected`。

检查中途被取消时，正在检查的和还没轮到的都留在队列里。在这个阶段被取消的回合不计入 `turns`。

**token 是不透明的字符串，可以由调用方给定：** `push(content, *, origin="user", token=None)`，不给就生成一个全局唯一的。今天的 token 是每个 mailbox 从 1 数起的整数（`steering.py:48`），等待中的 run 恢复时会换一个 mailbox 重新编号（`waiting.py:178`），迟到的撤回可能删掉别的消息。改成字符串后：

- web 由页面生成 token，随消息提交。发送的标签页在收到 HTTP 回应之前就知道它，接受或拒绝的帧先到也对得上，不再靠先后顺序猜（`chat.js:3299`）。
- token 随条目保存和恢复，跨自动接续、跨等待都不变。

**从空输入开始的 run。** web 的自动接续以空输入开始下一段，靠 mailbox 里的剩余消息起头（`supervisor.py:1131`）。如果第一回合里这些消息一条都没通过、至少一条被拒，这次 run 等同于开场被拒：`GuardrailTripped`，不调用模型，不留快照。否则模型会在一段已经结束的对话上、没有任何新指令地再跑一次。

**为什么在回合开始时判定，不在提交时。** 插件贡献的检查只存在于 run 内部（`PluginInstance` 来自 `setup`），当前 agent 也只有 run 知道。库用法和 web 走同一条路。代价是发送者不能同步得到结果：`/api/chat/inject` 的 `accepted` 仍然只表示"已排队"，拒绝通过 `InputRejected` 帧告诉页面。

**边界。**

- **自动接续。** web 今天把剩余消息取出来再放回去。改为只看队列是否为空，不取不放。#562 里说这条路径已经覆盖，是错的。
- **等待中的 run。** 排队的消息连同来源和 token 一起保存和恢复。`stop_waiting` 今天把整个队列写进 Session（`waiting.py:313`）：这些消息没有经过检查，改为不写。
- **排队的消息否决不了已经在等的工作。** resume 先完成悬空的调用，再取 mailbox（`loop.py:383`）。回答卡片时附带的消息、继续中断 run 的消息被拒时，run 照样被唤醒并继续。
- **handoff。** 用取出那一刻的当前 agent 和它的插件的检查。想让一条规则管整个 run，就放进每个 agent 或它们共用的插件。
- **子任务。** `agent_as_tool` 的子 agent 用它自己配置的检查。Subagents 克隆自身时保留 agent 上的检查、去掉插件（`subagents.py:440`），所以写在 agent 上的规则管得到子任务，由插件贡献的管不到。
- **子代理的报告有三条不经过输入检查的路**，要管报告的人需要知道：`wait_subagents` 把还在队列里的报告取回、作为工具结果返回（`subagents.py:656`）；父对话已停止时 web 把报告直接写进 Session（`web/subagents.py:218`）；报告在检查中被拒后，`wait_subagents` 如实说"报告被策略拒绝"（插件监听 `InputRejected`）。前两条本次不改。

**测试。** 被拒的开场输入不留快照，同一个 `run_id` 重来会再检查；被拒的 steer 不出现在 transcript、checkpoint、Session 里，run 正常结束；同批的另一条照常进入；检查中取消，队列原样保留，回合不计数；检查期间撤回的不进入，新到的留到下一回合；调用方给定的 token 出现在事件里，跨等待和自动接续不变；从空输入开始、消息全被拒的 run 不调用模型；web 新开的 run 在失败和停止时不把未通过的种子写进 Session，resume 的 run 在第一回合前停止不丢已有的内容。

## 3. 输出检查可以要求继续（#260）

**新的返回值。**

```python
async def tests_pass(output: object, ctx: RunContext) -> Continue | None:
    failed = await run_tests(ctx)
    if failed:
        return Continue(f"{len(failed)} tests still fail: …")

Agent(..., output_guardrails=[tests_pass])
```

| 返回 | 结果 |
| --- | --- |
| `None` / `False` | 通过 |
| 字符串 / `True` | 拒绝，run 以 `GuardrailTripped` 失败（现状） |
| `Continue(feedback)` | 把反馈作为一条输入交回模型，run 接着做 |
| 抛出、其他值 | 拒绝。今天抛出的异常原样传播，这次统一成 `GuardrailTripped` |

- **`output` 是解析后的值**：有 `output_type` 时是那个类型的对象，否则是字符串。
- **它管的是"run 能不能算完成"，不是显示。** 候选回答的文字在检查之前已经流式发出去了。
- **位置。** 检查从 `_finalize_run`（`loop.py:1410`，循环之外）移进循环，放在 `_finalize_output` 解析成功之后，与输出修复同一处：修复本来就是"追加一条提示、再转一圈"（`loop.py:1397`）。
- **多个检查。** 按顺序跑，遇到拒绝立即失败；没有拒绝时，把所有 `Continue` 的反馈合成一条。
- **反馈是真实的 transcript 条目**，`origin="runtime"`，模型和 Session 都看得到。在 `TurnEnded` 之前发一个 `UserMessageInjected`（`token=None`），界面把它画成运行时的提示。输出修复的提示改走同一条路：它今天不发事件，web 的镜像里因此缺这一条。
- **上限。** `Agent.output_continue_limit: int = 3`，数的是一次 run 里被要求继续的轮数；handoff 之后计数不清零，上限取当前 agent 的。用完之后仍返回 `Continue` 的按拒绝处理；设为 0 等于不允许继续。计数与输出修复的分开，同样受 `max_turns` 和 `RunBudget` 约束。想要更宽松的检查自己计数，到次数后返回 `None`。
- **检查自己发起的 run**（LLM 评审）不会自动计入这次 run 的用量和超时。优先用真实信号（测试的退出码）。

**resume。**

- 两个计数（继续、输出修复）写进快照的 head（`checkpointer.py:49`）。`output_repair_attempts` 今天不在里面，一并补上。
- 模型回合在检查之前就已落盘。检查被打断后，resume 应该先处置这份候选，而不是再发一次请求。候选从 transcript 的结尾认不出来（空回答不留条目；调用方可以在开场输入里自带 assistant 消息），所以 head 里记一个可空的 `candidate_start`：候选从 run 的第几条开始。它随模型回合一起写入，随反馈或完成一起清掉。resume 看到它就先解析、检查这份候选。检查因此可能对同一份候选跑两次。
- 已完成的快照重放时不再跑检查（现状）。

**第一个使用者：Subagents 的有界模式。** 今天 run 结束时 `aclose` 会取消还在跑的子任务（`subagents.py:396`），它们的工作就丢了；最后一次模型调用期间到达的报告也没人读。唯一的防线是提示词里的一句话。调用方事后重试救不回来，因为拿到结果时子任务已经被取消。改为插件贡献一个输出检查：自己的记录里还有子任务在跑，或者有报告还在队列里（按每条记录的 token 判断，不看整个 mailbox），就返回 `Continue("2 subagents are still running: wait_subagents or cancel them.")`。

它只保证一件事：一个连续运行的父 run 不会在子任务还没交回时**正常完成**。不保证的（都与今天相同）：父 run 挂起或被打断时子任务仍被取消；handoff 之后只跑当前 agent 的检查。

**测试。** `Continue` 之后模型多转一圈、反馈在 transcript 里且带来源；拒绝压过 `Continue`；上限之后失败；计数经 resume 保留；检查被打断后 resume 先处置候选、不多发请求，空回答和自带 assistant 消息的开场输入两种情况都对；输出修复的提示出现在事件里；Subagents：模型提前收尾时被送回去，子任务的结果没有丢。

## 4. 工具检查（#261）

```python
def read_only(call: ToolCall, args: dict, ctx: RunContext) -> Verdict | None:
    if call.name.startswith("github_") and call.name not in READS:
        return Verdict("deny", "This chat is read-only.")

Agent(..., tool_guardrails=[read_only])
```

- **签名。** `fn(call, args, ctx)`：`call` 带工具名（`call.name`）和调用的 id（`call.id`），`args` 是解析后的参数。每个检查拿到的都是自己的一份深拷贝，改它不影响实际执行，也不影响下一个检查看到的。
- **返回值与 `Tool.permission` 相同，多一个 `None`。** `None` 没意见；`"allow"` / `"ask"` / `"deny"` 或 `Verdict`（`approvals.py:35`）；其他值（包括 `True` / `False`）按出错处理，与 `Tool.permission` 一致（`approvals.py:66`）。带理由的拒绝写 `Verdict("deny", "…")`，`ask` 可以带授权范围。和输入、输出检查不同，这里的字符串是判定而不是理由，因为它与 `Tool.permission` 是同一种东西。
- **只能收紧。** 与工具自己的判定用 `merge_verdicts`（`approvals.py:83`）合并，最严的生效。`allow` 等于没意见，不能放行工具自己要问的调用。
- **位置。** `preflight()` 里紧跟 `tool.decide`（`tool_calls.py:229`），在审批之前，不随重试重复。同一批里排在前面的调用可能还在执行，检查不应假设它们已经结束。
- **出错即拒绝**，与现有的 `permission_error` 分支相同：留下一条配对的错误结果，不让调用悬空。
- **重判。** `ApprovalRequired.recheck()` 现在只调 `tool.decide`（`tool_calls.py:270`）。把"工具判定 + 检查"合成一个函数，preflight 和 recheck 共用。这个函数自己把检查的出错变成 deny：recheck 今天把出错当作"仍然要问"（`events.py:244`），否则一张卡片可以批准一个检查没能判定的调用。
- **代理工具。** 延迟加载的 MCP 工具经 `call_mcp_tool` 调用，它的 `permission` 已经在解析目标并转交判定（`mcp.py:838`）。给 `Tool` 加一个内部字段（和现有的 `_handoff` 一样不公开），让代理工具说出"这次调用实际指向哪个工具、什么参数"；`permission` 和检查用同一个解析结果。preflight 用它算出实际的调用，检查**只对实际的调用跑一次**，`call.id` 仍是外层的。目标不存在、内层参数不是对象时，照旧交给调用本身报出可纠正的错误。核心不需要知道 MCP，写检查的人按目标的名字写规则。

**不包括：** 执行之后改写结果（脱敏、把错误换成指引）。那是改写，与"只决定"相反，而且要回答它是否覆盖原始结果、日志和已记录的参数。有使用者时单独设计。

**测试。** deny 留下配对的错误结果；ask 走审批通道；检查不能放宽工具的 ask；抛异常等于 deny，recheck 里也是；检查改了 `call` 或 `args`（含嵌套的值）不影响执行和下一个检查；经 `call_mcp_tool` 调用的目标按目标名判定且只判一次，未知目标的报错不变。

## 不做和暂缓

| 项 | 决定 | 原因 |
| --- | --- | --- |
| 让 `AgentHooks` 的 handler 能否决 | 不做 | 失败语义相反：观察者出错放行，决定者出错拒绝。放进同一个注册表，每个 handler 都得声明自己是哪种 |
| 统一的 `Checks` 注册表和判定类型 | 不做 | 三处的结果不同；现有的三个列表字段已经够用 |
| 把 guardrails 改名 | 不做 | 名字没有问题，改名只增加破坏面 |
| 能改写请求的 middleware | 不做 | 破坏前缀稳定，也让"批准的是什么"说不清 |
| 提交时同步拒绝 steer | 不做 | 见第 2 节；检查只存在于 run 内部 |
| 让排队的消息否决悬空的工具、阻止唤醒 | 不做 | 那是用户对卡片的明确回答；见第 2 节的边界 |
| 对发送者隐藏他自己被拒的消息（气泡、临时标题、另一个标签页） | 不做 | 承诺的是"不到模型"，不是"不给本人看" |
| 升级前留下的 `failed` 快照的迁移 | 不做 | 与今天行为相同；web 在失败时本来就删掉快照 |
| 让直接写进 Session 的报告、`wait_subagents` 取回的报告经过输入检查 | 不做 | 见第 2 节；前者要先有"待处理的报告"这个状态，后者是工具结果 |
| 把审批绑定到判定条款（条款变了就重新询问、resume 时核对） | 不做 | 现有行为，对 `tool.decide` 同样成立，不是这次引入的；需要时单开 issue |
| 保护挂起、handoff 之后留下的子任务 | 不做 | 现有行为；要定义插件实例跨这两者的生命周期，另议 |
| 工具结果的事后改写 | 暂缓 | 见第 4 节 |
| 输出检查返回"到此结束" | 不做 | 以工具结果结尾的 run，`final_output`、结构化输出校验、Session 追加都没有定义（#260 评论） |
| `origin` 提升权限、渲染成 system 消息 | 不做 | 硬规则，见第 1 节 |

## 已定（2026-11-29）

1. **第 4 项做**，放最后。它没有现成的使用者；做的理由是把三处补齐，并且设计很小（复用 `Verdict` 和 `merge_verdicts`）。
2. **`Mailbox.push` 的默认来源是 `"user"`**，不设为必填。
3. **`Agent.output_continue_limit`，默认 3。**
4. **web 上被拒的 steer 怎么显示**留给第 2 项的 PR；本文只定有 `InputRejected` 帧和调用方给定的 token。

## 合并顺序

四个 PR 依次堆叠，每个升一次补丁版本：来源 → 输入 → 输出 → 工具。第 1 项单独就有价值（报告卡不再靠正则）。第 2、3 项依赖第 1 项的 `origin`。第 4 项与前三项没有代码依赖。每个 PR 都改了公开行为，各自同步两份 README 和 `docs/{en,zh}/guardrails.md`。

## 评审记录

两轮外部评审（Codex，gpt-6.2-sol 和 gpt-6.2-astra），都只读代码。两轮都认可整体形状：三个列表、不做统一注册表、hooks 保持观察。改动集中在三类：

- **把承诺说窄。** 第一稿写的是"被拒的不留痕"，做不到也不需要。现在只承诺"被拒的输入不到模型、不进会重放的存储"，并列出不在承诺之内的。
- **状态写明，不靠推断。** 开场通过之前不落盘；输出候选在 head 里有标记（第一轮之后改成"看 transcript 结尾"，第二轮指出认不出空回答和自带的 assistant 消息）；mailbox 逐条处理、token 由调用方给定。
- **与现有 API 对齐。** 工具检查的返回值与 `Tool.permission` 相同；`user(..., origin=)`；`scheduler` 按生产者命名。

没有采纳的都在"不做和暂缓"里，多数是现有行为而不是这次引入的。

## 实现记录

实现时与上文不同的地方：

- **停止等待中的 run，排队的报告仍然保留**（第 2 节写的是整个队列都不写）。丢掉它就丢了子任务的结果，而"停止之后到达的报告直接写 Session"本来就是保留的路径；其余没经过检查的（用户的消息、定时任务的指令）不写。
- **`Continue(feedback, required=False)`**（第 3 节没有）。只在 run 还有轮次、回合和预算时才要求继续，否则答案算通过。Subagents 的检查用它：否则在 `output_continue_limit=0` 或最后一个回合收尾的 run 会从成功变成失败。
- **head 里是一个 `output_step`**，装着两个计数、`candidate` 和候选答案的结束原因，而不是三个并列的字段。
- **`candidate` 标记保留到 run 存为已完成为止**，不是在答案被接受时清掉：接受之后、完成记录落盘之前崩溃，resume 仍然处置同一份答案。
- **代理工具的内部字段叫 `Tool._forwards`**，由 `call_mcp_tool` 的 `permission` 和工具检查共用同一个解析函数。
- **web 上被拒的 steer**：排队的气泡保持虚线，下面显示原因；没有对应气泡时（唤醒等待中的 run 的消息、另一个标签页发的）弹一条提示。Runner 发回给模型的话（输出检查的反馈、输出修复的提示）画成一张"已发回给模型"的通知卡。
