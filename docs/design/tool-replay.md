# 恢复时的工具重放：`Tool.idempotent` 与存疑调用

> 状态：实现见 #602；设计经两轮、实现经一轮外部评审（astra，结果见文末）· 2026-11-30 · 范围：核心（`tools/base.py`、`checkpointer.py`、`runtime/checkpoint.py`、`runtime/loop.py`、`runtime/tool_calls.py`、`handoff.py`、各内置工具的声明）。
>
> 行号指向 `main`（`fc7f3697`，v0.9.330）。涉及 #284。

## 背景

恢复一个中断的 run 时，没有结果的工具调用一律重新执行，不管工具做了什么。

- 调用随模型输出一起存入检查点（`loop.py:583`），结果在调用结束后存入（`loop.py:1357`、`loop.py:1449`）。两次保存之间被打断，这个调用就成了"待定"。
- 恢复时 `_drain_pending_calls`（`loop.py:987`）取 `pending_tool_calls`（`loop.py:2057`），整批送回 `_tool_phase` 重跑。

transcript 分不清三种情况：

1. 工具跑完了，副作用已经生效，结果没来得及存；
2. 工具正在跑（一条长的 `shell` 命令、一个已经发出的请求）；
3. 根本没开始（排在审批、预算检查或 `parallel=False` 屏障后面）。

对 `read_file` 无所谓。对 `shell`、`kill_process` 和用户自己写的扣费、发信、发帖工具，就是把一个外部动作再做一遍。需要审批的工具会重新问一次，算是部分缓解；工作区策略下 `allow` 的调用直接静默重跑。

在哪里会碰到：

- 核心：`Runner.run(..., checkpoint=CheckpointOptions(..., if_run_exists="resume"))`，或 `resume_from=`。
- web：`lovia web` 重启时，正在跑的 run 被协作式停止并保留检查点（`supervisor.py:1955`）。被取消的在途调用没有结果，重开对话后自动接上（`/api/chat/reconnect` → `start_resume`），刚才那条 `shell` 命令从头再跑一遍。进程被杀、断电也一样。
- web 里用户点"停止"不受影响：冻结时给待定调用写了"已中断"结果（`supervisor.py:734`），不会再恢复。

### 写 issue 之后变了什么

#284 写于 10 月 22 日，提议 `replay="never"` 的工具在恢复时一律不执行，并把"区分没开始和在途"列为不做。之后合入了挂起的 run（#474–#481）：审批卡片没人答，run 就挂起；回答卡片会恢复它，恢复时 drain 重新走审批，然后执行。这已是 web 里最常见的恢复路径。

如果"never 一律不执行"，用户批准一条挂起的 `shell` 调用之后，得到的却是"已中断，结果未知"。所以**必须分得清"没开始"**。好在不需要每次调用前多写一次检查点，见第 2 节。

## 结论

规则一句话：**恢复时，"可能已经开始"且工具不幂等的调用不再执行，改为给模型一个"结果未知"的错误结果；其余照旧。**

| # | 内容 | 位置 |
| --- | --- | --- |
| 1 | `Tool.idempotent: bool = False`：关于工具的事实，不是策略 | `tools/base.py` |
| 2 | 运行时记下"存疑"的调用（可能已经开始、还没有结果），终止保存时写进 `RunHead.in_flight`，恢复时读回 | `runtime/loop.py`、`runtime/tool_calls.py`、`runtime/checkpoint.py`、`checkpointer.py` |
| 3 | 预检里多一道门：存疑且工具不幂等 → 写"已中断"错误结果，不执行 | `runtime/tool_calls.py` |
| 4 | 重跑无害的内置工具标为 `idempotent=True` | 各工具定义处 |
| 5 | MCP 工具按注解设：只读或幂等才算 `True`，与 MCP 规范的默认一致 | `plugins/mcp.py` |

一个 PR。1.0 之前，用户工具的默认行为改变直接发补丁版本，不留垫片。

## 1. 事实：`Tool.idempotent`

```python
@tool(idempotent=True)
def get_weather(city: str) -> str: ...
```

字段注释大意：用同样的参数再调一次，效果和调一次一样，返回的东西也一样有用，比如纯读操作。运行器只在一个地方用它：中断后，一个可能已经开始的调用，只有工具幂等才会重跑；否则告诉模型结果未知。

