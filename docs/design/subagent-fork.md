# 子代理的第二种：fork

> 状态：设计稿，astra 审过三轮、Copilot 一轮（见文末）；第 1 期（core）已实现（v0.9.342），第 2 期（web）未实现 · 2026-12-02 · 范围：core（`plugins/subagents.py`、`runtime/loop.py`、`run_context.py`、`checkpointer.py` 各一小处）；web（`subagents.py`、`supervisor.py`、`default.py`）。
>
> 行号指向 `main`（`f21c90bf`，v0.9.341）。

## 结论

`spawn_subagent` 现在只有一种子代理：白纸，只看得到任务说明。加第二种，**fork**：子代理从父对话此刻的完整上下文出发，再接一条任务说明。由模型在每次 spawn 时选。

fork 的定义：**同一个 agent、同一份记录的副本、外加一条禁用若干工具的 guardrail**。

它保证的是一件事：fork 拿到的记录，与父代理发出 spawn 的那一轮之前的记录逐条相同。因为不另造 agent、不改工具列表，它的第一个请求通常还能读到 provider 的缓存，但这一点是尽力而为，不是保证（§6）。

其余全部沿用现有机制：后台运行、报告回送、`wait` / `send_to` / `cancel`、web 里的任务对话。这是增量，不是重构。

## 为什么要

| | 白纸 | fork |
| --- | --- | --- |
| 子代理看到的 | 只有任务说明 | 父对话到此为止的全部内容 |
| 任务说明 | 必须自成一体，写漏了就丢信息 | 可以很短 |
| 第一个请求的成本 | 小，但全是新 token | 大，但前缀通常读缓存 |
| 适合 | 独立的工作；评审、核对等需要独立判断的工作 | 依赖父对话已有结论的工作；从同一起点并行分出的几路 |
| 不适合 | 需要大量背景才能做对的工作 | 需要第二意见的工作（它继承父对话的假设和偏差） |

Claude Code、Codex、deepagents 都有这两种，并且都由模型按次选择。

## 设计

### 1. 工具参数

`spawn_subagent` 加一个可选参数 `context`，取值 `"fresh"`（默认）或 `"fork"`。什么时候用哪种，写在这个参数的说明里。`prompt` 现有的说明"它看不到别的"改成只对白纸成立的说法。

- fork 永远是当前 agent 自己，与 agent 目录无关。`context="fork"` 时不能给 `agent`，给了就拒绝并说明；目录里有多个 agent 时，`agent` 只在白纸时必填。
- 插件加一个字段 `fork: bool = False`。关着时参数不出现，行为与现在完全相同。
- 这个字段同时是对 `run_child` 的声明：设了自定义 `run_child` 又把 `fork` 打开，就是承诺它会处理 `ChildSpec.seed`（§4）。没有"悄悄退化成白纸"这条路。

### 2. fork 点

fork 拿到的记录截止到**发出这次 spawn 的那一轮模型调用之前**，也就是父代理上一次请求时看到的内容，不含本轮的回复和工具调用。

- 截在轮次边界上，没有未配对的工具调用，不需要给 `spawn_subagent` 自己和同一轮的其他调用补假结果。
- 这正是上一次请求的内容，压缩状态与它一一对应（§3）。
- 同一轮里发出的几个 fork 拿到的记录完全相同。

代价是 fork 看不到父代理本轮说的话。任务说明本来就是本轮写的，够用。

### 3. core 的接缝

fork 需要两样只有 run 循环才知道的东西：本轮从哪里开始，和此刻的压缩状态。

- `RunState` 记下每次模型调用之前记录的长度（mailbox 的消息收进来之后、模型输出之前）。
- `RunContext` 加一个内部入口（与 `_tracer` 同一类，不属于公开面），一次返回从这里接着跑所需要的东西：本轮之前的正文、压缩状态的深拷贝，以及父 run 的 `extra_instructions` 和 run 级上下文策略（没有就是空）。
- 正文不含 run 循环自己加的系统提示；调用方自己放在开头的 system 输入保留。哪一个是 run 循环加的，只有循环知道（`system_head_len`），所以切片在循环这边做。

