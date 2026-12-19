# 上下文压缩：设计与不变量

> 状态：描述现状（截至 v0.9.256：#497–#499、O1 #504、O2 #505、O3 #506、O6 #507），并列出候选优化（O4 #503 未做） · 2026-11-21 · 范围：`lovia/context/`（`compaction.py`、`stages.py`、`render.py`、`state.py`、`tokens.py`、`summarizer.py`、`policy.py`）、`lovia/runtime/loop.py`（压缩调用与溢出重试）、`lovia/providers/_windows.py`（窗口来源）。
>
> 用户文档是 `docs/{en,zh}/context.md`，讲"怎么用"。本文讲"为什么这样设计、哪些性质不能破坏、还能往哪里改"。改 `lovia/context/` 之前先读 §8 的不变量。

## 结论

长对话能一直跑下去，靠的是一个**只改视图、不改历史**的压缩流水线：

- runner 每次调用模型前，把完整 transcript 交给 `ContextPolicy`，拿回这一次要发的**视图**。transcript 和 Session 从不被改写。
- 默认实现 `Compaction` 把"决定"和"渲染"分开。各阶段只往 `CompactionState` 里记**单调**的决定（清掉哪个工具结果、摘要覆盖到哪）；`render_view` 是纯函数，用 transcript + 决定重建视图。决定只增不减，所以两次调用之间 prompt 前缀逐字节不变，provider 的 prompt cache 一直命中。
- 平时什么都不做；估算超过 `compact_at`（默认可用窗口的 85%）才按"便宜的先来"依次跑阶段，压到 `compact_to`（60%）为止。
- provider 仍然拒绝时（`ContextOverflowError`），再压一次并重试**一次**。

这套设计的三个核心取舍：**缓存稳定优先于压得最狠**；**宁可估算偏保守，也不发注定失败的请求**；**窗口只信端点，不信模型名**。

## 1. 分层与数据流

```text
RunLoop（runtime/loop.py）
  │ 每个 turn：CompactionRequest(entries=transcript 快照, provider, tools, last_input_tokens, last_view_id, scratch)
  ▼
Compaction.compact（compaction.py）
  1. CompactionState.load(scratch)；校验摘要指纹；修正切在工具对中间的覆盖边界；GC 失效的决定
  2. 校准：用上一次真实 input_tokens 更新估算倍率（last_view_id 与 state 里的一致才算）
  3. 渲染 + 估算；确定窗口（配置 / provider / 报错学到的）
  4. 没超 trigger → 原样重放决定，结束
  5. 否则依次跑阶段，每个阶段改了状态就重新渲染、重新估算、重算受保护尾部；到 target 就停
  6. state.save(scratch)，返回 ContextResult(view, compacted, reason, tokens_before/after, detail, view_id)
  │
  ▼ provider 拒绝（ContextOverflowError，可能带 reported_window）
RunLoop：overflow=True 再 compact 一次；视图明显变小（< 失败时的 95%）才重试一次，否则带 hint 抛出
```

- **core 只认协议。** `ContextPolicy.compact(req) -> ContextResult` 是唯一接口；`NoopContextPolicy` 关掉压缩。自定义阶段实现 `Stage.plan(body, ctx) -> bool`。
- **状态的归属在 runner。** `scratch` 是 runner 持有的 dict：随 checkpoint 的 `RunHead.context_state` 保存（可续跑），run 结束后写进 Session segment 的 `meta`，下一个 run 继承最新一段带状态的 segment。没有进程内缓存，也不写 Session 正文。

## 2. 窗口从哪来

完整链路见 `docs/{en,zh}/providers.md#context-windows`。设计要点：

- 窗口是 **(endpoint, model, deployment)** 的事实，不是模型名的事实。所以不内置"模型名 → 窗口"表（#499 删掉了），只信三个来源：显式配置、端点在溢出报错里给出的数字、`GET /models` 公布的数字。
- **报错里的数字只往下压。** 它是端点在执行限制，`min(配置/公布值, 学到的值)`；用户故意配小的窗口不会被抬高。学到的值按 `window_key(provider, model)` 存在 `CompactionState.learned_windows`，**只在当前 session 内**有效（跨会话共享被否决，见 §10）。
- **探测在进程内记忆。** `WindowResolver` 按 `(base_url, model)` 记住 `/models` 的答案；拿不到答案（连不上、超时、401/403、429、5xx）5 分钟后再问，不会把一次故障当成"不公布"。
- **窗口未知不是错误。** 主动压缩跳过，只靠溢出路径兜底；第一次溢出教会窗口，之后按真实值压缩。