**为什么是布尔事实，不是 issue 里的 `replay="safe" | "never"`：**

- 和 `returns_images` 同一路子：工具声明关于自己的事实，运行器据此推导行为。
- `"never"` 名不副实：在本设计里，没开始的调用照样会执行。
- 只有两个值的字符串枚举就是布尔值。
- MCP 的 `idempotentHint` / `readOnlyHint` 能直接映射过来（见第 4a 节）。

**默认 `False`（Neo 定，2026-11-30）。** 和 MCP 规范一致：没声明就不假定能重跑。这是改变现有行为：没声明的工具，中断时可能正在跑的那次调用，恢复后不再重跑，模型收到"结果未知"，需要的话自己再调一次。最坏多一个回合；换来的是扣费、发信这类工具不会被悄悄重放。没开始的调用照常执行（第 2 节），所以影响只落在中断那一刻。读、查、算一类的工具写 `idempotent=True`，就能在中断后自动重跑。

不拿它去管别的事。`retries`（超时重试也可能重复副作用）由作者显式设置，是作者的选择，不受影响。

## 2. 存疑调用

### 内存里：`RunState.in_doubt: Counter[str]`

按 `call_id` 计数，记可能已经开始、还没有结果的调用。

- **加一：** 在 `execute` 里，紧挨着进入 `run_tool` 之前（`tool_calls.py:388`），中间没有 `await`。
  - 不放在产出 `ToolCallStarted` 之前：屏障工具的这个事件要等主循环 `_emit`（钩子可能 `await`）之后，`execute` 才继续往下走。在那里被取消，工具其实没开始。
  - 不靠事件来记：并行调用的事件要先排队，再由主循环取走（`_drain_batch`）。abort 那一刻可能少记，而少记是不安全的方向。
- **减一：**
  - 这个调用的结果写进 transcript 时。成功、失败、预检拒绝，都只走两处：`tool_calls.py:510`、`tool_calls.py:543`。
  - 工具对自己的调用抛出 `RunSuspended` 时（`tool_calls.py:414`）。这是现有的公开契约：工具抛出它，就是要求之后从头再调一次（#479，web 的 `ask_human` 靠它）。工具在抛出前做过的事会再做一遍，这是工具自己选的，文档写明这是规则的例外。

同步工具在线程里跑时，取消它的任务停不了线程（`base.py` 里 `parallel` 的注释）。它不会减一，正好落在存疑里。

**为什么按 `call_id`，不按条目下标。** 待定调用只会出现在最后一个回合：下一次模型调用要等这一回合的结果都齐了。所以 `call_id` 就够了，不必把下标穿过 `_tool_phase`、`preflight`、`execute` 三层签名。

### 同一回合里重复的 `call_id`

provider 偶尔会在同一回合给两个调用同一个 id。结果按出现次序配对，却按完成顺序追加（`loop.py:1298`）。并行时，后一个先完成，它的结果会被配给前一个。之后前一个自己挂起，恢复时被重跑的是后一个的参数，副作用重复了。

办法：**一个回合里 id 有重复，这一批就全部串行执行**（在 `_tool_phase` 里当作屏障）。结果于是按请求顺序追加，配对是准的。只有这种少见的批次失去并发。

串行之后，同一 id 的调用按顺序执行，存疑的一定是前面的那几个。所以 `in_flight` 每个存疑调用记一次 id（`["x"]` 表示一个、`["x", "x"]` 表示两个），恢复时依次给最先遇到的那几个计数，后面没开始的照常执行。

### 写进检查点：`RunHead.in_flight: list[str] | None`

`CheckpointWriter._save`（`checkpoint.py:156`）写 head 时：

| 保存 | `in_flight` |
| --- | --- |
| `save_terminal`（取消、挂起、超限、可重试的失败……） | 精确：每个存疑调用记一次 id |
| `save_running`、`complete` | `None`：run 还活着，不知道它死的时候哪些在跑 |

恢复时，计数的初值：`in_flight` 为 `None`，就是所有待定调用；否则是 `Counter(in_flight)` 与待定调用的交集（多出来的不算）。

只看本 run 自己的条目（`run_entries`），不看 Session 历史：Session 存的是已经结束的 run，没有要恢复的东西。drain 原先扫的是整个 transcript，历史里一个同 id 的悬空调用会用掉本 run 的存疑计数，而且它自己还会被执行。