边界不能从记录的形状反推。调用方可以传入以助手文本结尾的开场消息，它和模型本轮的输出连在一起，形状上分不开。

边界随模型输出一起写进检查点（一个相对于 `run_start` 的整数，和已有的 `candidate` 一样放在 `output_step` 里，`checkpointer.py:95`）。run 恢复后会先把上次没执行的工具调用跑完，其中可能就有一个 fork。这不只发生在进程中断时：同一批里前一个调用等审批等到 run 挂起，后面的 fork 也会留到恢复后才执行。有了这个整数，恢复前后 fork 的行为完全一样，不需要另一条"恢复后拒绝"的路。

压缩状态必须带上。它记录了哪些工具结果已清除、哪一段已被摘要（`context/state.py:36`），渲染是它和记录的确定函数。不带的话，fork 会重新做压缩决定，上下文很长时可能直接超窗。状态里的引用是 `call_id` 和从正文开头算的偏移（`context/render.py:37`），换一个 session 仍然有效。校准用的 token 计数不带，fork 的第一次调用少一个校准样本。

### 4. 子代理怎么启动

core 里（`_run_inline`，`plugins/subagents.py:697`）：

1. 新建一个 `InMemorySession`，把正文作为一个 segment 写进去，`meta` 里带压缩状态。
2. `Runner.run(ctx.agent 加上 guardrail 的克隆, [任务消息], session=…)`，带上入口给的 `extra_instructions` 和上下文策略。run 循环照常从 session 读历史、取最新 segment 的压缩状态（`loop.py:841`），不需要改。

任务消息是一条 `origin="agent"` 的用户消息，由固定的开头加模型写的任务说明组成。开头只陈述事实：以上是你和父代理共有的上下文；父代理在另一边继续，看不到你做的事，只看得到你最后一条消息；你不能创建或管理子代理，也不能转交对话。

`ChildSpec` 加两个字段：

- `context`：`"fresh"` 或 `"fork"`。每一段任务 run 都带，包括继续一个已结束的任务。
- `seed`：§3 那个入口返回的整包东西（正文、压缩状态、`extra_instructions`、run 级上下文策略）。只在 fork 第一次启动时有，其余时候是 `None`。

`run_child` 只拿得到 `ChildSpec`，拿不到父 run 的 `RunContext`，所以这四样必须都在 `seed` 里，由 `run_child` 原样交给子 run。

在 `lovia web` 里，后两样的情况不同：

- `extra_instructions`：supervisor 不给 run 传，`seed` 里总是空的。
- 上下文策略：supervisor 给每个 run 都传服务器级的那一个（`create_app(context_policy=...)`，`web/supervisor.py:1095`），所以 `seed` 里可以不为空。fork 的 run 同样经过 supervisor，自动拿到同一个，不靠 `seed` 转交。

要自己转交这两样的，是不经过 supervisor 的 `run_child`。

fork 的种类不另外持久化：`context="fork"` 就在那次 spawn 调用的参数里，继续一个已结束的任务时（`_recall`，`plugins/subagents.py:894`）从记录里读回来，重新得到同一个带 guardrail 的克隆。

输出格式：fork 是 `ctx.agent` 的克隆，带着 agent 自己的 `output_type`，和今天自克隆出的白纸子代理一样。父 run 在调用时另外指定的 `output_type` 不传给 fork。

### 5. fork 不能做什么

fork 的工具列表必须和父代理一样，所以不能像白纸那样去掉插件。改为给克隆出的 agent 加一条 tool guardrail，按名字拒绝。guardrail 不进提示。被拒绝的调用得到一条说明，run 继续。

| 谁加 | 拒绝的工具 | 原因 |
| --- | --- | --- |
| core | 插件自己的四个工具 | 不递归；fork 的记录里有父对话的 spawn 调用，`send_to_subagent` 会从记录里认出它们 |
| core | 所有 handoff | 转交之后生效的是目标 agent 的 guardrail，限制就没了；白纸本来也去掉了 handoff |
| web | Scheduling 插件的全部工具（`schedule_run`、`list_schedules`、`cancel_schedule`、`start_session`）、记忆写入、`ask_human`、`show_chart` / `show_table` / `show_html` | 与白纸子代理没有这些工具的理由相同（`web/builder.py:509`） |

