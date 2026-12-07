# 工具结果直接作为回答：`@tool(return_direct=True)`

状态：第一期（core）已实现，v0.9.385。与初稿的出入：已完成运行的重放不再推断
`direct`，改为存进检查点（第 4、5 节）；guardrail 必需的"继续"在没有剩余轮次时
与文字回答一样以 `MaxTurnsExceeded` 结束（第 4 节）。

## 1. 要解决的问题

有些工具的结果本身就是成品：合同条款原文、SQL 结果表、一份已生成的长报告、
被分发到的专家 Agent 的回答。今天 lovia 的循环在工具返回后一定会再问一次模型，
模型把结果转述一遍。这一步多花一次请求和一段输出，还可能改错数字或漏掉行。

用户自己绕不过去。hook 只是观察者；输出 guardrail 只在模型给出最终回答时运行。
唯一能让循环停下的是在 `ToolCallCompleted` 里调 `ctx.cancel_token.cancel()`，
但那样运行以 `RunCancelled` 结束：不进 Session，检查点留在 `interrupted`，
下一条消息会让模型接着把转述写出来。

LangChain（`return_direct`）、OpenAI Agents SDK（`tool_use_behavior`）、
Vercel AI SDK（`stopWhen: hasToolCall`）和 pydantic-ai（output tool）都有这个能力。

## 2. 接口

```python
@tool(return_direct=True)
def lookup_clause(n: int) -> str:
    """Return a contract clause verbatim. Its result is shown to the user as is."""
```

- `Tool` 多一个字段 `return_direct: bool = False`，`@tool` 多一个同名参数。
- `Agent.as_tool(return_direct=True)` 透传，分发型 Agent 因此可用：专家的回答就是回答。
- `RunResult` 多一个字段 `direct: bool = False`：为真时，回答就是本次运行的最后一条
  工具结果。它也用来区分"以工具结果收尾"和"工具之后模型回了空文字"。

没有别的新接口。没有事件、没有 hook、没有 Agent 级开关。

## 3. 规则

一轮的工具阶段结束后，**同时**满足以下条件时，运行以工具结果收尾：

1. 这一轮**恰好一个**调用，它指向 `return_direct=True` 的工具；
2. 这个调用有结果，且不是 `is_error`；
3. 这条结果是本次运行 transcript 的最后一条；
4. 运行没有被取消，预算（token、时间）没有用完。

回答就是这条结果的 `output`，原样，包括空字符串。

否则照常：结果交回模型，循环继续。具体地说：

- **一轮多个调用**（不管是否都带标记）：不收尾。"恰好一个"让回答就是工具的原样输出，
  不需要拼接、分隔符和顺序规则。
- **报错**（工具抛异常、参数不合法、审批被拒、工具 guardrail 拒绝、渲染失败、
  中断后结果未知）：这些都写成 `is_error` 的结果，所以不收尾，模型决定重试或解释。
- **同一轮里模型写的文字**：留在 transcript 里，不进回答。它通常是"我来查一下"这类过渡语。
- **取消或预算用完**：照今天的方式结束（`RunCancelled` / `BudgetExceeded`）。
  今天这两项由下一轮开头检查；收尾跳过了下一轮，所以必须在收尾前自己检查。
  `max_turns` 不在此列：最后一轮允许的工具调用成功了，就应当能收尾。

**标记以恢复时的配置为准。** 规则读的是当前工具表。运行中断后，
部署方改了同名工具的 `return_direct` 再恢复，按新值判断。这是有意的，不为此加持久化字段。

## 4. 在循环里的位置

规则是一个纯函数，读 `run_entries`、已持久化的 `turn_start`（那一轮在 `run_entries`
里的起点）和工具表。`turn_start` 缺失或对不上时返回空，交回模型，不从末尾猜。

**一个地方负责收尾。** 新增 `_settle_direct(state)`，正常路径和恢复路径都调它。
它做四件事，顺序固定：检查取消和预算 → 把 `output` 交给现有的
`_settle_answer` → 发出 guardrail 送回的消息（如有）→ 结束这一轮（`TurnEnded`）。
这和今天"恢复一个待判的文字回答"那段（`loop.py` 的 `candidate_start` 分支）是同一个顺序。