**继承很重要。** 上一段留下两个存疑调用，这一段刚结算完第一个就又被干净地取消。如果计数不从 head 继承，终止保存会写出 `[]`，第三段就把第二个当成干净的调用执行了。

`RunSnapshot` 自己也列了一遍字段（`checkpointer.py:142`，`head` 和 `from_parts` 两处），都要带上。

**旧快照**没有这个字段，读成 `[]`，即今天"全部重跑"的行为，不比 `main` 差；`from_dict` 里用 `data.get("in_flight", [])`，显式的 `null` 才是"不知道"。升级前挂起的审批卡片，升级后被批准时照常执行。

不改 `Checkpointer` 协议，只是 head 多一个字段。

### 恢复的这一段先存一次 `None`

问题：审批挂起，存下 `in_flight=[]`。用户批准后，drain 开始执行 `shell`，副作用生效，进程在第一次存结果之前死掉。持久化的 head 还是那个 `[]`，下一次恢复会把它当成干净调用再跑一次。

普通回合没有这个问题：模型输出之后、执行之前已经存过一次（`loop.py:583`）。drain 直接进 `_tool_phase`，中间没有保存。

所以 `_drain_pending_calls` 有待定调用时，先 `save_running` 一次（head 为 `None`，不带新条目），再分发。

- 内存里的计数已经从旧 head 读出来了，这次写入不丢信息。
- 每个恢复段最多多写一次。这次写入失败，run 照常失败，跟别的 `save_running` 一样。
- 有了它，`save_terminal`（尽力而为）失败时，head 停在 `None`，也落在保守的一边。

### 各种停法

| 怎么停下的 | head | 没开始的调用 | 可能在跑的调用 |
| --- | --- | --- | --- |
| 取消（核心 `cancel()`、web 重启时的协作停止） | 终止，精确 | 照常执行 | 幂等的重跑，不幂等的写"已中断" |
| 挂起（审批，或工具自己挂起） | 终止，精确 | 照常执行，重新走审批 | 无（自己挂起的不算） |
| 预算、轮数超限 | 终止，精确 | 照常执行 | 无（在途的先跑完，`loop.py:1307`） |
| 检查点写入失败、其他异常 | 终止，尽力 | 照常执行 | 同取消 |
| 进程被杀、断电，或终止保存失败 | `None` | **不幂等的写"已中断"**（保守） | 同上 |

最后一行是有意的代价：硬崩溃后，排在后面、其实没开始的不幂等调用也会被拒。模型看到的是"结果未知"，这话仍然成立。

**另一种做法。** issue 讨论里提过：每次执行不幂等调用之前，先写一次 head。它让硬崩溃后也能精确区分，代价是这类调用每次多一次存储往返。`shell` 和所有未声明的用户工具都算在内，而检查点后端可能是远程的。现在不值得：它只改善最后一行，而最后一行很少见。真需要时规则也不用改，只是让存活中的 head 也带上列表。

**前提。** 精确的列表只在"恢复最新的快照，同一时间只有一个所有者"时成立。经 `resume_from=` 传入一个过时的快照，看到的是过时的信息。文档写明这一点。

## 3. 预检里的一道门

不另开一轮"先结算"。在 `preflight`（`tool_calls.py:130`）已有的取消检查、计数、预算检查之后、"找不到工具"之前，加一道门：

```
call.id 在 state.in_doubt 里：
  工具不在了，或不幂等 → self._rejected(state, call, INTERRUPTED)；return
  工具幂等             → 计数减一，照常往下走（真正执行时会重新加一）
```

- 预算按请求顺序扣，和今天一样；"待定调用恢复时再算一次"的种子公式不用改（`loop.py:820`、`supervisor.py:1398`）。
- 存疑的调用，工具在恢复后不在了（比如 MCP 服务器不再列出它），也给"已中断"：只报"不可用"，模型就不知道之前那次可能已经生效。
- 走 `_rejected`（`tool_calls.py:530`）：写 `ToolResultEntry(is_error=True)`，发出 `ToolCallCompleted`，不先发 `ToolCallStarted`，和别的预检拒绝一样（`events.py:197`）；顺带规范化参数，结果之后照常存一次。web 已经能处理这种形状，恢复后卡片从"运行中"变成这条错误。
- 普通回合里计数是空的，这道门只在恢复后起作用，不需要另外判断"是不是在恢复"。