`start_session` 要单独说一句：它不是定时，而是立刻用注册的 agent 开一个新对话，来源是 `spawn:`（`web/scheduling.py:423`），不带任何限制。漏掉它，fork 就能借它开出一个不受限的 agent。

fork 因此不能再 spawn，深度固定为一层。其余照常可用，包括 MCP 工具、Skills、Todo，以及 web 里 Introspection 的跨对话读取。也就是说 fork 在这几项上的能力和主助手相同，比 `default_app` 的白纸子代理多。

**web 里 guardrail 只加给 fork 的 run，按 run 的来源认，加在 supervisor 的入口。** web 恢复一个 run 时，有三条路会用注册的那个 agent 而不是当初的克隆：进程重启后回答审批（`web/waiting.py:161`）、继续一个被中断的 run（`web/waiting.py:287`）、以及重启后打开任务对话时页面自动接上（`web/api/chat.py:693`）。只在启动时给克隆加 guardrail 的话，fork 恢复后限制就没了。

三条路都经过 `supervisor.start_resume`（`web/supervisor.py:1808`），新 run 都经过 `supervisor.start`。fork 的 run 用一个认得出的来源：`subagent:<session>:fork`，由 `run_child` 按 `spec.context` 写。规则定在这两个入口：来源是 fork 的，就给传进来的 agent 加上这条 guardrail。`start` 看传入的来源；`start_resume` 看原来那条 run 记录的来源，它本来就读这条记录，而调用方传的来源默认是 `"user"`，不能信。来源本来就记在 run 记录里，不用新增持久化；现有两处按前缀 `subagent:` 做的判断（`web/notify.py:271`、`static/js/sessions.js:249`）照常成立。

白纸子代理的 run 不加。配置进目录的 agent 可以有自己的 handoff，甚至自己的 Subagents 插件，web 的接线明确支持这种嵌套（`web/subagents.py:381`）。给所有 `subagent:` 的 run 都加，会让它们突然不能转交、不能再 spawn，违背 §1 "关着时行为与现在完全相同"。

工具之外还有两处插件行为，guardrail 管不到：

- **Memory 在 run 结束时归档这个 run 说过的话**（`plugins/memory/plugin.py:1168`）。fork 带着 Memory，所以它的 run 会被归档。不处理，见"待定"第 3 项。
- **Todo 会从记录里恢复父对话的计划**（`plugins/todo.py:245`）。fork 看到的是父对话的计划，可以在自己的对话里改，父对话不受影响。不处理。

用户直接在任务对话里发消息时，run 的来源是 `"user"`，跑的是注册的那个 agent，不带这些限制。白纸任务今天就是这样。

### 6. 缓存：尽力而为

fork 的第一个请求与父代理上一次请求，在这些部分通常相同：

| 组成 | 通常相同的原因 | 什么时候不同 |
| --- | --- | --- |
| 工具列表 | 同一个 agent、同一组插件，各自在子 run 里重新 `setup` | MCP 服务器在两次发现之间变了或连不上 |
| 系统提示 | 同一个 agent、同一个工作区根目录和权限模式 | 父对话期间记过新的记忆（父 run 钉着旧的 Notes，`plugins/memory/plugin.py:827`）；项目指令或 Skills 在磁盘上被改过；跨了一天；部署方的动态指令用了 session id |
| 历史 | 同一份正文加同一份压缩状态 | 任务消息让上下文越过压缩阈值时，fork 会在第一次调用前再压缩一次 |
| 模型 | `ctx.agent` 的克隆带着发起 spawn 的那个 run 实际用的模型；web 把它记在任务对话上，后续各段沿用 | 不会不同 |

历史之后的部分本来就不同：父代理上一次请求的末尾可能有插件注入的提醒，fork 那里是任务消息；各 provider 适配器放缓存断点的位置也不一样（`providers/anthropic.py:246`）。所以能命中的是"到最后一个断点为止的前缀"。

