# 上下文管理

长对话终会超出模型窗口。lovia 只压缩发给 Provider 的**视图**，不改写运行记录
（transcript）或 Session。因此，模型暂时看不到某段内容，并不等于系统丢失了它。

```python
from lovia import Agent, Compaction

agent = Agent(
    name="companion",
    model="<model>",
    context_policy=Compaction(
        context_window=200_000,
        compact_at=0.85,
        compact_to=0.60,
    ),
)
```

上下文策略属于 Agent 的**处理策略**：配置一次，后续每次运行都会继承；也可以用
`Runner.run(..., context_policy=...)` 覆盖某次调用。默认就是 `Compaction()`；只有默认不合适时
才需要配置。用 `NoopContextPolicy` 可以关闭：

```python
from lovia.context import NoopContextPolicy

agent = Agent(..., context_policy=NoopContextPolicy())
```

| 场景 | 建议 |
| --- | --- |
| 大多数应用 | 保持默认 `Compaction()` |
| 已知端点窗口 | 显式设置 `context_window` |
| 需要保留被转存的完整 Tool 输出 | 配置 `ResultStore` |
| 上游已经管理上下文 | 使用 `NoopContextPolicy` |

## 压缩机制

每轮模型调用前，策略会按窗口估算 transcript 大小。接近上限时，它会按**低成本优先**的几个阶段渲染
出一个更小的 view：