文案：

> Interrupted: the run stopped before this tool returned; its outcome is unknown. Check its effect before calling it again.

在途的确实不知道结果；硬崩溃后没开始的，"结果未知"也不算错。系统提示里不加说明，错误结果本身就是给模型的说明。web 冻结时自己那句（`supervisor.py:105`）不动。

日志：`tool.interrupted: %s call_id=%s (outcome unknown, not idempotent)`。不加新事件、新钩子、新的 web 帧。

## 4. 内置工具

默认是 `False`，所以要标的是 `True`。标准：再调一次**不会重复一个动作**，也**不会拿走只给一次的东西**。只是重跑后回复的措辞不同（"已经停了"、"没找到"），不妨碍算幂等。

逐个对着代码核实过，标 `True` 的：

| 工具 | 为什么可以重跑 |
| --- | --- |
| `read_file`、`view_image`、`list_files`、`grep_files` | 只读 |
| `now`、`web_search`、`web_fetch`、`recall_tool_result`、记忆的 `recall` | 只读。`web_fetch` 自己已经写明"只发 GET，重试安全"（`page.py:858`） |
| `load_skill`、`read_skill_file`、`search_mcp_tools` | 只读 |
| web：`describe_image`、`show_chart`、`show_table`、`show_html`、`list_schedules`、`list_workspaces`、`list_chats`、`read_chat`、`lovia_status` | 只产出结果，或只读 |
| `cancel_subagent`、`cancel_schedule` | 重跑得到"已经结束"、"已经停用"（`subagents.py:786`、`scheduling.py:358`） |
| `ask_human` | 硬崩溃后原来的问题已经随进程消失，重问一次正是想要的；被回答的那种恢复走挂起契约 |
| `todo_write` | 整表覆盖 |
| handoff 工具，且没有 `on_handoff`（`build_handoff_tool` 按 `on_handoff is None` 设） | 只产出一个切换信号；重跑后由 `pending_handoff` 完成切换 |

保持默认 `False` 的，值得一提的：

| 工具 | 再调一次会怎样 |
| --- | --- |
| `shell`（包括 `background=true`） | 命令再跑一遍 |
| `edit_file` | `old` 是 `new` 的子串时（`replace_all` 或唯一匹配），会再替换一次；否则报"找不到"，模型会以为编辑失败了 |
| `write_file` | 中断与恢复之间有人改过文件，会被整份盖掉。`create_only=true` 时，第一次已经建好文件，重放会报错并建议"去掉 `create_only` 再试"（`workspace/tools.py:320`） |
| `read_process_output` | 第一次已经取走的输出，第二次拿不到了（"自上次读取以来"，`workspace/tools.py:655`） |
| `kill_process` | 杀两次无害，但第一次已经取走了未读输出，第二次拿不到 |
| 记忆的 `remember`、`forget` | `remember(replaces=)` 和 `forget` 删除的是"最佳匹配"（会退到子串匹配）。第一次删掉 `uses Python`，重跑可能删掉 `uses Python at work` |
| 子代理的启动工具、`send_to_subagent` | 多启动一个子代理、多发一条消息 |
| `wait_subagents` | 第一次已经收取的报告，第二次不会再给（`subagents.py:703`） |
| web：`schedule_run`、`start_session` | 多建一个定时任务、多开一个对话 |
| `agent_as_tool` | 整个子 run 从头再跑，它的每个工具都再调一遍 |
| 带 `on_handoff` 的 handoff 工具 | 回调再跑一次。回调返回之后才有切换信号，崩在回调里，切换没记下 |
| `call_mcp_tool` | 见第 4a 节 |

## 4a. MCP 工具

MCP 规范给工具定义了两个提示：`readOnlyHint`、`idempotentHint`。服务器没给时，两个都算 `false`。照规范来：

```python
idempotent = bool(ann and (ann.readOnlyHint or ann.idempotentHint))
```

在 `MCPServer._load_tools` 构造 `Tool` 时设（`plugins/mcp.py:463`）。没注解的 MCP 工具因此算不幂等，和 lovia 自己的默认值一致。