## 3. 估算与校准

- `TokenCounter`：每条 entry 按 UTF-8 字节数 / 4 估算（CJK 约 0.75 token/字），图片、文件按固定成本；按 `id()` 记忆，长 transcript 每轮只新算新增部分。provider 自带 tokenizer（`TokenEstimator`）时用它。
- 工具 schema 单独计（`count_tools`），作为加法项，不进倍率——否则大工具集会把倍率顶到上限。
- **校准**：`ratio` 是钳在 `[0.5, 2.5]` 的 EMA（α=0.2），用 `last_input_tokens / last_view_estimate` 更新，两边都含 schema。实测各类文本收敛到 0.72–0.87，稳态误差约 1%（`docs/ratio-calibration.md`）。倍率按模型（`window_key`）分开：会话中途换模型时各用各的，刚换过来的那次不做校准（O3）。
- 各 adapter 把 `Usage.input_tokens` 归一成**完整** prompt 大小（Anthropic 的缓存读写量会加回去），否则开了 prompt cache 后倍率会塌到下限。
- 校准滞后一次调用。溢出重试时把 `last_input_tokens` 置空，避免拿上一轮的真实值去配这一轮更大的估算。
- **配对只用一次**：runner 把真实数交给一次 `compact()` 后立刻清空（`RunState.calibration_tokens`），只有这次视图真正发出去的那次调用能重新写入。所以手上的真实数总是对应最近一次压缩交出的视图；这个视图的估算是否在 state 里，只有 policy 自己知道（见下一条）。
- **跨 run**（O6）：run 正常结束时，最后一次调用的真实数和 `context_state` 一起写进同一个 segment 的 meta（`calibration`：`{"input_tokens", "view_id"}`）；下一个 run 从**同一个** segment 取出这两样，所以纯聊天（每轮一次调用）也会校准。
- **配对由 policy 核对**：`Compaction` 每交出一个视图，就生成一个随机 `view_id`，和估算一起存进 state，并通过 `ContextResult.view_id` 交给 runner。runner 把真实数和"发出的那个视图的 id"一起记下（跨 run 时写进 segment），通过 `CompactionRequest.last_input_tokens` / `last_view_id` 交回。`Compaction` 只有在请求带着 id、并且和自己 state 里的一致时才校准。请求里没有 id 一律跳过：如果照旧信任，第 5 轮 review 复现出同样的配错（倍率 2.5）；连"引入 id 之前的旧 state"也不例外，因为 runner 交出的真实数总是带着 id，没有 id 的数一定不是这个 policy 的视图（第 8 轮复现：升级后会配错一次）。代价是：wrapper 按字段重建 `CompactionRequest` 时如果不把 `last_view_id` 传下去，每个样本都会被跳过，整个会话都不校准（倍率停在 1.0，和 main 上的纯聊天一样）。所以第一次出现时会打一条 INFO 日志，文档也要求 wrapper 把它传下去（或用 `dataclasses.replace`）。
  - 为什么不让 runner 判断：同一个会话在两个 run 之间可以换 policy，这时 state 里的估算描述的是更早的视图。#509 的 review 先后试了三种由 runner 判断的办法，每种都被复现出配错，倍率顶到 2.4–2.5：
    1. "最后那次压缩写过 state"：挡不住只写自己 key 的自定义 policy；
    2. "policy 声明 `calibrates`"：两个都声明的 policy 来回切换照样配错；
    3. "同一个 policy 类才交"：挡不住包着不同内层 policy 的透传 wrapper。
  - 估算是谁写的、配哪次调用，只有 policy 自己知道，所以由它核对 id。