不相同的后果只是这一次请求按全价计费，功能不受影响。所以不为了凑齐前缀去冻结系统提示或传递父 run 的渲染结果。

保证的只有一条：fork 的 session 里那份正文，与父代理本轮之前的正文逐条相同。测试钉三件事：

- 上面这条保证。
- 在压缩阈值以下、两边都没有注入条目的夹具里，fork 第一次调用的视图去掉末尾的任务消息后，等于父代理上一次调用的视图。再加一个任务消息恰好越过阈值的用例，确认 fork 能正常压缩并继续。
- 工具列表的名字和顺序相同。

比较的是渲染后的条目，不是 provider 的请求体。

### 7. web

正文在 spawn 调用里就定下来了（`ChildSpec.seed`），web 只负责把它写进任务对话，不再回头去读父对话的 session。这一点要紧：`run_child` 是后台跑的，中间还要等部署方的钩子，父 run 可能在这期间结束并把发出 spawn 的那一轮写进 session；这时再去复制"父对话已完成的部分"，就会把本该排除的内容带进来。

- `seed` 里的正文整体作为一个 segment 写入，`meta` 带压缩状态。
- 父对话的界面数据（图表、表格，`chat_ui_data`）按对话整份复制过来，继承的卡片才有内容可画。多带了 spawn 之后才产生的也无妨，没有卡片引用它们。
- 顺序和 `store.fork` 一样（`web/store.py:1298`）：先写到一个还没人知道的新 id 下，写完再插入让对话存在的那一行；中途失败就清掉。不会出现只写了一半的任务对话。

继承来的 segment 不带任何标记，任务对话的存储里没有"fork"这个概念。合成一个 segment 的代价是，继承的历史不带父对话每个 run 各自的时间和压缩提示。它是背景，不追求和父对话显示得一模一样。

**任务对话里照常显示继承来的消息**，和用户自己 fork 出来的对话一样。这样现有的读者（实时和恢复的镜像、分页、rewind 的序号映射、导出、`read_chat`、文件面板的回放）都不用知道 fork 的存在。任务消息那个气泡就是分界。

带来的可见差别，都接受：

- 文件面板把父对话改过的文件也列在任务对话里。它们确实在这个任务的上下文里。
- 父对话里的图表和任务卡片在任务对话里也出现。任务卡片上的"查看任务"按当前对话的子任务去找（`static/js/background.js:121`），在这里找不到，会提示任务已不在。
- 用户可以在任务对话里 rewind 到继承来的消息。这是用户自己的操作，结果和在一个 fork 对话里 rewind 一样。
- 父代理给一个任务发后续消息时，web 会先看任务对话有没有历史，没有就拒绝，因为那说明任务本身被输入 guardrail 挡掉了，光有后续消息不成任务（`web/subagents.py:233`）。fork 一开始就有历史，所以这种情况下后续消息会被接受。它带着父对话的上下文，接得住。

不需要新做的：附件目录的 id、标题、审批的归属、上下文占用的圆环，任务对话现在已经继承或自己算对了。工作区根目录和权限模式也是。

存储：每个 fork 复制一份父对话的记录。父对话很长时这是 fork 的主要磁盘成本，随任务对话一起删除。

`default_app()` 在第 2 期把 `fork` 打开。它的 Subagents 带一个单项的 agent 目录（`web/builder.py:529`），白纸仍然是那个去掉了几个插件的子代理，fork 是主助手自己。

### 8. 不变的部分

报告的格式和送达、`wait_subagents`、`send_to_subagent`、`cancel_subagent`、并发上限、预算和轮数上限、web 里的审批托盘、模式级联、停止、唤醒，都不区分白纸和 fork。

fork 可以写文件，和白纸一样受继承来的工作区策略约束。并行的 fork 改同一个文件没有额外保护：stale 检查按各自的 workspace session 记基线，只拦得住"读过之后被别人改了"的情况。

## 分期

