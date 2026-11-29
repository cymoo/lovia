# 拦截机制：输入来源、三处检查点

> 状态：草案，待评审 · 2026-11-29 · 范围：核心（`transcript.py`、`steering.py`、`guardrails.py`、`runtime/`、`plugins/subagents.py`、`plugins/mcp.py`）；`lovia/web` 只做接线和显示。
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

其他框架的共识是"关键检查点上有能做决定的回调"（Claude Code 的 `UserPromptSubmit` / `PreToolUse` / `Stop`，LangChain 的 middleware，ADK 的 callback）。lovia 不缺"决定"这个概念，缺的是检查点不全、输入没有来源。

## 结论

保留 guardrail 这个名字和它的位置（`Agent` 与 `PluginInstance` 上的列表），改三处契约，加一个字段：

| # | PR | 内容 | 关闭 |
| --- | --- | --- | --- |
| 1 | 输入来源 | `InputEntry.origin`，mailbox、事件、序列化都带上；web 按来源显示 | #309 |
| 2 | 输入检查逐条进行 | `input_guardrails` 改为每条输入调用一次，在写入 transcript 之前；被拒的 steer 只丢这一条 | #562 |
| 3 | 输出检查可以要求继续 | `output_guardrails` 可返回 `Continue(feedback)`；Subagents 用它不再丢掉还在跑的子任务 | #260 |
| 4 | 工具检查 | `tool_guardrails`：对任何工具调用给出 allow / ask / deny，在审批之前 | #261 |

四条共用的原则：

- **事前判定。** 检查发生在事情生效之前：输入写入 transcript 之前、工具执行之前、run 完成之前。
- **出错即拒绝。** 检查抛出异常等于拒绝。这与 hooks 相反：hooks 是观察者，出错放行（`hooks.py:126`）。所以两者不合并，`AgentHooks` 保持纯观察。
- **只决定，不改写。** 检查不能改参数、消息或输出。批准的就是执行的，提示词前缀保持字节稳定。
- **谁都能贡献。** agent 自己的和它的插件的检查合并执行，顺序是先 agent 后插件（现状）。

不引入统一的注册表或统一的判定类型：三处的判定结果本来就不同（拒绝一条消息、要求继续、allow/ask/deny），硬统一没有收益。

这是破坏性改动（`input_guardrails` 的签名、`Mailbox.drain()` 的返回值），1.0 之前直接发补丁版本，不留垫片。

## 1. 输入来源（#309）

**字段。** `InputEntry.origin: str | None = None`，`Message.origin` 同名同义（guardrail 收到的是 `Message`）。

| 值 | 含义 | 谁写入 |
| --- | --- | --- |
| `"user"` | 使用者提交的 | `Runner.run` 的输入、`Mailbox.push` 的默认值 |
| `"agent"` | 另一个模型写的 | Subagents：子任务的开场指令、`send_to_subagent` |
| `"subagent"` | 子代理的报告 | Subagents |
| `"schedule"` | 定时任务的指令 | web 的 scheduler |
| `"runtime"` | 运行时自己写的 | 输出修复的提示（`loop.py:1397`）、第 3 节的反馈 |
| `None` | 不知道 | 只出现在旧记录里 |

它是开放的字符串：第三方插件可以用自己的名字。核心只认 `"user"` 这一个值的含义，其余只是标签。

**默认为什么是 `"user"`。** 库的调用方多数只写 `Runner.run(agent, "…")`，这就是用户输入。程序代为提交时显式写来源。忘了写的后果是程序内容被当作用户输入：多检查一次，显示成用户消息（今天的行为）。方向是安全的。

**要改的地方。**

- `Mailbox.push(content, *, origin="user")`；`drain()` 返回带 `content`、`origin`、`token` 的条目（今天只返回内容）。
- `events.UserMessageInjected` 加 `origin`。
- `entry_to_dict` / `entry_from_dict`：有值才写这个键，旧记录读出来是 `None`。checkpoint 和 Session 随之往返。
- provider 适配器不读 `origin`：发给模型的字节不变。
- web：历史和帧带上 `origin`；子代理报告卡由 `origin == "subagent"` 决定，正则只留给没有来源的旧记录。scheduler 的两条路径（注入活的 run、开新 run）写 `"schedule"`。

**一条硬规则。** 来源只用于判断和显示，**不提升权限**：`origin` 是什么都不会让内容进入 system 角色。子代理的输出照旧放在 user 或 tool-result 里（`fence()`，另见 #305）。

**测试。** 往返（entry、checkpoint、Session）；旧记录读为 `None`；mailbox 的来源一路带到 transcript 和事件；手打的报告文本不再被画成卡片。

## 2. 输入检查逐条进行（#562）

**新契约。**

```python
async def no_card_numbers(message, ctx):        # 今天是 (messages, ctx)
    if message.origin == "user" and has_card_number(message.text):
        return "contains a card number"

Agent(..., input_guardrails=[no_card_numbers])
```