1. **转存巨大工具结果**（`OffloadToolResults`，≥4,000 字符）：在 view 中替换为 400 字符
   预览标记；如果配置了[结果存储](#结果存储)，完整输出会归档。
2. **清理较旧工具结果**（`ClearToolResults`）：替换成短标记，同时保留最新几个原文。
3. **总结旧历史**（`SummarizeHistory`）：用增量 LLM summary 替换最早的一段历史。summary
   使用结构化章节（session intent、current state、key facts、artifacts、constraints、
   next steps），不会写成随意散文。
4. **截断**（`TruncateHistory`，仅激进路径）：provider 已经拒绝了 prompt（或者发送前视图就已超窗），
   而上面三阶段之后仍然超窗——summarizer 持续失败，或者最近一段大到保护不住——就直接丢掉尚未总结的那段，
   在 view 中留一条简短说明。这是有损的，但另一种结局是该 session 之后每一轮都以同样方式失败。

这些标记会保留配对关系（`call_id`、错误标记），并告诉模型如何取回内容：

```text
[Earlier tool result cleared to save context.
 Call recall_tool_result("call_42") to retrieve the full output.]
```

`recall_tool_result` 由策略**自动提供**，不需要手动接入。它先读结果存储，再回退到 transcript，
所以恢复内容永远不会重新执行有副作用的工具。

这个设计建立在三个保证上：

- **决策可延续，前缀稳定。** 各阶段会记录决策（已清理 id、转存记录、正在维护的 summary）；
  每轮 view 都从这些决策重新渲染。决策是单调的，所以渲染出的 prompt 前缀在各轮之间保持字节稳定，
  这正是 [provider prompt cache](providers.md#提示词缓存) 能持续命中的原因。压缩和缓存可以配合使用，
  并不冲突。
- **受保护的尾部。** 最近一段内容不会压缩（默认：可用窗口的 20%，至少包含最新用户消息，并且
  始终保持完整 call/result 对）。模型始终能原样看到紧邻上下文。
- **溢出后备。** 如果 provider 仍然拒绝 prompt（`ContextOverflowError`），策略有一次机会
  渲染更激进的 view（阈值降低，尾部里超大的工具结果也可卸载，允许截断）并重试本轮。
  只有重建的 view 明显更小时才重试。压多狠取决于估算能否解释这次溢出：如果 prompt 超过了现在已知的
  窗口（通常就是报错里点名的那个），就按这个窗口的常规 `compact_to` 压缩；如果解释不了，说明计数本身
  错了，就多压一些——尾部 10%，目标约为失败 prompt 的 25%。如果窗口已知、发送前估算就一定超窗（超过窗口 1.4 倍，超出未校准估算可能的高估；通常是本轮
  自己的一个巨大工具结果），会先跑一遍普通压缩，仍一定超窗才提前按第一种方式压缩——也就是被拒后本来会跑的那一遍，
  只是不必先发出去等着被拒。使用默认阶段时，错误只会在最新一轮
  用户消息本身就超窗时向外暴露；其 hint 会说明该怎么办。

每次压缩都会发出 [`ContextCompacted` 事件](streaming.md#上下文)，其中带有
`CompactionNotice`（原因、压缩前后 token、便于阅读的 detail，以及它在本次运行中的 `position`）。Web UI 会实时渲染它，
并在重新加载时把每个 notice 回放在它发生的位置。摘要生成期间，事件流会带一对 `ContextCompacting`，Web UI 在等待圆点旁
显示“正在压缩上下文…”。

## 配置

```python
Compaction(
    context_window=None,        # token；None = 向 provider 询问
    compact_at=0.85,            # 触发水位
    compact_to=0.60,            # 压缩后的目标
    keep_recent_tokens=None,    # 受保护尾部；None = usable // 5
    reserve_output_tokens=16_384,
    stages=None,                # 你自己的 pipeline；None = 上面四阶段
    summarizer=None,            # 你自己的 Summarizer；None = LLMSummarizer()
    image_tokens=1_600,         # 每个 image part 的固定估算
    store=None,                 # 转存输出用的 ResultStore
)
```

**触发水位。** `compact_at` 和 `compact_to` 可以写成可用窗口比例（如 `0.85`），也可以写成
绝对 token 数（如 `150_000`）。可用窗口是总窗口减去 `reserve_output_tokens`。低于触发水位时
不处理；触发后会缩到目标水位，留出余量，避免在边界反复压缩。

**确定上下文窗口。** `context_window=None` 时，Lovia 会先读取端点的 `/models` 列表，再从首次
prompt overflow 错误中学习上限。完整链路见
[上下文窗口](providers.md#上下文窗口)。如果端点明确给出上限，它会覆盖较大的配置值，并在当前
Session 的后续运行中复用。只有所有来源都无法确定窗口时，Lovia 才跳过主动压缩，仅保留溢出后的
恢复机制。

**估算 token。** 默认估算器以 UTF-8 字节数为基础，单独计算图片、文件和工具 schema 的固定成本，
再用 Provider 返回的实际 input token 数做 EMA 校准（每个模型一个校准倍率，会话中途换模型不会沿用另一个
tokenizer 的修正）。一次运行最后一次调用的真实数会带到同一 session 的下一次运行，所以纯聊天（每次运行只调用一次模型）也会校准。真实端点测试中，英文、中文、中英混合和代码
混合文本的稳态误差约为 0.7–1.3%；测试范围和原始结果见
[校准报告](https://github.com/cymoo/lovia/blob/main/docs/ratio-calibration.md)。Provider 也可以实现
`TokenEstimator`，提供更精确的计数。

## 结果存储

如果转存输出需要在 view 之外长期存在，就要给它一个存放位置：

```python
from lovia.context import Compaction, FileResultStore

policy = Compaction(context_window=200_000, store=FileResultStore(".cache/results"))
```

`ResultStore` 只有两个方法：`put(key, content)` / `get(key)`，以输出的**内容摘要**为 key——
store 跨 session 共享而 call_id 是会话局部的，摘要键让跨会话撞键从构造上不可能（相同输出
还能免费去重）；offload 标记交给模型的 recall 引用就是这个摘要。
`FileResultStore(dir)` 每个结果写一个文件（不做驱逐，保留策略由你负责）；
`InMemoryResultStore(max_entries=1024)` 是有界 LRU。没有 store 时，转存标记仍然可用，
recall 会回退到 transcript；但如果之后做
[session `trim_tool_results`](sessions-and-checkpoints.md#维护)，没有归档过的内容会被永久截断。

## 压缩状态如何保存

可延续的决策（已清理 id、转存预览、summary + 覆盖范围、校准比例）会序列化进运行的
checkpoint，并在运行结束时写入 session segment 的 `meta`。所以下一次同一 session 的运行会沿用
之前的决策，而不是重新推导；[恢复运行](sessions-and-checkpoints.md)也会从压缩过的位置精确继续。
已总结前缀的结构指纹可以检测被离线改写的历史（比如 trim），并重置 summary，同时保留 id-keyed
决策。

## 自定义上下文策略

扩展有两层深度。**自定义阶段**保留 Compaction 的水位、尾部、状态和 marker 机制，
只替换“压缩什么”：

```python
class DropOldImages:                      # implements Stage
    name = "drop_images"
    async def plan(self, body, ctx) -> bool:
        ...   # 把决策记录到 ctx.state；如果有新决策则返回 True
```

```python
policy = Compaction(stages=[DropOldImages(), ClearToolResults()])
```

stage 只做 *plan*（记录可延续的决策）；渲染是 transcript + state 的纯函数。stage 不要撤销已有决策：
单调性是保持 prefix cache 稳定的关键。stage 的 `ctx` 是 `StageContext`
（request、sticky `CompactionState`、`TokenCounter`、`TokenBudget`、受保护尾部边界、aggressive flag——
溢出后，以及发送前跑完普通一遍仍超窗时为 True）。
Compaction 自己用到的部件也导出了，方便复用：`render_view`、`clear_marker` /
`offload_marker` / `summary_entry` builder、`transcript_to_text`、`OffloadRecord` /
`SummaryState`，以及 summarizer 的 `REQUIRED_SECTIONS` / `SUMMARY_SYSTEM_PROMPT` /
`SUMMARY_WRAPPER` 模板。要定制 summary，请配置 `LLMSummarizer(prompt=...,
required_sections=...)`，不要 fork 这段实现。

**自定义 `ContextPolicy`** 则替换全部机制：一个方法
`async compact(req: CompactionRequest) -> ContextResult`。request 携带只读 entries、provider、
`last_input_tokens`、`overflow` flag、`reported_window`（端点拒绝上一个 prompt 时点名的上限——
请记住它，它的优先级压过所有其他窗口来源）、runner 会帮你在 checkpoint 中往返保存的
`scratch` dict，以及一个 `usage` 累加器：策略自己发起的模型调用把开销加进去，runner 会并入
本次运行的 usage 和预算。
做耗时工作（模型调用）之前调用 `req.announce_compacting()`，runner 会用 `ContextCompacting`
事件把它括起来；耗时步骤之间检查 `req.cancel_token`，已取消就提前返回，runner 会在 `compact`
返回后抛出 `RunCancelled`。自定义阶段通过 `ctx.request` 拿到这两者。
返回 view，加上 `changed`/`compacted` 标志、可选 token 数，以及可选的 `window`（这次预算
所依据的窗口，runner 转发为 `MessageCompleted.context_window`，web 的上下文圆环据此显示）。
要用真实 token 数校准，就返回一个新的 `view_id`，并把它和估算一起存进 `scratch`。runner 会把它作为 `last_view_id`，
连同发送这个视图的那次调用的真实数一起交回（也会带到同一 session 的下一次运行）；只有 id 对得上，这个配对才属于你。
包装别的 policy 并改动其 `entries` 的 wrapper 必须清掉 `view_id`；自己构造 `CompactionRequest` 的 wrapper 必须把
`last_view_id` 传下去（或者用 `dataclasses.replace`），否则 `Compaction` 会跳过每一个样本，永远不校准。可选 `tools()` 方法可以贡献工具；
`lovia.tools` 里的 `recall_tool_result(store)` 是 `Compaction` 用来提供 recall 的工厂，
任何会丢内容的策略都可以复用。`lovia/context/policy.py` 很短，一屏就能读完。

## 使用建议

- **Compaction 不是内存上限。** **transcript** 保留完整输出；只有 view 缩小。失控载荷要在源头由
  [工具输出截断](tools.md#输出截断)限制；那是有损的，且 `recall_tool_result` 也只能看到截断版本。
- **summary 会花一次模型调用**，用的是本次运行自己的 provider（temperature 0）。连续 summary 失败会
  触发每次运行的 circuit breaker（aggressive 路径作为 half-open 探测保留，那里由截断兜底），
  节省不到 ≥10% 时也会跳过。
  这笔开销记在账上——计入 `RunResult.usage`，也计入 `RunBudget`，并在本轮主调用发出前检查——
  但预算敏感的部署仍需注意：第 N 轮里可能包含一次额外的 LLM 调用。
- **未知模型的第一次撞墙是一次真实的失败请求。** 正是端点的这次拒绝教会了 lovia 窗口大小；
  之后的重试按这个窗口像主动压缩一样计算，所以即使历史很长，这一次重试也能恢复。报错里不点名上限的
  端点（llama.cpp）则走多压的那条路。知道窗口就请提前设置 `context_window=...`。Ollama 压根不会撞墙
  （它会[静默截断](providers.md#使用建议)），因此必须显式配置。
- **不要在窗口不同的 agent 间共享同一个 `Compaction` 实例。** 状态是按运行/session 的，但配置窗口属于
  policy 实例。clone agent 会共享 policy 实例；变体请各自配置一个。

## 延伸阅读

- [核心概念：运行记录与模型视图](concepts.md#运行记录与模型视图)
- [Provider](providers.md#上下文窗口)：窗口报告与缓存
- [Session 与 Checkpoint](sessions-and-checkpoints.md)：携带状态
- 示例：[`17_context_compaction.py`](../../examples/17_context_compaction.py)