- **正常路径**：`_tool_phase` 之后调用，替代该分支原本的 `TurnEnded`。
- **恢复路径**：`_drain_pending_calls` 要改两处。没有待跑调用时，它今天直接返回，
  没有恢复 `ctx.turn`，guardrail 会看到 0；有待跑调用时，它自己发了 `TurnEnded`
  并存了检查点，之后再收尾会让 guardrail 的反馈落在 `TurnEnded` 之后。
  改成：恢复 `ctx.turn`，跑完待跑的调用，把这一轮的结束交给 `_settle_direct`。
  判断时看整轮记录的调用，包括中断前已存下结果的那个。

`_settle_answer` 之后沿用回答的路径：

- **输出 guardrail** 照常运行，看到的是 `output` 文字。放行则循环退出，
  `_finalize_run` → 检查点完成 → 写入 Session → `RunCompleted`。
- guardrail 要求**继续**：有剩余轮次时，一条运行时消息追加到 transcript，循环继续，
  模型看到工具结果和反馈；条件 3 此后不成立，不会重复收尾。没有剩余轮次时，
  和文字回答一样：非必需的要求被丢弃、回答成立；必需的要求仍追加反馈，
  下一轮开头以 `MaxTurnsExceeded` 结束（初稿写成 `GuardrailTripped`，与代码不符；
  `GuardrailTripped` 只在继续的轮数 `output_continue_limit` 用完时抛）。
- guardrail **拒绝**：`GuardrailTripped`，与普通回答相同。

**崩溃与恢复**不需要新的顶层检查点字段。工具结果按现有节奏存盘；收尾前崩溃，
恢复时从 `turn_start` 和 transcript 重新得出同一个结论（工具表不变的前提下）。
和文字回答一样是"至少一次"：guardrail 的反馈已追加但还没存盘时崩溃，同一条结果会再判一次。
`candidate_start` 保持只表示文字回答。

**已完成运行的重放**（`result_from_completed_snapshot`）不经过上面两处，
也不推断：收尾成立时 `RunState.direct` 置真，随 `output_step` 以
`"direct": true` 存进完成的检查点（只在为真时写，挨着 `finish`），重放直接读它。

**transcript 不追加任何条目。** 运行的最后一条就是工具结果，没有伪造的模型消息。
astra 对照代码确认：两个 provider adapter、`pair_safe_cuts`、Session 和 `Message`
视图都接受以工具结果结尾的运行，后面直接接用户消息没有问题。

## 5. 持久化："哪条是回答"要进 Session

只靠 `RunCompleted` 事件不够。core 先写 Session、丢掉已完成的检查点，再发事件；
web 开着 `delete_on_success`。事件发出前崩溃，对话是完整的，却没有任何地方记着
这次的回答是工具结果。而被用户停掉的运行也可能以工具结果结尾，所以光看末尾分不出来。

因此 `direct` 写进 Session 这一段的 `meta`（`DIRECT_META_KEY = "direct"`，只在为真时写），
和条目在同一次追加里；"已完成快照重放时补写 Session"的那条路径从检查点的
`output_step` 取同一个值。

## 6. 与其他功能的关系

- **结构化输出**：第一版不支持同时使用。检查的是这次运行实际生效的约定：
  插件装好、工具过滤完之后，如果 `structured_output` 非空且可用工具里有
  `return_direct=True` 的，抛 `UserError`，点名那个工具和输出类型。
  （不能写成"Agent 有 `output_type`"：默认值是 `str`，而 `Runner` 也可以临时覆盖。）
- **Steering**：工具阶段期间排入 mailbox 的消息不在 transcript 里，不影响条件 3。
  收尾后它留在调用方提供的 mailbox 里，web 会为它起下一段运行。和文字回答结束时相同。
- **输出截断**：回答取的是 transcript 里的 `output`，它已经过 `max_output_chars`
  （默认 20 万字符）截断。要更长的原样结果，作者调高这个工具的上限。
- **图片等富内容**：`RunResult.output` 是文字投影，guardrail 看到的也是它。
  `parts` 通常留在结果条目里，但超过文字上限时会被清掉。把附件提升为回答的一部分
  是界面的决定，不在第一期。
- **子 Agent / fork**：没有特殊处理。子运行以工具结果收尾时，它的 `output`
  照常作为报告返回父运行。