| 期 | 内容 | 规模（含测试） |
| --- | --- | --- |
| 1 | core：参数、轮次边界（含检查点）、`RunContext` 入口、seed session、guardrail、测试 | 约 200 行 |
| 2 | web：写入继承的 segment 和界面数据、fork 的来源标记和 supervisor 入口的 guardrail、任务对话记下模型、`default_app` 打开 | 约 200 行 |

第 1 期之后 `fork` 默认关着，web 不受影响。

## 不做

| 方案 | 理由 |
| --- | --- |
| fork 点放在本轮之后，给未完成的工具调用补占位结果（Claude Code 的做法） | 要伪造结果并处理同一轮其他调用的配对；多共享的缓存只有本轮回复这一小段 |
| 保证前缀逐字节相同（冻结系统提示，或把父 run 渲染好的提示传给 fork） | 要给 run 循环加"用现成的系统提示启动"这条路；不相同的代价只是一次全价请求 |
| 在任务对话里隐藏继承来的消息 | 要给所有读 segment 的地方加同一套"可见 segment"的投影，rewind 的序号还要重新映射。初稿是这么写的，astra 指出读者有八处以上 |
| fork 引用父对话的记录而不复制 | 要给 store 加"segment 指向别的对话"的概念，删除、rewind、fork 都要跟着改 |
| 目录里的其他 agent 也能 fork | 系统提示、工具、模型都不同，只剩"把全文当背景塞过去"，那是另一个功能 |
| 只继承最近 N 轮（Codex 的 `fork_turns`） | 想要少量背景就用白纸并写进任务说明 |
| fork 再 spawn | 各家都禁止 fork 再 fork；一层够用，也免去任务树的归属问题 |
| 从记录的形状反推 fork 点 | 调用方传入的以助手文本结尾的开场消息会被一起切掉（astra 第 2 轮） |
| 恢复后不认 fork，拒绝并让模型重发（不把 fork 点写进检查点） | 自审时曾这么改。astra 第 3 轮指出它比想的常见（任何一次挂起都会走到），而且 spawn 本身要审批时会反复拒绝。一个整数比一条要单独说明和测试的路简单 |
| 按 segment 复制父对话已完成的部分 | 复制发生在 spawn 之后，父 run 可能已经把那一轮写进去了（§7） |
| 给继承来的 segment 打标记 | 用得上它的只有两处小差别（§7 的后两条），都可以接受；不打标记，存储和接口就都不用知道 fork |
| 给插件一个"我在子 run 里"的通用标记 | 目前只有 Memory 的归档可能用到，而它是否要区分还没定 |
| 由框架判断该用哪种 | 判断依据是任务的性质，只有模型知道 |

## 待定

1. **默认开还是关**：文档按 astra 的建议写成 core 默认关、`default_app` 在第 2 期打开。我原先倾向默认开，理由是关着的功能没人用。两种都说得通。
2. **任务对话里显示继承的消息**（§7）：这是界面上的取舍。显示最省事；如果实际看起来太乱，再加一条分界线，仍然不隐藏。
3. **fork 的 run 要不要进 Memory 的归档**（§5）。`default_app` 的白纸子代理不带 Memory，注释里的理由是"任务的记录不是用户的记忆"。fork 带着它，三种处理：
   - **不处理，照常归档**（建议）。归档的是这个 run 自己说过的话，也就是 fork 做的工作，它确实是助手为用户做的事。`start_session` 发起的对话今天也是由 agent 开头、照常归档的，两者一致。零代码。
   - Memory 按 run 开头那条输入的 origin 判断，来自 agent 就不归档。简单，但 `start_session` 发起的对话的第一个 run 也会跟着不归档。
   - 只对子任务的 run 不归档。最准确，但 Memory 看不到 run 的来源，要么给它加开关并在克隆时换掉实例，要么加一个通用的"子 run"标记。

## 评审记录

**Copilot（#615，2026-12-02）。** 采纳：§4 说 web 的 supervisor 不传上下文策略，不对，它给每个 run 都传服务器级的那一个。设计不变，改正这句话。

