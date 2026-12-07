# 工具结果直接作为回答：`@tool(return_direct=True)`

状态：设计稿，待评审。未实现。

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
- `RunResult` 多一个字段 `direct_calls: list[str]`：构成回答的那些调用的 `call_id`，
  按顺序；普通运行为空。界面和调用方靠它知道"这次的回答是哪几条工具结果"。

没有别的新接口。没有事件、没有 hook、没有 Agent 级开关。

## 3. 规则

一轮的工具阶段结束后，**同时**满足以下条件时，运行以工具结果收尾：

1. 这一轮的每个调用都指向 `return_direct=True` 的工具；
2. 每个调用都有结果，且没有一个 `is_error`；
3. 这些结果是本次运行 transcript 的末尾（之后没有别的条目）。

回答是这些结果的 `output`，按模型发起调用的顺序用空行拼接。只有一个调用时就是它的 `output`。

否则照常：结果交回模型，循环继续。具体地说：

- **混用**（一个带标记、一个不带）：不收尾。模型需要看到另一个工具的结果。
- **报错**（工具抛异常、参数不合法、审批被拒、工具 guardrail 拒绝、
  中断后结果未知）：这些都写成 `is_error` 的结果，所以不收尾，模型决定重试或解释。
- **同一轮里模型写的文字**：留在 transcript 里，不进回答。它通常是"我来查一下"这类过渡语。

规则是一个纯函数，只读 transcript 和工具表，不引入新的运行状态：

```python
def direct_answer(run_entries, turn_start, tools) -> tuple[str, list[str]] | None
```

## 4. 在循环里的位置

`runtime/loop.py` 里，`_tool_phase` 之后有两处要接：

- 正常路径：`if assistant.tool_calls:` 分支跑完工具阶段后；
- 恢复路径：`_drain_pending_calls` 跑完后（包括没有待跑调用、直接返回的情况，
  这时用持久化的 `turn_start` 找到那一轮）。

两处做同一件事：`direct_answer(...)` 返回非空时，把拼好的文字交给现有的
`_settle_answer(state, answer, finish_reason)`。之后的一切沿用回答的路径：

- **输出 guardrail** 照常运行。放行则 `output` 确定，循环退出，
  `_finalize_run` → 检查点完成 → 写入 Session → `RunCompleted`。
- guardrail 返回 **`Continue`**：`_settle_answer` 往 transcript 追加一条运行时消息，
  循环继续，模型看到工具结果和反馈。条件 3 此后不再成立，所以不会重复收尾。
- guardrail **拒绝**：`GuardrailTripped`，与普通回答相同。

**崩溃与恢复**不需要新的检查点字段。工具结果在写入时已逐条持久化；
收尾之前崩溃，恢复时 `direct_answer` 从 transcript 重新算出同一个结论。
`candidate_start` 不设（它标记的是模型文字形式的待判回答）。
未完成的非幂等调用在恢复时得到"结果未知"的错误结果，按条件 2 交回模型。

**transcript 不追加任何条目。** 运行的最后一条就是工具结果，没有伪造的模型消息。
下一次运行里，provider 看到的顺序是"工具调用 → 工具结果 → 用户消息"。
这个顺序今天已经存在：工具阶段之后被排入 mailbox 的用户消息，
以及"一条消息继续被中断的运行"，都会产生它，两个 adapter 都已处理。

## 5. 与其他功能的关系

- **结构化输出（`output_type`）**：第一版不支持同时使用。运行开始时，
  如果 Agent 有 `output_type` 且可用工具里有 `return_direct=True` 的，抛 `UserError`，
  hint 说明二选一。
- **`max_turns` / 预算**：收尾不消耗新的一轮，不发请求。
- **Steering**：工具阶段期间排入 mailbox 的消息，和普通回答结束时一样留在队列里，
  由提供 mailbox 的调用方处理。
- **输出截断**：回答取的是 transcript 里的 `output`，它已经过 `max_output_chars`
  （默认 20 万字符）截断。要更长的原样结果，作者调高这个工具的上限。
- **图片等富内容**：`RunResult.output` 是 `output` 的文字投影；
  `parts` 留在结果条目里，界面可通过 `direct_calls` 找到并显示。
- **子 Agent / fork**：没有特殊处理。子运行以工具结果收尾时，它的 `output`
  照常作为报告返回父运行。
- **MCP 工具**：MCP 没有对应的 hint，第一版不提供开关。
- **提示词**：core 不自动往工具描述里加话。文档建议作者在 docstring 里写明
  "结果会原样展示给用户"，这样模型更可能单独调用它。

## 6. 分期

1. **core**：`Tool.return_direct`、`direct_answer`、循环两处接入、`RunResult.direct_calls`、
   `as_tool` 透传、与 `output_type` 的启动检查；测试覆盖第 3 节每条规则和恢复路径；
   两份 README 和 `docs/en|zh` 同步。
2. **web**：回答位置显示工具结果（复制、导出、追问、标题都要认它）。先出草图。
   需要先定一件事：重放历史对话时界面怎样知道哪次运行是这样收尾的
   （倾向：从 `RunCompleted` 的 `direct_calls` 记进 web 自己的运行记录）。

## 7. 待定问题

1. **名字**：`return_direct`（LangChain 用户认识）还是别的？
2. **多个调用时拼接**，还是只在一轮恰好一个调用时才收尾？拼接更宽容；
   "恰好一个"更好解释。倾向拼接。
3. **`RunResult.direct_calls` 要不要放进第一期**？不放的话 core 更小，
   但第二期一定要回来加。倾向放。
4. **`output_type` 冲突是启动时报错，还是静默忽略标记**？倾向报错。

## 8. 不做

- 可传函数的收尾策略（OpenAI 的 `tool_use_behavior` 函数形式）。
- Agent 级的"遇到某些工具名就停"（`StopAtTools`）；标记在工具上已经够。
- 没有 `execute` 的工具（把调用交给客户端执行）。那是另一个功能。
- 追问用的"工具收尾但回答取模型文字"的语义（见 `web-followups-inline.md`）。
- 伪造一条模型消息来装工具结果。它让长结果在后续每次请求里出现两遍。