- 由 checkpoint snapshot 写成的 segment（已完成 run 的补写、web 停止、等待审批时停止）不带这个数，下一个 run 只是少一个样本；恢复后跑完的 run 走正常路径写 segment，照常带。
- **view injector 的条目不在估算里**（#510，决定不修）：它们在 `compact()` 之后才追加，真实数却包含它们，所以样本会把它们那一份算成估算误差。实测内置的三种（todo、后台进程、子代理）合计约 170 token，样本倍率在 3K 视图时偏高 3%，到 100K 只剩 0.2%；EMA 约 10 次调用就淡化早期样本，压缩做决定时基本只剩后者。偏高的方向反倒补上了预算没算注入条目的那一点。todo 也从每轮注入改成了久未更新才提醒（`Todo(remind_every=8)`），大多数调用不再有注入。注入条目如果有一天变大，正确的修法和工具 schema 一样：当作加性开销交给 policy 计入估算，而不是让乘性的倍率去吸收。

## 4. 水位与预算

`TokenBudget`（`tokens.py`）：

| 量 | 定义 |
| --- | --- |
| `usable` | `window − reserve_output_tokens`；reserve 不小于窗口时取半个窗口（小模型兜底）。在 Anthropic 方言上这是精确值：adapter 默认发送的 `max_tokens` 就等于这个 reserve（16384），端点按"输入 + max_tokens ≤ 窗口"拒绝，所以 17K 窗口只剩 616 是对的。OpenAI 方言默认不发 `max_tokens`，这时它只是余量 |
| `trigger_tokens` | `compact_at` 换算；低于它什么都不做 |
| `target_tokens` | `compact_to` 换算，且始终比 trigger 小 1 以上（保证有滞回） |

水位可以是比例（float）或绝对 token 数（int），绝对值会被夹到 `usable` 以内。滞回（85% → 60%）让压缩成为少数几次"爆发"，而不是每轮都改前缀——这直接决定缓存命中率。

## 5. 受保护尾部

`protected_tail_start`（`render.py`）算出 body 中第一个受保护的下标，所有阶段都不能动它之后的内容：

1. 从尾部往前累加，直到用完 `tail_tokens`（默认 `usable // 5`，或 `keep_recent_tokens`）。最新一条总是受保护。
2. **锚定**：最近一条用户消息在尾部之外时，只要"从它到结尾"不超过 2 倍尾部预算，就把它拉进来——当前请求不能被摘要掉。拉不进时（工具循环里用户消息很早），摘要的 "Session intent" 节会逐字引用它。
3. **成对安全**：向左扩到不会把工具调用和它的结果拆开的位置。
4. 在**渲染后**的 entry 上计量（已清理/卸载的按标记大小算）；**每个阶段改完都重算一次，只允许变宽**——本轮巨大的工具结果被卸载后，尾部能把它挤出去的用户消息重新收回来（#497）。

溢出路径上，单条超过 target 的工具结果会失去尾部豁免（`_oversized`），否则一条巨大的输出会让恢复不可能。

## 6. 阶段

默认顺序是"便宜的先来"，每个阶段到 target 就停：

| 阶段 | 做什么 | 成本 | 主要边界 |
| --- | --- | --- | --- |
| `OffloadToolResults` | 大结果（≥4000 字符）换成带预览的标记；配了 store 就把全文按内容摘要存档 | 免费（store I/O 尽力而为） | 最近 2 个结果和受保护尾部不动 |
| `ClearToolResults` | 旧结果换成一行 recall 标记（Anthropic `clear_tool_uses` 语义） | 免费 | 最近 3 个（溢出时 1 个），≤200 字符的不动（溢出时 0） |
| `SummarizeHistory` | 把"上次覆盖边界 → 受保护尾部"之间的内容折叠进滚动摘要 | 一次或几次 LLM 调用 | 预计节省 <10% 跳过；连续失败 3 次熔断（溢出路径仍尝试，作为半开探测） |
| `TruncateHistory` | 仅激进路径（溢出后，或发送前已超窗）：前面都压不下时，直接丢弃，留一条带累计计数的说明 | 免费，但丢信息 | 不越过锚点（最新用户消息）；放不下时才推到锚点 |

几个刻意的设计：