- 注解是服务器自己说的，可能不准。说错的后果是重跑，即今天的行为。
- `call_mcp_tool`（延迟加载的 MCP 工具的入口）保持 `False`。它转发给哪个工具要看参数，而 `idempotent` 是工具上的静态事实；为它把字段改成按参数判断不值得。代价：延迟加载的只读 MCP 工具，中断后也不自动重跑，模型会自己再调。

## 5. 不做

- **`ctx.invocation_id`。** issue 想给声明可重跑的副作用工具一个跨恢复稳定的键，用来往下游去重。现在没有使用者：默认不幂等，有副作用的工具中断后就不会被重放，不需要自己去重。

  现有文档建议用 `ctx.run_id` 加参数当去重键（`sessions-and-checkpoints.md:210`），但同一个 run 里两次相同参数的调用会撞键。顺手改掉这句。
- **每次调用前写一次标记**：见第 2 节"另一种做法"。
- **按幂等性限制 `retries`**：理由见第 1 节。
- **对外部系统的恰好一次**：框架只保证按工具的声明行事。

## 6. 测试

都用 `ScriptedProvider`。崩溃点写死在测试里：一个假工具在固定位置抛异常或被取消，或者测试直接构造快照。每个用例都断言两件事：

- 每个工具实际被调用了几次（用副作用计数器）；
- 恢复后每个调用恰好有一个结果，并且是哪一个。

只看发给 provider 的请求不报错不够，孤儿调用可能已被静默丢掉。

用例：

- 硬崩溃（`in_flight` 为 `None`）：幂等工具重跑；不幂等工具不执行，得到"已中断"。
- 一个回合里的并行调用，幂等和不幂等混合，中途 `cancel()`：可能在跑的按幂等性处理；没开始的照常执行。
- `parallel=False` 屏障：
  - 后面排着调用时取消：后面的照常执行；
  - 硬崩溃：后面不幂等的被结算；
  - 屏障工具的 `ToolCallStarted` 钩子正在 `await` 时取消驱动 run 的任务（不是 `RunHandle.cancel()`，那只设一个令牌，钩子返回后照样执行）：它没开始，恢复后照常执行。
- **两次中断**：审批挂起 → 批准、恢复、执行 `shell` → 存结果之前硬崩溃 → 再恢复：`shell` 不会执行第二次。
- **继承的存疑**：快照里有两个存疑调用，恢复后结算完第一个就取消，再恢复：第二个仍被结算，不执行。
- 同一回合里重复的 `call_id`：这一批串行执行；前一个自己挂起、后一个已完成时，恢复后不会再执行后一个。
- 工具自己抛出 `RunSuspended`（不幂等的用户工具）：恢复后再调用一次。
- 带 `on_handoff` 的 handoff 在回调里被打断：不再调用回调，得到"已中断"。已记下、还没应用的切换：照常完成。
- 预算：恢复后的 `max_tool_calls` 计数与原来一致；只剩一次配额时，请求顺序靠前的调用先用掉它。
- 不幂等的同步工具在线程里跑时被取消：进入 `in_flight`。
- MCP：没注解、`readOnlyHint=true`、`idempotentHint=true` 三种工具的 `idempotent` 分别为 `False`、`True`、`True`；`call_mcp_tool` 为 `False`。
- `in_flight` 为 `[]`、非空、`null`、缺省四种情况，经 SQLite 存储读回，以及经 `resume_from=` 直接恢复，结果都对。
- web：重启时正在跑的 `shell` 调用，重开对话后卡片显示"已中断"，命令不再执行（`/verify`，用桩模型）。

## 7. 文档

- `docs/{en,zh}/tools.md`：`idempotent=` 是什么、默认值、恢复时怎么用它。
- `docs/{en,zh}/sessions-and-checkpoints.md`：
  - "What resume actually does"（`:162`）改成本文的规则，写明恢复的是最新快照、同一时间一个所有者；
  - "Sharp edges"里"Tools re-execute on resume"（`:210`）改写。
- `docs/{en,zh}/built-in-tools.md`：哪些内置工具是幂等的。
- `docs/{en,zh}/mcp.md`：注解怎么决定中断后是否重跑。
- 两份 README：在"崩溃的 run 能从停下的地方恢复"（`README.md:66`）后面补半句，说可能已经跑过的调用不会重复执行，除非工具声明了幂等。