- **MCP 工具**：MCP 没有对应的 hint，第一版不提供开关。
- **提示词**：core 不自动往工具描述里加话。文档建议作者在 docstring 里写明
  "结果会原样展示给用户，单独调用"，这样模型更可能只发这一个调用。

## 7. 分期

1. **core**：`Tool.return_direct`、规则函数、`_settle_direct` 和 `_drain_pending_calls`
   的改动、`RunResult.direct`、已完成重放、Session 段的 `meta`、`as_tool` 透传、
   与结构化输出的启动检查。测试覆盖第 3 节每条规则，以及：收尾前取消、
   预算用完、在每个存盘点崩溃后恢复、guardrail 继续后崩溃、挂起的审批恢复后收尾。
   两份 README 和 `docs/en|zh` 同步。
2. **web 及其他读"最后一条回答"的地方**。先出草图。astra 列出的现有读取点，
   它们今天都只认模型文字，会显示过渡语或上一轮的回答：
   - 浏览器的 `done` 处理（只读用量，不读 `output`）；
   - 复制（读助手消息节点）、HTML 导出（工具输出默认折叠）；
   - 对话自省（`web/introspection.py`）和 Memory 归档（都跳过工具角色的文字）。

   已经正确、不用改的：标题生成、`as_tool` 委托、子 Agent 报告，它们读的是 `result.output`。

   **已实现（v0.9.386）**：`done` 和 `POST /api/chat` 带 `direct`；会话详情和 JSON 导出给
   该 Run 最后一条 `tool` 消息标 `direct`（取自段的 `meta`）。页面把结果当回答画在折叠的
   步骤下面（`.lv-body`，复制、`#ask` 链接随之生效），卡片本身是 UI 组件或带图片时不另画；
   重放的 `done` 不会画第二份。任务摘要、`read_chat`、Memory 归档、Markdown/TXT/HTML
   导出都把它当助手的回答。

## 8. 待定问题

1. **名字**：`return_direct`（LangChain 用户认识）。astra 同意。要换吗？
2. **"恰好一个调用"**：初稿是"全部带标记就拼接"，astra 建议改成恰好一个，我采纳了。
   代价是模型同时发两个这样的调用时会多一次请求。可以接受吗？
3. **`trim_tool_results()` 会不会缩短历史上的回答**：两个内置存储都可能把
   唯一的原样副本（含 `parts`）替换成缩短版。倾向：标了 `direct` 的那条结果不裁。
   这要动存储层，可以放到第二期再定。

## 9. 评审记录（astra，2026-12-07，一轮）

采纳的：

- **[P1] 收尾可能把取消或超预算变成成功**：加了规则第 4 条。
- **[P1] 恢复路径的接入点不对**（`ctx.turn` 为 0、`TurnEnded` 重复或顺序错）：
  改为一个 `_settle_direct` 负责，并改 `_drain_pending_calls`。
- **[P2] 只靠事件，web 会丢"哪条是回答"**：加了第 5 节，写进 Session 段的 `meta`。
- **[P2] `direct_calls: list[str]` 有歧义**（完成顺序可反、call id 可重用）：
  改为恰好一个调用加一个布尔值。
- **[P2] 结构化输出的冲突要按实际生效的约定检查**：已改。
- **[P2] web 里多个读取点会显示错的内容**：列进第二期的清单。
- **[P3] 富内容和"继续"的措辞说得过满**：已改。

说明而不加机制的：

- **[P2] 恢复前后工具表变了，结论会变**：写明以恢复时的配置为准，不加持久化字段。

astra 确认成立的：不需要新的顶层检查点字段；`turn_start` 是可靠的坐标；
provider、压缩、Session、`Message` 视图都接受以工具结果结尾的运行。

## 10. 不做

- 可传函数的收尾策略（OpenAI 的 `tool_use_behavior` 函数形式）。
- Agent 级的"遇到某些工具名就停"（`StopAtTools`）；标记在工具上已经够。
- 一轮多个调用时拼接结果。
- 没有 `execute` 的工具（把调用交给客户端执行）。那是另一个功能。
- 追问用的"工具收尾但回答取模型文字"的语义（见 `web-followups-inline.md`）。
- 伪造一条模型消息来装工具结果。它让长结果在后续每次请求里出现两遍。