- **标记保留 `call_id` 和 `is_error`**，视图里的工具对永远合法。offload 标记用内容摘要做 recall 引用（store 跨 session 共享，`call_id` 只在 session 内唯一）。
- **摘要是增量的**：只把新的一段连同旧摘要交给 summarizer；分块上限是"可用窗口减去旧摘要"的一半，且同时受主模型和摘要模型窗口约束（摘要模型用自己的 provider 时，第一次折叠前会探测它的窗口）。折叠被拒、报错里点名了上限时，按做折叠的那个 provider 的 `window_key` 记进 `learned_windows`，把这一块重新切小、只重试一次；之后的折叠一开始就按它切。每块成功就立刻提交，中途失败不丢已有进度；分块只能结束在成对安全的位置。
- **摘要开始前先宣布，分块之间看取消**：第一次调用 summarizer 前调 `req.announce_compacting()`，runner 把策略放进 task，宣布后仍在进行就发一对 `ContextCompacting(active)`（先关闭，再出结果或抛错）。每个分块前检查 `req.cancel_token`，已取消就带着已提交的折叠返回，后续阶段也不再运行（否则溢出路径会把没摘要完的一段截断掉）；runner 在策略返回后、以及模型请求发出前各检查一次，抛 `RunCancelled`。v1.3.1 起还会取消策略所在的 task，进行中的那一次摘要调用当场切断（以前要等它写完，编辑重发也跟着等）：`Compaction` 退出时照样保存已提交的折叠，`CancelledError` 不计入 `summary_failures`。
- **摘要最多占可用窗口的 1/4**，超出按失败处理；从大窗口带过来、在小窗口放不下的旧摘要会从头重做。
- **截断复用摘要的覆盖边界**：被丢弃的一段记成一条"摘要"，渲染、指纹、成对安全全部沿用摘要的逻辑；之后成功的折叠会用真正的摘要替换这条说明。

## 7. 溢出路径

provider 拒绝后，`overflow=True` 再压一次。关键问题是**这次溢出能不能用估算解释**（#497）：

| 情况 | 判断 | 预算 | 尾部 |
| --- | --- | --- | --- |
| 估算可信，只是窗口未知或报大了 | 估算 > 已知窗口（通常就是报错给出的）的 `usable` | 按真实窗口的常规 `compact_to` | 常规 |
| 估算本身错了 | 窗口未知，或估算 ≤ `usable` 却还是溢出 | 按失败 prompt 算，目标压到其 25%（多压，留余量） | 收紧到 10% |

两种情况下各阶段的溢出专用手段都开着：卸载或清理受保护的超大结果、清理放宽（`keep_last=1`、`min_chars=0`）、截断；摘要也跳过熔断和"节省不到 10% 就跳过"。它们一直用到目标为止——目标留出的余量（常规 60%）正是估算误差的缓冲。

> **试过、放弃的做法：** "溢出专用手段只用到放得下（`usable`）为止"。初衷是不卸掉 agent 刚拿到的结果、不在放得下时截历史，但它没有余量：估算差 3%，停在 `usable` 的视图就会再次被拒，runner 的一次重试也救不了（#504 第 4 轮 review 复现）。同一问题的四轮 review 都来自这个门槛，最后改成下面"发送前先跑普通一遍"，从顺序上避免过度压缩，而不是给溢出手段设上限。

为什么要分开：25% 的力度是为"计数不可信"准备的。冷启动时计数是对的，套用它会把本来放得下的内容（比如刚粘贴的文档）摘要掉——这是 #497 三轮 review 的共同根源。

**发送前就一定超窗**（窗口已知，起始估算超过**窗口本身的 1.4 倍**，`_CERTAINLY_OVER`）时不等 provider 拒绝，按上表第一行的预算压缩，分两遍。两个门槛的理由：