**Copilot（#614，2026-12-02）。** 三条都采纳；改后的内容没有再审，留给实现 PR 的代码评审。

- guardrail 加给所有 `subagent:` 的 run 会误伤配置进目录的白纸子代理，它们可以有自己的 handoff 和 Subagents 插件。改为只加给 fork，用来源 `subagent:<session>:fork` 认（§5）。这个问题出在第 2 轮之后加的"不分白纸和 fork"，astra 三轮都没有指出。
- web 的拒绝列表写的是"定时任务"，没有点名 `start_session`，而它会立刻开出一个不受限的 agent。改为列出 Scheduling 插件的全部工具（§5）。
- `ChildSpec` 只加了正文和压缩状态，自定义的 `run_child` 拿不到 `extra_instructions` 和上下文策略。改为一个 `seed` 字段装整包，另加 `context` 说明这段 run 是不是 fork（§4）。

**astra 第 3 轮（2026-12-01）。** 一个阻断项，两处修正，都已改；改后的这三处没有再审，留给实现 PR 的代码评审。

- 恢复 run 还有第三条路（重启后打开任务对话），不经过 `waiting.py`。guardrail 改为加在 supervisor 的两个入口，按 run 记录的来源（§5）。
- "恢复后拒绝 fork"比自审时估计的常见，还有反复拒绝的情况。它建议保留并写明限制；这里改回把边界写进检查点（§3）。
- web 复制父对话时父 run 可能已经结束。改为只写 spawn 时定下的正文，不再读父对话的 session（§7）。
- 它确认：不打标记可以；两处可见差别可以接受；待定三项同意文档里的建议。

**自审（2026-12-01，按"健壮、优雅、不过度设计"）。** 第 2 轮之后砍掉：继承 segment 的标记，以及靠这个标记做的两处判断（§7）。它们只服务很窄的情况，却要动历史接口和页面。当时还砍了 fork 点的检查点字段，第 3 轮后恢复。

**astra 第 2 轮（2026-12-01）。** 采纳：

- fork 点不能从记录的形状反推，改回由 run 循环记录并写进检查点（§3）。
- web 恢复 run 的两条路会丢掉 guardrail，改为按 run 的来源在启动和恢复时都加（§5）。
- 复制父对话要在任务对话出现之前完成（§7）。它建议给继承的 segment 打标记，自审时去掉。
- "视图相同"只在压缩阈值以下成立，保证收窄为正文相同（§6）。
- 继承来的任务卡片的"查看任务"会找不到任务（§7）。记为可接受的差别。
- 写明 fork 的输出格式，以及它比白纸子代理多出的能力（§4、§5）。
- Memory 按 origin 判断会连带影响 `start_session`。这一项不再直接定，改列三种处理进"待定"。

**astra 第 1 轮（2026-12-01）。** 采纳：

- 缓存从"保证"改成"尽力而为"，列出会让前缀不同的具体来源（§6）。
- guardrail 要覆盖 handoff，并在每一段任务 run 上重新加；fork 的种类从 spawn 调用的参数读回（§4、§5）。
- Memory 在 run 结束时归档，guardrail 管不到（§5）。当时改成按 origin 判断，第 2 轮后撤回。
- 隐藏继承的 segment 牵涉面太大，改为照常显示（§7）。
- fork 点在 run 恢复后要仍然可得。当时改成从记录推出，第 2 轮后改回由 run 循环记录并写进检查点（§3）。
- "已接收"的判断、写入的幂等（§7）。
- 更正：父对话的任务不会被 fork 的 registry 认领，只有 `send_to_subagent` 会从记录里找；stale 检查不保护并行写；附件 id 等已经继承，不用再做。

没有采纳：

- 把父 run 的完整配置显式传给 fork（系统提示的渲染结果、模型能力等）。只带了 `extra_instructions` 和上下文策略；其余的不同只影响缓存。
- 用 provider 请求体做前缀测试。改为比较渲染后的视图，适配器的断点位置各自有测试。
- 对 Introspection 的跨对话读取、MCP 能力逐项做权限决定。它们是只读的或与白纸子代理在自定义部署里的情况相同。