- 每条**即将进入 transcript 的输入**调用一次：run 的开场输入里每条 user 消息，以及 mailbox 在回合开始时取出的每一条。
- `message` 是这一条候选消息，带 `content`（含附件）和 `origin`。已经接受的历史在 `ctx.entries` 里，需要上下文的检查自己去读。
- 不检查的：system 提示词、Session 里的历史、运行时自己写的条目（它们不经过这两个入口）。
- 所有来源都会调用，检查按 `message.origin` 自己决定管不管。默认是都看，漏不掉。

这也去掉了现在文档里的一个坑：检查拿到整段历史，三轮之前合法的内容会被再次判定（`docs/en/guardrails.md:99`）。

**被拒之后。**

| 入口 | 结果 |
| --- | --- |
| 开场输入 | run 失败，`GuardrailTripped`，模型一次都不调用（现状） |
| mailbox 里的一条 | 丢掉这一条：不写入 transcript，不发 `UserMessageInjected`，发 `InputRejected(content, origin, reason, token)`。run 继续，同批的其他消息不受影响 |

为什么中途的消息不让 run 失败：run 已经做了的工作和副作用不该因为一条后来的消息作废。被拒的内容不告诉模型，它本来就不该到模型那里。

**为什么在 drain 时判定，不在提交时。** 插件贡献的检查只存在于 run 内部（`PluginInstance` 来自 `setup`），当前 agent 也只有 run 知道（handoff 之后可能换了）。在 drain 判定，库用法和 web 都是同一条路，所有来源走同一个入口。代价是发送者不能同步得到结果：`/api/chat/inject` 的 `accepted` 仍然只表示"已排队"（今天它也可以被 `/uninject` 撤回），拒绝通过 `InputRejected` 帧告诉页面，页面在那条排队的消息上标出原因。

**细节。**

- **先判定，再写入。** `_drain_mailbox`（`loop.py:284`）对每条先跑检查，通过才 `append` 和发事件。被拒的内容因此不会进 checkpoint，也不会进 web 的镜像。
- **出错即拒绝。** 检查抛出任何异常（取消除外）都算拒绝这一条，记一条 warning。开场检查同理，包成 `GuardrailTripped`：run 是"失败"而不是"中断"，不会被 resume 绕过。
- **resume。** 历史不重审。唯一的例外是开场检查没跑完就被取消的 run：快照里 `turns == 0` 时重跑开场检查。
- **自动接续。** web 把剩余消息放回 mailbox、以空输入开始下一段（`supervisor.py:1131`），它们在 drain 时被检查。issue 里说这条路径已经覆盖，是错的；这次顺带补上。
- **handoff。** 用 drain 那一刻的当前 agent 和它的插件的检查。想让一条规则管整个 run，就放进每个 agent，或者放进它们共用的插件。和工具一样。
- **唤醒等待中的 run。** 回答卡片时附带的消息，在卡片对应的工具执行之后才被取出。消息被拒时，工具已经按用户的回答执行了，run 继续。可以接受：用户明确回答了那张卡。

**测试。** 被拒的 steer 不出现在 transcript、checkpoint、事件里，run 正常结束；同批的另一条照常进入；子代理报告带着 `origin` 到达检查；检查抛异常等于拒绝；自动接续的剩余消息被检查；resume 不重审历史。

## 3. 输出检查可以要求继续（#260）

**新的返回值。**

```python
async def tests_pass(output, ctx):
    failed = await run_tests(ctx)
    if failed:
        return Continue(f"{len(failed)} tests still fail: …")

Agent(..., output_guardrails=[tests_pass])
```

| 返回 | 结果 |
| --- | --- |
| `None` / 假值 | 通过 |
| 字符串 / `True` / 抛出 | 拒绝，run 以 `GuardrailTripped` 失败（现状） |
| `Continue(feedback)` | 把反馈作为一条输入交回模型，run 接着做 |

- **位置。** 检查从 `_finalize_run`（`loop.py:1410`，循环之外）移进循环，放在 `_finalize_output` 解析成功之后，与输出修复同一处：修复本来就是"追加一条提示、再转一圈"（`loop.py:1397`）。
- **多个检查。** 全部跑完。有拒绝就失败，拒绝压过 `Continue`；否则把所有 `Continue` 的反馈合成一条。
- **反馈是真实的 transcript 条目**，`origin="runtime"`，并发一个 `UserMessageInjected`，让界面把它画成运行时的提示而不是用户的话。它影响后续行为，resume 和审计都需要它。
- **上限。** `Agent.output_continue_limit: int = 3`。用完之后仍返回 `Continue` 的，按拒绝处理。计数与输出修复的分开，但同样受 `max_turns` 和 `RunBudget` 约束。想要更宽松的检查自己计数，到次数后返回 `None`。
- **持久化。** 计数写进 `RunHead`，resume 不会重新得到一份额度。顺带修一个现有问题：`output_repair_attempts` 今天不在 `RunHead` 里。
- **重放。** 已完成的快照重放时不再跑检查（现状）。