- **窗口而不是 `usable`**：两者之间发出去会不会被拒，取决于请求带的 `max_tokens`（Anthropic 方言默认发 16384，会被拒；OpenAI 方言默认不发，能过）。
- **再乘 1.4**：这里的判断只靠估算，而 bytes/4 在倍率校准之前会把英文高估到约 1.39 倍（`docs/ratio-calibration.md`：收敛到 0.72）。漏判一次只多一个被拒的请求，照旧恢复；误判却会卸掉一个本来放得下的结果——#504 第 5 轮 review 复现：新会话里估算 105K、实际 84K 的结果被卸载，而 main 原样发出去成功了。所以门槛偏向发送。这个余量是按原始 bytes/4 的高估定的，所以判断时校准倍率只许把估算往下调（`min(ratio, 1)`）：被日志、哈希这类密集内容抬高到 1.6 的倍率，换来一段散文时会高估 1.6/0.72 倍，越过余量（第 6 轮 review 复现）。真正被低估的内容只是退回"发出去、被拒、恢复"。按列对齐的工具输出（psql 表格、`ls -l`、`ps`）看起来像会被高估的内容，实测在 DeepSeek 上反而被低估（估算/实际 0.56–0.87），方向是安全的；`test_live_padded_tool_output_stays_within_the_pre_send_margin` 会持续检查这一点。

两遍是：

1. **先跑一遍普通手段**（和平时的主动压缩一样）；跑完不超过窗口就发送。
2. **仍超过窗口，再跑一遍溢出专用手段**——就是 provider 拒绝后本来会跑的那一遍：同样的预算，压到同样的目标。

所以这条路径的结果和"先发送、被拒、再压缩"一样，只是省掉了那次被拒的请求；不会比以前多丢内容，也不会多失败一次。顺序很重要：offload 是第一个阶段，如果一开始就解锁溢出专用手段，它会抢在 clear、summary 之前卸掉本轮刚拿到的结果——哪怕清掉几个旧结果就放得下（review 复现：40K 窗口，24 个旧结果加一个 26K 的新结果，原样保留新结果只需清理旧的）。更糟的是，模型召回这个结果时，召回结果又是最新的一条、又超窗、又被卸载，永远读不到。例外：如果连理想的普通压缩都救不了——只剩 system、工具 schema 和受保护尾部时仍一定超窗，通常是本轮一个远大于窗口的结果——就直接跑第二遍，省掉一次注定白做的摘要调用。尾部之前的一切都算可以去掉，带过来的旧摘要也算（放不下时会从头重做；第 6 轮 review 复现过只算未摘要部分的误判）。

这也让配置的 `context_window` 成了发送前就守住的上限：故意配得比真实窗口小（为了省钱），超出它的视图以前会原样发出去、被 provider 接受，现在会在发送前按溢出处理。

runner 只重试一次，并且只在重建的视图明显更小时重试（同样大小的 prompt 必然再被拒）。重试仍失败就抛出 `ContextOverflowError`，hint 说明是最新消息太大还是该开新对话。

## 8. 不变量（改代码前逐条核对）

1. **view-only**：不改 `req.entries`、不写 Session。坏的压缩只会影响一次模型调用。
2. **单调**：已清理的不恢复，摘要覆盖只增长；任何阶段都不能"撤销"决定。这是前缀稳定、缓存命中的前提。
3. **成对安全**：视图里不能出现找不到调用的工具结果。覆盖边界、分块边界、截断边界都必须落在 `pair_safe_cuts` 为真的位置；加载时发现边界切在工具对中间，就往前回退。
4. **当前请求不被吞**：最新用户消息在受保护尾部内（放得下时），或被摘要逐字引用；截断永远不越过锚点。
5. **决定按 `call_id` 引用，且只对唯一的 id 生效**：会复用 id 的 provider（`call_0`）上，重复的 id 不做决定，失效的记录在加载时清掉。
6. **状态可丢**：`CompactionState.load` 对垃圾、缺键、旧版本一律返回新状态；摘要指纹不匹配就重置摘要，按 `call_id` 的决定保留。
7. **阶段不抛异常**：失败就记日志、返回 False。溢出路径上一个逃出来的异常会顶替原本的 `ContextOverflowError`，误导用户。
8. **窗口只往下压**：报错学到的窗口只能把配置/公布值压低，不能抬高。
9. **发送前的激进压缩不比"发出去被拒"更差**：只有估算超过窗口本身的 1.4 倍才算"一定被拒"；先跑普通一遍，仍一定被拒才跑溢出那一遍，而那一遍和被拒后的那一遍完全相同。
10. **校准样本必须是同一个视图的两面**：真实数和估算只有在 `view_id` 一致时才配对。宁可少一个样本，也不能配错：配错一次就可能把倍率顶到上限，之后每次估算都偏大，导致过早压缩，而压缩的决定是粘性的，不会撤销。