## 已定（Neo，2026-11-30）

1. **默认值 `False`**：和 MCP 规范一致；重跑无害的内置工具标 `True`（第 4 节）。中途一度定为 `True`，又改回。
2. **名字 `idempotent`**：和 MCP 的 `idempotentHint` 对得上。"返回的东西也一样有用"这一层写进字段定义。
3. **MCP 工具按注解设，在本 PR 里做**，不另开 issue（第 4a 节）。

## 外部评审

astra（gpt-6.2-astra，中等推理强度），两轮。

### 第一轮（14 条）

**采纳：**

- 恢复段执行前先存 `None`：修一个真正的重复执行（批准后的调用跑完、还没存结果时崩溃）。
- 存疑从 head 继承：修一个真正的重复执行（恢复后又被干净地取消，继承来的存疑会被清掉）。
- 标记点挪到 `run_tool` 之前，不放在 `ToolCallStarted` 之前。
- 结算并进预检，不另开一轮：保住预算的扣减顺序。
- `RunSnapshot` 的字段要一起带上。
- 带 `on_handoff` 的 handoff 不算幂等。
- 内置工具分类收紧：`write_file`、`read_process_output`、`wait_subagents` 不算幂等。评审也提了 `ask_human`，核实后不采纳，它标 `True`，理由见第 4 节。
- 测试要断言调用次数和配对。
- 改掉 `run_id` 加参数当去重键的建议。
- README 补半句。

**与本设计无关的既有问题**（核实后单独开 issue）：

- web 的 `resume_waiting` 按 run 记录认领。同一个 run 恢复后又挂在第二张卡片上时，一个迟到的回答可能用旧快照恢复（`waiting.py:147`、`store.py:2013`）。
- `exc.call in (None, call)` 用值相等。一个 `agent_as_tool` 子 run 恰好挂在 id、名字、参数都相同的调用上时，会被当成父调用自己挂起（`tool_calls.py:414`）。
- reconnect 直接按 `snapshot.agent_name` 查注册表，handoff 到未注册的目标后会丢掉检查点（`chat.py:693`）。
- 调用方在 run 的输入里带了一个没有结果的调用，恢复时会被执行。今天就是如此。
- 停止一个挂起的 run 时，`_STOPPED`（"没执行"）也会写给自己挂起的工具，而那个工具其实已经开始过（`waiting.py:57`）。

### 第二轮（6 条，并要求审视过度设计）

**采纳：**

- 同一回合重复 id 的批次串行执行。第一轮"按 id 扩展存疑"的规则堵不住"前一个自己挂起、后一个已完成"导致的重复执行，已删掉。
- 屏障钩子的测试要取消任务，不是调 `RunHandle.cancel()`。
- "快照只能用一次"改为"恢复最新快照，同一时间一个所有者"。
- 不再让 web 共用核心的文案：web 冻结那句已经准确，共用只换来字面一致。
- 删掉"Session 里的条目都已配对"这个错误说法，连同它支撑的那条实现要点。

**自己砍掉的：** 键从条目下标改为 `call_id` 计数。待定调用只在最后一个回合，id 就够了。省掉下标穿过三层签名和一个带下标的 `pending_tool_calls`。（实现评审后 `in_flight` 改为每个调用记一次 id，重复 id 也不再有保守的角落，见下。）

**不采纳：**

- `web_search` 和自定义 `web_fetch` 后端改为 `False`。理由是后端可能是付费的。可重跑与否，看的是工具的契约：搜索和取页面都是只读的。而且不重跑时，模型自己还会再调一次，花的钱一样，只是多一个回合。
- 旧快照按出错类型区分（`RunSuspended` 读成 `[]`，其余读成 `None`）。缺省读成 `[]` 就是今天的行为，不比 `main` 差；只在升级那一刻碰到一次，不值得为它读 `error.type`。

### 实现评审（#602，第一轮，6 条，全部采纳）

- drain 只取本 run 自己的待定调用，不扫 Session 历史。
- `in_flight` 每个存疑调用记一次 id；同 id 的调用里只有被打断的那个存疑。
- 存疑调用的工具在恢复后不在了，也给"已中断"，不只报"不可用"。
- `remember`、`forget`、`kill_process` 改回 `False`（理由见第 4 节）。设计阶段把它们标成幂等，是我核实得不够细。