**第一个使用者：Subagents 的有界模式。** 今天 run 结束时 `aclose` 会取消还在跑的子任务，它们的工作就丢了；最后一次模型调用期间到达的报告也没人读。唯一的防线是提示词里的一句话。调用方事后重试救不回来，因为拿到结果时子任务已经被取消。改为插件贡献一个输出检查：还有子任务在跑，或者有报告没被取出时，返回 `Continue("2 subagents are still running: wait_subagents or cancel them.")`。

**测试。** `Continue` 之后模型多转一圈、反馈在 transcript 里且带来源；拒绝压过 `Continue`；上限之后失败；计数经 resume 保留；Subagents：模型提前收尾时被送回去，子任务的结果没有丢。

## 4. 工具检查（#261）

```python
def read_only(call, args, ctx):
    if call.name.startswith("github_") and call.name not in READS:
        return "read-only mode"

Agent(..., tool_guardrails=[read_only])
```

- **签名。** `fn(call, args, ctx)`：`call` 带工具名和 `call_id`，`args` 是解析后的参数。
- **返回。** `None` 没意见；字符串等于 deny 并附理由；也可以返回现有的 `Verdict`（`approvals.py:35`），用 `ask` 把调用送去审批并带上授权范围。
- **只能收紧。** 与工具自己的判定用 `merge_verdicts` 合并，最严的生效。检查返回 `allow` 等于没意见，不能放行工具自己要问的调用。
- **位置。** `preflight()` 里紧跟 `tool.decide`（`tool_calls.py:229`），在审批之前。每次 preflight 一次，不随重试重复。resume 时悬空的调用会再判一次，因为只决定不改写，重判无害。
- **出错即拒绝**，与现有的 `permission_error` 分支相同：留下一条配对的错误结果，不让调用悬空。
- **重判。** `ApprovalRequired.recheck()` 现在只调 `tool.decide`（`tool_calls.py:270`）。把"工具判定 + 检查"合成一个函数，preflight 和 recheck 共用。
- **代理工具。** 延迟加载的 MCP 工具经 `call_mcp_tool` 调用（`mcp.py:865`），检查看到的是代理而不是目标。做法：核心提供一个小的运行时辅助函数"以这个名字和参数再判一次"，`call_mcp_tool` 的 `permission`（它已经在转交目标的判定）调用它。检查于是对代理和目标各看到一次，核心不需要知道 MCP。写检查的人按目标的名字写规则即可。

**不包括：** 执行之后改写结果（脱敏、把错误换成指引）。那是改写，与"只决定"相反，而且要回答它是否覆盖原始结果、日志和已记录的参数。有使用者时单独设计。

**测试。** deny 留下配对的错误结果；ask 走审批通道；检查不能放宽工具的 ask；抛异常等于 deny；recheck 包含检查；经 `call_mcp_tool` 调用的目标被按目标名判定。

## 不做和暂缓

| 项 | 决定 | 原因 |
| --- | --- | --- |
| 让 `AgentHooks` 的 handler 能否决 | 不做 | 失败语义相反：观察者出错放行，决定者出错拒绝。放进同一个注册表，每个 handler 都得声明自己是哪种 |
| 统一的 `Checks` 注册表和判定类型 | 不做 | 三处的结果不同；现有的三个列表字段已经够用 |
| 把 guardrails 改名 | 不做 | 名字没有问题，改名只增加破坏面 |
| 能改写请求的 middleware | 不做 | 破坏"批准的就是执行的"和前缀稳定 |
| 提交时同步拒绝 steer | 不做 | 见第 2 节；检查只存在于 run 内部 |
| 工具结果的事后改写 | 暂缓 | 见第 4 节 |
| 输出检查返回"到此结束" | 不做 | 以工具结果结尾的 run，`final_output`、结构化输出校验、Session 追加都没有定义（#260 评论） |
| `origin` 提升权限、渲染成 system 消息 | 不做 | 硬规则，见第 1 节 |

## 待决定

1. **第 4 项要不要做。** 它没有现成的使用者；做的理由是把三处补齐，并且设计很小（复用 `Verdict` 和 `merge_verdicts`）。我的建议：做，放最后；如果代理工具那一段实现起来超过预期，就只留设计。
2. **`Mailbox.push` 的默认来源**用 `"user"`（本文的选择）还是必填。必填更不容易标错，但每个调用点都要多写一个参数。
3. **`output_continue_limit` 默认 3** 是否合适，以及要不要做成 `Agent` 字段。不做字段的话就是模块常量。
4. **web 上被拒的 steer 怎么显示。** 本文只定了有 `InputRejected` 帧；具体样式留给第 2 项的 PR。

## 合并顺序

四个 PR 依次堆叠，每个升一次补丁版本：来源 → 输入 → 输出 → 工具。第 1 项单独就有价值（报告卡不再靠正则）。第 2、3 项依赖第 1 项的 `origin`。第 4 项与前三项没有代码依赖。两份 README 和 `docs/{en,zh}/guardrails.md` 随第 2、3、4 项各自更新。