## 9. 候选优化

按"收益 / 成本"排序。都还没做；每一项落地前单独开 PR 并补测试。

**O1　不发注定失败的请求 —— 已完成。** 以前主动路径跑完后，即使估算仍超过已知窗口的 `usable`，也照样发出去，由 provider 拒绝后再走溢出路径。实测：128K 窗口、本轮一个约 150K token 的工具结果，主动路径先做了一次（不必要的）摘要调用，然后把 150K 发出去，必然失败。现在起始估算超过窗口 1.4 倍（一定超窗）时按"估算可信"那一行（§7）压缩，先普通手段、不够再用溢出专用手段。本轮结果远大于窗口时（比如约 300K token 进 128K 窗口）只卸载那个结果、不调用摘要，第一次就发得出去，runner 那一次重试留给估算真的出错的情况。本例的 150K 不到 1.4 倍，仍走"发出去、被拒、恢复"，和以前一样。
**O2　摘要模型溢出后学窗口 —— 已完成。** 即 #501：摘要模型单独配置、端点又不公布窗口（OpenAI 官方）时，分块会超过摘要模型的窗口，每次折叠都被拒、熔断、最后靠截断丢历史。现在折叠调用的 `ContextOverflowError` 带了 `reported_window` 时，按做折叠的 provider 的 `window_key` 记进 `learned_windows`（随 session 持久化），把这一块切小重试一次；报错不带数字、或切小后仍被拒，照旧算一次失败。半实测：真实 DeepSeek 摘要，外面包一层 16K 上限的端点，一次被拒后分四块折完，埋的事实保留。

**O3　校准倍率按模型分开 —— 已完成。** 以前 `learned_windows` 按 `(endpoint, model)` 分开存，`ratio` 却是整个 session 共用一个：同一会话里换模型（web 的按对话切换模型、handoff 到别的 provider）后，前几轮用的是另一个 tokenizer 的倍率，偏低时可能导致一次溢出，偏高时过早压缩。现在 `CompactionState` 记下 `ratio` 属于哪个 `window_key`（`ratio_key`），换模型时把旧的存进 `ratios`、取回这个模型自己的（没见过就从 1.0 开始），并丢掉这一次的校准配对——它的真实 token 数来自另一个模型。没有 `ratio_key` 的旧状态直接认定属于当前模型，和以前一样；不升状态版本（升版本会丢掉所有会话的摘要和决策）。最多保留 8 个其他模型的倍率。

**O4　利用 prompt cache 做摘要（潜在高收益，大改动，先测量）—— 暂缓，见 #503。** 现在的摘要调用把要折叠的一段转成纯文本，放进一个全新的对话发出去，不命中任何缓存。在昂贵模型上折叠几十万 token 时，这是压缩的主要成本。另一种做法：沿用当前视图的前缀（system + tools + 视图到覆盖边界），后面追加一句"请总结"，就能命中上一轮写下的缓存。难点：分块（一段比窗口还大时没法沿用前缀）、tools 要逐字一致才算同一前缀、各 provider 的缓存规则不同、摘要模型单独配置时用不上。先在真实会话里量一下摘要调用占总成本的比例，再决定。

**O5　文档与注释的漂移（必做，零风险）。** #497 之后，`stages.py` 里有几处注释仍说"溢出预算按失败 prompt 算"（现在只有估算不可信时才这样）；`architecture.md` 说熔断是"每个 run"的（实际随 scratch 跨 run 保留），阶段列表里也没有 `TruncateHistory`。随本文一起修正（#502）。

**O6　跨 run 校准 —— 已完成（#507）。** 实测 O3 时发现：新 run 的 `last_input_tokens` 从 `None` 开始，一个 run 最后一次调用的真实 token 数在 run 边界丢了，所以倍率只在 run 内部（工具循环的多次调用之间）校准；纯聊天每轮只有一次调用，倍率一直是 1.0。对 DeepSeek 这类被 bytes/4 高估的 tokenizer，压缩会早触发（约实际 60% 时）；对被低估的内容则晚触发、多一次被拒。现在 run 正常结束时把最后一次调用的真实数写进 segment meta，和 `context_state` 放在一起，下一个 run 从同一个 segment 取出：带过来的 `last_view_estimate` 描述的正是那次调用的视图，配对有效；换模型由 O3 处理。配对的有效性由 `view_id` 保证：真实数总是和它测量的那个视图的 id 一起传递，`Compaction` 只在 id 与自己 state 里的一致时才校准，所以换 policy、wrapper 换内层 policy 都只会少一个样本（runner 侧的几种判断办法为什么不行，见 §3）。runner 在把真实数交给 `compact()` 之后立刻清空它，最后一次调用的视图没有 id 就不带出 run。只覆盖走正常路径写 segment 的 run（包括恢复后跑完的）：恢复后的第一次调用拿不到数（checkpoint 里的数不一定对应 state 里的估算）；已完成 run 的补写、web 停止、等待审批时停止，这几种 segment 由 checkpoint snapshot 写成，snapshot 不带这个数。为一个样本改 snapshot 结构不值得。

## 10. 已知限制与不做

已知限制（都是现有行为，暂不改）：

- **工具循环中途，本轮用户消息超过可用窗口约 40%**（例如粘贴 50K token 的文档），锚定额度不够，会被摘要掉，只在 "Session intent" 里留一段引用。要改就得调整整体的锚定策略，正常路径和溢出路径一起改。
- **摘要只看文字**：被折叠的历史里的图片只剩 `[image]` 占位。本轮的图片在受保护尾部内，不受影响。
- **发送前的判断只靠估算**：1.4 倍的余量覆盖原始 bytes/4 的高估，而且判断时倍率只许往下调，所以偏大的倍率不会再引起误判；剩下的是本身就被 bytes/4 高估超过 1.4 倍的内容（实测最多约 1.39 倍）。换模型带来的偏大倍率已由 O3（按模型分开存倍率）消除。
- **窗口报小了就会被当成上限**：发送前的判断用的是已知窗口，不管它来自配置、`/models` 还是一次溢出。端点报得比实际服务的小（或者学到的窗口过时了，比如本地模型换了更大的上下文重新加载），一个超过它 1.4 倍、其实放得下的结果会在发送前被卸载。正常路径本来就按这个窗口压缩，所以这只在"报小 + 单个结果超过 1.4 倍"时才多丢东西。
- **`recall_tool_result` 不分页**：被卸载的结果召回时原样返回全文；如果它本身就比窗口大，召回结果会被再次卸载，模型只能看到预览。读超大输出需要工具自己支持分段（比如带行号范围的文件读取）。
- **绝对水位大于真实窗口**时会被夹到 `usable`，压缩目标没有余量，正常路径会频繁触发。属于配置错误，不加专门处理。

不做：

- **运行时拉模型目录**（models.dev、LiteLLM）：给核心加网络依赖，而且按模型名查，和"窗口取决于部署"矛盾。需要的人在用户侧查一下，把结果传给 `Compaction(context_window=...)`，十来行代码。
- **跨会话 / 落盘记住学到的窗口**：`(base_url, model)` 区分不了同一网关后面的不同凭据和路由；一次解析错误会污染所有会话，而且偏小的窗口永远撞不到溢出、不会被纠正。没有任何同类项目这样做。
- **压缩时改写 transcript 或 Session**：违背 view-only，也会让续跑和审计失去依据。

## 11. 测试地图

| 关注点 | 位置 |
| --- | --- |
| 流水线端到端（触发、滞回、溢出、学窗口、冷启动、当前请求保留） | `tests/context/test_pipeline.py` |
| 各阶段边界（分块、熔断、截断锚点、超大结果、摘要模型窗口） | `tests/context/test_stages.py` |
| 渲染、成对安全、受保护尾部 | `tests/context/test_render.py` |
| 状态加载容错、指纹 | `tests/context/test_state.py` |
| 窗口来源（报错解析、`/models`、探测记忆与冷却） | `tests/providers/test_windows.py`、`tests/runtime/test_context_window_discovery.py` |
| 校准收敛（需要真实端点） | `tests/context/test_live_context.py`、`docs/ratio-calibration.md` |
