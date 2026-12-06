# 唤醒空闲对话：后台命令退出与子 agent

> 状态：草稿，经两轮外部评审（astra，结果见文末） · 2026-12-01 · 范围：web（`web/subagents.py`、`web/processes.py`、`web/waiting.py`、`web/api/deps.py`、前端通知卡片）+ 核心一处（`plugins/subagents.py` 的任务表）。
>
> 行号指向 `main`（`704052fc`，v0.9.331）。涉及 #310。

## 背景

"后台构建，构建完就部署"在空闲的对话里做不到。#310 写于 10 月，之后几件事改变了起点：

**子 agent 的报告已经能唤醒空闲对话。** `subagent_deliver`（`web/subagents.py:78`）对一份报告依次判断：

| 对话的状态 | 做法 |
|---|---|
| 有 run 在跑 | 注入 mailbox，下个回合读到；run 正要结束时 supervisor 的 auto-chain 再接一段 |
| 上一个 run 被用户停止 | 只追加成一条消息，不启动（`_hold`），用户下次说话时模型读到 |
| 挂在审批卡片上 | 排进那个 run 的队列（`queue_for_run`，原名 `queue_for_waiting`） |
| 被打断、没人接着跑 | 用这条报告恢复它（`resume_interrupted`）；被回合数或预算上限打断的不恢复，排进它的队列（2026-12-05，见文末） |
| 空闲 | 用报告作输入，起一个无客户端的 run |
| 到并发上限 / 抢启动失败 | 退避重试（`_RETRY_DELAYS`），用尽后丢弃并记日志 |

这张表就是"唤醒"的全部语义，而且已经过 #464–#466、#474–#481、#592、#599 几轮打磨。缺的不是机制，是**别的来源用不上它**：它和子 agent 报告写死在一个函数里。

第一行有一个现存的缝：run 在最后一次检查 mailbox（`supervisor.py:1153`）之后、离开注册表（`_evict`，`supervisor.py:1285`）之前还有几次 await（清检查点、写记录）。这期间注入的消息进了一个不会再读它的 mailbox。挂起（waiting）的路径已经处理了这段时间（`supervisor.py:1273`），正常结束和失败的路径没有。用户的 `/inject`、`/api/chat` 的注入、定时触发、子 agent 报告今天都会撞上，只是窗口只有几毫秒。这不是本功能引入的，修它要动每个 `inject` 的调用方，另开 #603，不在本设计里（见 §5）。

**后台命令的退出，web 层其实已经知道。** `ProcessWatcher`（`web/processes.py:100`）每 2 秒看一次有后台命令的会话，状态变化时发 `processes_changed` 给页面，并且已经能区分结束原因（`_ended_by`，`processes.py:478`）：自然退出是 `"exit"`，模型 `kill_process` 是 `"model"`，用户在后台任务页停止是 `"user"`；会话关闭（关服、换目录、删对话）走 `_wind_up`，另有原因。#310 要求"只有自然退出才通知"——这个区分已经在了，不需要 workspace 新增退出回调。现在缺的只是：退出这件事只告诉了页面，没告诉模型。模型只能在 run 活着时，从每回合的状态提醒（`background_process_reminder`，`workspace/tools.py:693`）里看到。

**origin 已经有了。** #591 给 `InputEntry` 加了 `origin`（关掉 #309），报告是 `"subagent"`，定时触发是 `"scheduler"`。#310 里"来源待定"那一条不再阻塞。

**子 agent 的双向通信，一半已有，一半有洞。**

- 父 → 子：`send_to_subagent`（`plugins/subagents.py:733`）推进子 agent 的 mailbox，下个回合生效。
- 子 → 父：只有最终报告。子 agent 的审批和 `ask_human` 会进父对话的任务托盘（#459），但那是给人的，不是给父模型的。
- **洞**：任务表 `_Registry` 是每个 run 新建的（`plugins/subagents.py:398`）。detached 模式下（web 默认），派出子 agent 的那个 run 结束后，后面的 run——包括被报告唤醒的那个——看不到还在跑的 t1：状态提醒里没有它，`send_to_subagent("t1")` / `cancel_subagent("t1")` / `wait_subagents(["t1"])` 都回"没有这个子 agent"，`max_concurrent` 也只在单个 run 里计数。唤醒让"run 结束后子 agent 还在跑"成为常态，这个洞会被放大。

## 调研

2026-12-01 读的官方文档和源码（Codex `9baf978`、OpenCode `dev` `095d863`、Gemini CLI `60f8082`）。

| | 后台命令退出 | 子 agent 结束 | 运行中的父子消息 | 防失控 / 停止 |
|---|---|---|---|---|
| **Claude Code** | 推：任务通知（自动事件）起一个新回合 | 推：完成通知唤醒 | `SendMessage` 给运行中的子 agent 引导，给已结束的继续它；子 agent 也能发给父 | 并发子 agent ≤ 20；跨会话消息按发送方限流、去重、队列 ≤ 50；用户停止的子 agent 不再自动恢复 |
| **Codex** | 拉：`write_stdin` 空输入轮询，退出只发 UI 事件 | 进父 mailbox，`trigger_turn=false`；空闲时唤醒在 `wake_on_agent_messages` 开关后（开发中，默认关） | `send_message` 不起回合，`followup_task` 可唤醒非根 agent；**发给根的消息从不起回合** | 会话被打断、Plan 模式、预算不足时不唤醒；优雅关停时未读结果落盘 |
| **OpenCode**（dev） | 推：`<background-result kind="shell">` 合成消息，工具描述说"不要轮询" | 推：子 agent 每次空闲都报告 | 父用子的 sessionID 再调 task 工具，对运行中或已结束的子 agent 追问；子只能靠报告 | 投递分 `steer`（下个步骤）/ `queue`（空闲时）；多次唤醒合并成一次；用户打断不删待投递；收件箱落库 |
| **Gemini CLI** | 默认静默；`inject` 可选；空闲唤醒在实验开关后 | 无异步子 agent | — | — |
| **Amp / Goose / OpenHands** | 无 / 无 / 拉（30 秒无变化返回） | 阻塞式子 agent | Amp 可向运行中的子 agent 发新任务作引导 | Goose 并发 ≤ 5、5 分钟超时 |
| **LangGraph Deep Agents** | — | 推（beta，`notify_parent=True`）；子 agent 等输入时不唤醒 | `update_async_task`（默认打断重来，或排队） | 只有提示词约束 |
| **Letta / ADK** | — | Letta 的异步消息直接跑目标 agent 一步；ADK 不唤醒，由客户端回填 | Letta 单向通知，回复要对方自己调工具 | 无 |

**共同做法：**

- 投递一律是 transcript 里一条**非用户的合成消息**，从不是迟到的工具结果。同一条消息，对方在回合中就在下个步骤边界读到，空闲就起一个新回合——这正是 lovia 的 inject-or-start。
- 推和拉各占一半。推的（Claude Code、OpenCode、Deep Agents）都是默认开，不按单条命令开启。
- "唤醒"是叠在 mailbox 投递之上的一层策略（Codex 的 QueueOnly / WakeWorker / TriggerTurn，OpenCode 的 steer / queue / `resume:false`）。lovia 的那张表就是这一层。
- **用户停止压过自动唤醒**：Codex 被打断后不唤醒，Claude Code 拒绝给被停止的子 agent 发消息。lovia 的 `_hold` 同理。
- 防失控主要靠合并和限流，**没有哪家有显式的"连续自动唤醒次数"计数器**。
- 持久化不一：OpenCode 收件箱落库，Codex 关停时落盘，Claude Code 的后台任务随进程而死。

## 结论

三处改动：

1. **一个投递函数。** 把 `subagent_deliver` 的那张表抽成 `notify_chat(deps, sid, text, *, origin, source)`，纯重构。子 agent 报告和后台命令退出都走它。
2. **后台命令自然退出 → `notify_chat`。** 在 `ProcessWatcher` 里做，不改 workspace。
3. **detached 模式下，同一对话的 run 共享还在跑的子 agent。** 被唤醒的 run 能看到、引导、取消之前派出的子 agent。

核心只动第 3 条（`plugins/subagents.py`，只在 detached 模式生效）。origin、mailbox、状态提醒、`exit_seen`、workspace 的进程接口都是现成的，workspace 协议不改。

不加自动唤醒次数上限，父子通信不加新工具（理由见 §4、§5）。

## 1. `notify_chat`：一个投递出口

```python
async def notify_chat(
    deps: RouterDeps, sid: str, text: str, *, origin: str, source: str
) -> None:
    """把一条不是用户打的消息送进对话：注入、追加、排队、恢复或启动。
    尽力而为：重试用尽就丢弃并记日志。"""
```

- 函数体就是现在 `subagent_deliver` 的循环，把 `report.text` / `"subagent"` / `f"subagent-report:{id}"` 换成参数；日志里的 `subagent %s` 换成 `source`。
- `subagent_deliver` 变成一行：`await notify_chat(deps, sid, report.text, origin="subagent", source=f"subagent-report:{report.id}")`。
- 新模块 `web/notify.py`（`waiting.py` 已 419 行）。
- **定时触发不并进来。** `Scheduler._fire` 语义不同：挂起或被打断时它*跳过*并记一条 skipped，而不是排队或恢复；还要建新对话、记 schedule 自己的 run 记录。强行合并要加分支，反而不一致。

**停止和挂起。**

- 停止过的对话：`_hold`，先 `settle` 等被停止的 run 存完，再在删除闸门里追加。顺序已经是对的：通知在用户下一条消息之前进历史。
- `stop_waiting` 停掉挂起的 run 时保留队列里的报告（`waiting.py:351`，Neo 2026-11-30 已定）。后台命令的退出通知同理保留：`e.origin in ("subagent", "process", None)`。
- 这两条路径都不经过输入 guardrails，和今天的子 agent 报告一样。进程通知的内容只有进程 id、退出码、命令和模型自己写的描述，都已经在 transcript 里（`shell` 调用的参数），不引入新内容。

**尽力而为，不做持久化。** 后台进程本来就随服务退出而死（`_wind_up` 记为关闭，不通知），所以"服务重启后补发退出通知"没有对象。子 agent 报告在重试用尽时丢弃，这一点已有日志；文档里写明。

## 2. 后台命令退出

**在哪里判断。** `ProcessWatcher._note`（`processes.py:227`）在替换 `watch.known` 之前就有上一次的状态。本次是 `exited`、上一次不是（没见过，或者还在跑）、`exit_seen` 为假、不在 `user_stops` 里的命令，就是要通知的自然退出。

- "上一次不是 exited"同时覆盖两种情况：从 running 变成 exited，和第一次被看到时就已经退出（`sleep 0 && exit 1`）。之后的 look 看到上一次已是 exited，不再通知。不需要额外的集合。
- 不在 `_settle` 里做：`_settle` 要等输出管道关闭，命令留下的子进程一直占着管道，就永远等不到。
- 查 `user_stops`：用户点停止时进程恰好自己退出，状态可能是 `exited`。

**不通知的情况**，全部由现有字段判断：

| 情况 | 依据 |
|---|---|
| 模型 `kill_process` | `status == "killed"` |
| 用户在后台任务页停止 | `stop_process` → `killed`；和自然退出撞上时看 `user_stops` |
| 关服、换目录、连接断开 | 走 `_wind_up`（`processes.py:309`），不经过 `_note`，先把 watch 标为 closed |
| 删对话 | `closing(reason=None)` 直接丢弃 watch |
| 模型已经读到了退出 | `exit_seen`（活着的 run 里 `read_process_output` 读过） |

**投递是 watcher 自己的任务。** 每条通知用 `asyncio.create_task(notify_chat(...))` 发出，不占 watch 的锁（退避重试最长约 50 秒），任务记在 watcher 上，watcher 停时一并取消。关服顺序里把 `watcher.cancel()` 挪到 `supervisor.shutdown()` 之前（`api/deps.py:301`），和 `scheduler.stop()` 一样：关服中不再产生唤醒。会话关闭时的记录由 `WorkspaceSessions` 的 `on_close` 回调写（`closing`），不依赖 watcher 的轮询，所以提前停不影响记录。

换目录时还在重试的通知不作废：被唤醒的 run 读那个进程 id，得到"进程不存在、不跨会话"的错误和提示，危害小于再加一道检查。

**合并。** 一次 look 里退出的几条命令合成一条通知。两次 look 之间（2 秒）的多条通知，第一条启动 run 后，后面的注入进这个 run，不会起第二个。

**通知的内容。** 和状态提醒同一种说法，不带输出（模型自己读，读了 `exit_seen` 才会翻转）：

```
[process bg-1a2b3c: exited with code 1] npm run build
构建前端
Call read_process_output('bg-1a2b3c') for its output.
```

第二行是 `shell` 的 `description`（有才写）。写进通知正文，因为 `watch.titles` 只在内存里，重载页面时卡片要靠正文画标题。`origin="process"`，`source="process:<process_id>"`。

**run 还活着时也注入。** 状态提醒在下个回合开始时会说它退出了，看似重复；但 run 正在最后一次模型调用里时，不会再有下个回合，通知就丢了。注入让 auto-chain 接一段。代价是偶尔模型在同一回合看到两遍，可以接受。

**子 agent 结束后的任务对话里不起新 run。** 子 agent 在自己的任务对话里起了后台构建，然后先结束、报告给父对话；构建后来退出，若唤醒任务对话，会在没人看的地方起一个 run（按存储的 agent 键，可能不是原来的子 agent）。规则只加在 `notify_chat` 的最后一步"空闲，起新 run"上：对话最近一个 run 的 `source` 以 `subagent:` 开头时，改走 `_hold`，只追加。前面几步不变：子 agent 还在跑就注入，挂在审批卡片上就排队，被打断就恢复。~~用户在任务对话里亲自继续过的，最近的 run 是用户起的，照常唤醒。~~（2026-12-05 起任务对话对人只读，见文末「任务对话只读」：空闲的任务对话一律只追加，按 `parent_id` 判断，不再看最近 run 的 `source`。）这条对所有来源一样，不加参数：子 agent 报告投递到的是父对话，只有嵌套的子 agent（web 默认不开）才会投到任务对话，那时同样不该在没人看的地方起 run。

**默认通知，不加开关。** 理由：

- 开关只能加在核心的 `shell` 工具上，却只有 web 兑现，核心里没人唤醒——一个在核心里什么都不做的参数。
- 模型记不住开关；做推送的 Claude Code、OpenCode 都是默认唤醒，只有 Gemini CLI 默认静默。
- dev server、watcher 这类"不该退出"的命令，退出本身就是值得知道的事（崩了）。
- 不想被叫醒的，`kill_process` 就是开关；用户停止也不通知。

astra 倾向第一版做成按命令开启，理由是 `kill_process` 表达不了"让它安静跑完"。Neo 定为默认开启。

**只在 web。** 核心里没有"空闲对话"这个概念：`Runner.run` 返回后没有谁可以被唤醒。核心工具的描述也不写"退出时会唤醒你"——不是每个宿主都成立（见提示词审计 #522 的规则）。通知本身说明了发生什么。

**远程工作区** 不需要额外处理：watcher 对远程会话同样轮询（`_statuses` 已处理 awaitable 和时钟偏差）。

**UI。**

- 通知画成和子 agent 报告同一种卡片（`makeNoticeCard`）："后台命令「构建前端」已退出（退出码 1）"，点开显示命令。按 `origin="process"` 识别；子 agent 报告的正则识别保留，没有 origin 的旧记录还要靠它。
- `sessions.js:237` 对"在本页连上之前就跑完的无客户端 run"按 source 前缀重载 transcript，列表里加 `process:`，否则快的唤醒 run 要刷新页面才看得到。

## 3. 子 agent：同一对话的 run 共享还在跑的子 agent

`_Registry` 分成两半：

- `records`：本 run 见过的记录，和今天一样每个 run 一份。`wait_subagents` 要的结局留在这里。
- `running`：还在跑的记录。detached 模式下，这是插件对象上按会话保存的**同一个字典**，同一对话的所有 run（以及 handoff 回来复用的插件实例）都引用它；bounded 模式和没有 session 的 run，用自己的。

```python
_running: dict[str, dict[str, _Record]] = field(default_factory=dict, init=False, repr=False)
# session_id → {task id → record}；键一旦建立就不删，避免持有旧字典的 run 和新 run 各看一份
```

- spawn 时放进 `records` 和 `running`。子 agent 一跑完（`_drive` 里 `run_child` 返回或抛出之后、`_finish` 投递之前）就从 `running` 删掉，并在记录上标记已结束。投递在退避重试时不再占并发额度，`send_to_subagent` 也不会再往一个没人读的 mailbox 里送。
- 按 id 查找（send / cancel / wait）先看 `records`，再看 `running`；从 `running` 找到的放进本 run 的 `records`，之后它结束了，本 run 的 `wait_subagents` 照样拿到结局。
- 状态提醒和 `max_concurrent` 每次都读 `running`，不在 setup 时拷贝。handoff 出去再回来、两个 agent 共用一个插件对象，看到的都是同一份。到上限的提示里说明有子 agent 在等审批。
- 新编号取 transcript 里的最大编号、本 run 已发的、`running` 里的三者最大值加一，同一对话里不会撞号。
- 新 run 里问一个在本 run 开始前就结束的 id，仍回"未知 id"，不另编说法：它可能被取消（没有报告），也可能投递失败。
- 每个派过子 agent 的对话在插件对象上留一个空字典，进程重启即清；量级可以忽略。
- **边界，写进文档：** 共用一个插件对象的两个 agent（handoff）在同一对话里共享子 agent 和并发额度；今天是各算各的。web 只有一个 assistant，接受。服务重启后 `running` 为空，任务对话本身被打断，和今天一样。

## 4. 父子之间的消息

| 方向 | 现在 | 本次 |
|---|---|---|
| 父 → 运行中的子 | `send_to_subagent` | 可用于之前的 run 派出的子 agent（§3） |
| 子 → 父，结束时 | 报告，唤醒父对话 | 不变 |
| 子 → 人，运行中 | 审批 / `ask_human` 进父对话的任务托盘 | 不变 |
| 子 → 父，运行中 | 无 | **不做**（2026-12-05 改为 `send_to_parent`，见下） |
| 父 → 已结束的子 | 无（当时 web 里人可以在任务对话里继续说；2026-12-05 起不行，见文末） | **继续它**（下文，Neo 2026-12-01 定为本轮做） |

**不给子 agent 加 `send_to_parent`。** Claude Code 有这个能力，Codex 和 OpenCode 都没有（Codex 明确规定发给根的消息不起回合）。不加的理由：子 agent 运行中的每条消息都会成为父对话的一次注入或唤醒，四个子 agent 各自报进度就是一场唤醒风暴；子 agent 想问父 agent，最自然的写法是带着问题结束，报告本身就是消息；需要人拍板的，审批和 `ask_human` 已经进托盘。

> **2026-12-05 改了这个决定，加上 `send_to_parent`**（Neo 定）。原因：用户要的是子 agent 跑到一半能说话——卡住了要父 agent 拍板、计划变了、有父 agent 现在就要的发现；带着问题结束会丢掉子 agent 已有的上下文，还要父 agent 再续一段。唤醒风暴靠提示词刹车，不设频率上限：工具说明和 fork 的开头都说"少用；只在父 agent 必须在报告之前知道时发——卡住要它决定、计划变了、它现在就要某个发现；父 agent 问进度时答一次；最后一条消息仍是报告；不报日常进度"。
>
> 形状：
>
> - **投递和报告同一条路。** 进程内没有 `deliver` 时推进父 run 的 mailbox（`origin="subagent"`，开头是框架写的 `[subagent t1: message] agent=… spawn=…`）；有 `deliver` 时调用它，参数是新的公开数据类 `SubagentMessage`（任务 id、agent 名、父 session、正文），`DeliverFn` 改为接收 `SubagentReport | SubagentMessage`。web 的 `deliver` 走 `notify_chat`，来源 `subagent-message:<id>`，唤醒规则和报告完全一样。核心的说法只到"作为消息送达父 agent"，不说"唤醒"：库用户的 `deliver` 不一定唤醒谁。
> - **消息不是结局。** 不碰 `mailbox_token`、`ended`、`collected`；bounded 模式的 `not_done_yet` 照常拦住还有子 agent 在跑的父 run。`wait_subagents` 在父 run 的 mailbox 里有子 agent 的消息时提前返回（"t1 sent you a message (it follows). Still running: …"），消息留在 mailbox 里照常读入。
> - **fork 的工具列表不变。** `allow_fork=True` 时父 agent 也登记同一个 `send_to_parent`（同名、同说明、同 schema、同位置），否则 fork 和父的工具列表不同，读不到缓存；父 run 自己调用时回"没有父 agent"。不开 fork 的父 agent 不多一个工具。fresh 子 agent 直接加上这个工具。
> - **绑定在 mailbox 上，不在 agent 上。** 工具只有一个，处理函数按本 run 的 `ctx.mailbox` 找它属于哪个任务：每个任务段在 `_drive` 运行期间登记"这个 mailbox → 怎么送给父 agent"，结束即删。mailbox 是任务段唯一随处带着的东西：web 换成服务的 agent（fork、选了模型的目录子 agent、为工作区切换重建的自克隆）、挂起后同进程恢复（`Kept` 留着同一个 mailbox），都还是它。所以 web 只需在选定实际运行的 agent 之后补上工具（fresh 子 agent 被换掉时工具也没了），不用转交绑定。任务结束后在任务对话里起的 run 拿到新 mailbox，找不到绑定。
> - **前端**：画成和报告同一种卡片，标题"子任务消息"（和报告卡片一样不写 t1），旁边是任务对话的标题（页面知道时），没有完成/失败标记，头部有"查看子任务"。报告的正则只认 `done|failed`，不会把消息当报告。
> - **投递不再丢弃**（PR #725 评审）：`notify_chat` 里除"对话已不在"以外，原来记日志后丢弃的出口（重试用尽仍到并发上限、`run_deps` 拒绝、目录被拒、没有服务的 agent、续跑失败）都改走 `_hold`，留在对话里，和被停止的对话一样；报告也因此不再丢。`notify_chat` 返回 `False` 表示对话已不在；web 的 `deliver` 对消息据此抛错，子 agent 得到"未送达，写进报告"。§1 表里"用尽后丢弃"那一行随之作废。
> - **子 agent 的正文先解除伪装**：报告和消息的正文（不含头一行，卡片的正则认它）过一遍 `tools/fence.py` 的 `disarm()`——去掉不可见字符，弯掉 `<system-reminder>`、模板 token 和围栏标记，不加 BEGIN/END 框。
> - **不做**：每回合列出各子 agent 最近一次工具调用的状态行——后台面板已经显示每个任务的当前步骤。
>
> 父 agent 那边只在 detached 模式加一句：要了解运行中的子 agent，就 `send_to_subagent` 问它并结束回复，回答会作为消息到来；子 agent 的消息只在它要什么时才回。bounded 模式不加"结束回复"——bounded 收尾会取消还在跑的子 agent。

**向已结束的子 agent 发消息即继续它。** 这是唯一值得的双向扩展：报告 → 父追问 → 子带着上下文继续 → 再报告。Claude Code（`SendMessage` 继续已完成的 agent）和 OpenCode（用子 sessionID 再调 task）都这么做。不需要新工具，`send_to_subagent` 对已结束任务的行为从"拒绝"变成"继续"：

- 同一个任务 id 再跑一段：新的取消令牌和 mailbox，计入 `max_concurrent`，跑完照常报告。
- 进程内：每个子 agent 自带一个 `InMemorySession`，runner 在一段成功后把它无损地追加进去，下一段从那里接着跑。它只活在持有记录的 run 里；之前的 run 派出、已结束的任务，从 transcript 的 spawn 结果认出来，如实回答"上下文已不在这里，请重新派一个"。
- `run_child`：`ChildSpec` 末尾加 `continues: bool = False`，`spawn_id` 指明哪个任务，`prompt` 是新消息。web 按 `spawn_id` 找到父对话下的任务对话，在里面起一个新 run（`follow` 跨挂起、取消令牌转成 `supervisor.cancel`，和派生一样）。权限用任务对话自己存的模式，不写父 run 的：父对话切换模式本来就级联到任务（#457），人在任务对话里改过的就是人的选择；先写再回滚会让同时进来的人的 run 拿到临时模式（评审第三轮）。任务对话有未完成的工作（有 run、挂在卡片上）时不抢，作为失败报告回给父 agent。（原先被打断的 run 也算；2026-12-05 起任务对话里被打断的 run 不留检查点，后续消息直接从存下的 transcript 接着跑，见文末。）之前的 run 派出的任务也能续：靠 transcript 里的 spawn 结果拿到 id、agent 名和 `spawn_id`。
- 续跑的工具结果在结构化值（`ToolResultEntry.raw`）里带 `spawn_id`，web 卡片和 spawn 卡片一样能点进任务。

## 5. 不做

- **连续自动唤醒的次数上限。** 初稿按 `chat_runs.source` 数最近 5 个 run，评审指出数不准：auto-chain 的各段和恢复后的 run 都复用同一条记录、保留最初的 `source`（`store.py:1940`），用户在自动唤醒的 run 里插话不会重新计数，一个在最后一次模型调用时反复退出的进程可以在一条 `user` 记录下接出很多段。按 transcript 里的 origin 数，数的是消息不是 run，也不准。调研里也没有哪家有这种计数器。每段仍受各自的回合数和预算约束；真的看到失控循环再加，加在发放新预算的地方。
- **`notify_on_exit` 开关**：见 §2，Neo 定为默认开启。
- **持久化投递**（失败的通知落库、重启后重放）：进程不跨重启；报告丢弃已有日志。Neo 在 #543 拒绝过为类似问题加账本。
- **核心里的 `read_process_output(wait=...)`**：库用户的阻塞等待，和本次无关，等有人要。
- **定时触发并入 `notify_chat`**：语义不同，见 §1。
- **子 agent 运行中发消息给父**：见 §4（2026-12-05 已改为做）。
- **按输出内容唤醒**（"日志里出现 ready 时叫我"，类似 Claude Code 的 Monitor）：模型可以写 `until grep -q ready log; do sleep 1; done` 作为一条后台命令，退出即唤醒。退出唤醒已经覆盖。
- **run 收尾时注入会丢**（背景里那道缝）：现存 bug，影响所有 `inject` 调用方（用户的 `/inject` 和 `/api/chat`、定时触发、子 agent 报告），修法是让 run 在最后一次决定不再接一段时同步封住 mailbox，并让每个调用方处理"被拒"。范围是 supervisor 和 API，不是唤醒；见 #603。同一个 issue 记下：子 agent 报告的投递在关服快照之后仍可能注册新 run。
  #603 最终没有改调用方：正常结束时，清指针挪到最后一次检查之前，检查到 `_evict` 之间不再让出；其余结束方式在 `_evict` 后同步取出 mailbox 剩下的东西，报告和退出通知在记录写完后经 `redeliver` 重投（被截断 → 续跑；失败 → 作为新 run 的输入唤醒，过输入 guardrail）；停止则在 `freeze` 时就把它们取出，和那次写入一起单独 append 在被停的 turn 后面，`settle`/`drain` 都等得到，停止后马上发的下一条消息读得到。用户和定时的丢掉，关服时都不投（关服先取消在途的重投）。重投的消息 token 带 `again:`，再次没被读到只留存、不再续跑，免得一个读不到它的 run 被反复唤醒。被停的 run 在记录写成"cancelled"之后才离开 `_draining`。
- **换目录后作废还在重试的进程通知**：见 §2。

## 6. 测试

- `notify_chat`：现有 `subagent_deliver` 的测试改成参数化，覆盖两个 origin；行为不变。最近的 run 来自 `subagent:` 的空闲任务对话只追加；用户继续过的任务对话照常起 run；挂起的任务对话排队。
- 进程：自然退出 → 空闲对话起一个 `source="process:…"` 的 run，输入的 origin 是 `"process"`；第一次被看到时已经退出的命令也通知，且只通知一次；`kill_process`、用户停止（含和自然退出撞上）、关服、删对话都不起；`exit_seen` 已翻转不起；同一次 look 两条退出 → 一条通知；停止后的对话只追加；挂起的对话进队列，`stop_waiting` 后保留；watcher 停止时取消还在重试的投递。
- 任务表：run A 派 t1 后结束，run B 的状态提醒列出 t1，`send_to_subagent("t1")` 送达，`cancel_subagent("t1")` 生效，`max_concurrent` 计入 t1；t1 在 B 运行中结束，B 里正在等它的 `wait_subagents` 拿到结局；t1 跑完、投递还在重试时已不占额度，`send_to_subagent("t1")` 回"已结束"；handoff 出去再回来仍看到 t1；同一对话里不撞号；bounded 模式不变。
- 前端：`origin="process"` 的条目画成通知卡片；`process:` 来源的快速 run 结束后重载；`node --test` 覆盖。
- `/verify` 用桩模型在页面里走一遍：起一条 `sleep 3 && exit 1` 后台命令，回复结束，3 秒后对话自己动起来。

## 7. 拆分

一个设计 PR（本文），三个实现 PR，各自升版本：

1. `refactor(web)`：抽出 `notify_chat`，加上任务对话只追加的规则。
2. `feat(web)`：后台命令自然退出唤醒对话 + 通知卡片 + watcher 在 supervisor 之前停。同步两个 README 各一句。
3. `fix`：detached 子 agent 在同一对话的 run 之间共享（核心 `plugins/subagents.py`）。和 1、2 无依赖，可以先合。

另开 #603：run 收尾时注入会丢（§5）。

## 已定（Neo，2026-12-01）

- 后台命令自然退出**默认唤醒**，不加 `notify_on_exit` 开关（§2）。
- run 活着时退出通知**也注入**，接受偶尔和状态提醒重复（§2）。

## 外部评审

### 第一轮（astra，9 条）

| # | 意见 | 处理 |
|---|---|---|
| 1 | 按 `source` 数的唤醒上限数不准，挡不住要挡的循环 | 采纳：删掉上限，理由写进 §5 |
| 2 | run 收尾时注入的消息无人读 | 确认是现存 bug；第二轮后移出本设计，另开 issue（§5） |
| 3 | 会话表空了就删键，会让持有旧表的 run 把新子 agent 派进孤立的表 | 采纳：改成 run 各自的表 + 插件只记还在跑的（§3） |
| 4 | 投递完就删记录太早，等待者拿不到结局 | 采纳：同上，结束的记录留在持有它的 run 的表里 |
| 5 | handoff 共用插件、重启、挂起时的归属要写明 | 采纳：写进 §3 的边界 |
| 6 | 投递重试可能跨过换目录或关服 | 采纳，第二轮后改为：watcher 在 supervisor 之前停并取消自己的投递；换目录不作废（§2）；顺带查 `user_stops` |
| 7 | `_hold` 和 `stop_waiting` 绕过输入 guardrails | 部分采纳：和现有报告同一规则（Neo 已定），通知内容只含 transcript 里已有的东西，写明（§1） |
| 8 | 已结束的任务对话会被叫醒；建议第一版按命令开启 | 前半采纳：任务对话只追加（§2）；后半不采纳，Neo 定为默认开启 |
| 9 | 快速结束的无客户端 run 前端看不到；标题只在内存里 | 采纳：加 `process:` 前缀，描述写进通知正文（§2） |

评审结论：方向对（抽函数、在 watcher 里判断、接管还在跑的子 agent），先解决投递确认和任务表生命周期再开唤醒，计数器不值得做。

### 第二轮（astra，7 条）

结论："唤醒策略已收敛"，剩下的是投递确认和生命周期时机。按"是不是本功能引入的、修的代价"取舍，处理方向是收缩：

| # | 意见 | 处理 |
|---|---|---|
| 1 | `closing` 标志漏掉失败和取消的退出路径；用户停止后到记录写完之间也有窗口 | 移出：`closing` 整个删掉，收尾的缝另开 #603（§5） |
| 2 | 每个 `inject` 调用方都要处理"被拒" | 同上：这正说明它是 supervisor / API 的问题，不是唤醒的 |
| 3 | 关服标志和 watch 检查在一次尝试内会过期 | 改为 watcher 在 supervisor 之前停、取消自己的投递（§2）；子 agent 报告的同类问题记入那个 issue；换目录作废删掉 |
| 4 | 按 `parent_id` 判断任务对话会误伤挂起的和用户继续过的 | 采纳：只在"空闲起新 run"这一步、按最近 run 的 `source` 判断，对所有来源一致（§2） |
| 5 | setup 时拷贝接管，handoff 回来复用的实例看不到 | 采纳：改成共享同一个按会话的字典，每次读，不拷贝；编号也避开它（§3） |
| 6 | done callback 包含了投递退避；"已送达"回复不可靠 | 采纳：跑完就移出 `running`，再投递；删掉"已送达"回复（§3） |
| 7 | `notified` 集合多余，`_note` 已有上一次状态 | 采纳：删掉（§2） |

## 任务对话只读（Neo，2026-12-05）

上文有几处以"人可以在任务对话里继续说"为前提。这条前提取消了：

- **任务对话对人只读。** 给子 agent 的指令都走主对话（父 agent 用 `send_to_subagent`）。服务端在消息进入对话的每个入口拒绝（`/api/chat`、`/api/chat/stream`、`/api/chat/inject`、`/rewind`、附件上传），统一返回 409 `task_chat_read_only`；审批、提问、停止、重连和查看照旧。页面上输入框换成一行说明（回主对话用顶栏已有的按钮），运行中 Stop 留在这一行的末尾。定时任务也不能以任务对话为固定对话：保存时同样 409，已存在的在触发时记一次失败并跳过；任务里的 `schedule_run` 改为每次新开对话。
- **空闲的任务对话一律只追加。** `notify_chat` 最后一步按 `parent_id` 判断，不再看最近 run 的 `source`：人不会在那里起 run 了，嵌套任务的报告也不该在没人看的地方起 run。
- **任务对话里的 run 结束时不留检查点，除非它在等卡片。** 被上限、出错或关服打断的 run 原先留着可恢复的检查点，可是没有人能续它：对话不收消息，等它的那个 `run_child` 已经拿到结局，`send_to_subagent` 则一直被"有未完成的工作"拒绝。现在 supervisor 在 `finally` 里把它像失败一样落进 Session、删检查点和指针（记录写 `failed`，关服的写 `interrupted`）；进程被杀留下的，启动时在 `sweep_stale_runs` 之后由 `settle_leftovers` 同样处理。父 agent 的后续消息于是直接在存下的 transcript 上起新的一段，报告里也告诉它可以这样做。`_unfinished` 和 `run_interrupted` 分支随之删掉；有 run 在跑或挂在卡片上时仍然拒绝。
- **任务的后台命令随它的 run 结束。** 除了挂在卡片上，任务对话的 run 无论怎么结束（完成、失败、被打断、被人停止、被父 agent 取消），它起的后台命令都在 run 的任务结束前停掉（`ProcessWatcher.stop_running`），所以报告在停止之后才发出。工作区会话不关，后续消息可以再起命令；记录和日志保留，`ended_by` 为 `task_end`。停掉的命令不发退出通知，停止途中自己退出的也不发（按名字记在 `stopped_by` 里，和用户停止同一个办法）。普通对话的后台命令照旧跨 run 存活。
- **评审后补的几条（2026-12-05）。** "卡片"只指审批和提问：工具自己抛 `RunSuspended`（`kind == "call"`）在任务对话里无人能续，按失败落盘。停止一个挂在卡片上的任务走 `stop_waiting`，那里同样停命令。`stop_running` 整体限时（`_TASK_END_TIMEOUT`），并把"shell 已退出、子进程还占着输出"的命令也停掉。启动清理遇到 `completed` 的检查点（结果还没写进 Session 进程就死了）时，用核心的已完成重放把它补进 Session，再删检查点。任务什么都没存下（首条提示被输入护栏拒绝）时，失败报告改说"另起一个子 agent"，不再建议 `send_to_subagent`。

## 回退停掉被切掉的调用起的后台工作（Neo，2026-12-05，#727）

规则：**后台工作属于起它的那次工具调用。回退（编辑重发、重新生成）把这次调用切出对话时，它起的工作一并停止。** 留下的轮次起的不动；回退被拒绝（404、409）时什么都不停。

- **切掉的部分** 是 Session 里 `cut` 之后的条目，加上被丢弃的可恢复检查点里的全部条目。`rewind_locked` 在破坏性步骤成功之后调用 `_stop_cut_work`；停不掉只记日志，不让回退失败。
- **子任务。** 从切掉的 `spawn_subagent` 结果里读出 spawn id（结果的 `raw`，`leg_started`），对上任务行的 `origin_ref`，像人点停止那样停（`supervisor.cancel`，挂在卡片上的走 `stop_waiting`）。任务对话保留。只停直接派生的任务，不向下级联。切掉的 `send_to_subagent` 让一个已结束的任务接着做（结果的 `raw` 里 `kind: "continued"`）时，这一段也算它起的工作，同样停掉，哪怕任务本身是留下的轮次派生的。
- **不送报告。** 被停的任务本来就不报告（`RunCancelled`）。停止是协作式的，任务可能照常跑完：`run_child` 从一开始就按 spawn id 在 `RouterDeps._task_legs` 里登记，回退给它打上标记，结束时一律按取消处理。任务还没建起来（`run_deps` 钩子还在跑，父 run 已经结束）时回退，也靠这个标记：钩子返回后不建任务对话；建好到起 run 之间被回退的，起来就停。回退那一刻已经留在 Session 里的报告在切点之后，随回退一起删掉。没覆盖的窗口：`run_child` 已经返回、报告正在 `notify_chat` 里投递（并发上限的退避最长约 50 秒）时回退，这份报告仍会落到对话里。
- **后台命令。** 命令按进程 id 认，不按 call id（有的 provider 会跨轮复用 call id）：切掉的部分里有工具结果写着 `started background process <id> `，这条命令就是被切掉的调用起的。活着的进程都是当前工作区会话起的，旧会话的文本对不上它们。回退时 `stop_running(cut=<进程 id>)` 停掉它们，沿用 `stopped_by`，不发退出通知，刚好自己退出的也不发；`ended_by` 为 `rewind`，界面显示「随回退结束」。停的时候走 `kill_process`（读者的停法），退出算已读，下一个 run 的状态提醒里不再出现它；记录和日志照留。人点的停止和任务结束的停止不变，仍走 `stop_process`。
- **页面** 不再在回退后提示"还有任务在运行"：该停的服务端已经停了。
- **丢弃的 run 上排着的消息（#737）。** 回退总会丢掉对话里停着的 run（挂在卡片上或被打断），它记录上排着的报告和退出通知（下一节）原先随它一起丢。现在留下的轮次起的工作发来的那些追加进 Session，跟着下一条消息读到，和停止时一样；切掉的工作发来的（按报告头 `[subagent tN: …]`、`[process pN: …]` 对上切掉的部分）随回退丢掉。

## 留给对话的消息跟着未完成的 run（Neo，2026-12-05，#726、#732）

一条规则：**对话有一个没跑完就停下的 run（挂在卡片上，或被打断、留着可恢复的检查点）时，留给这个对话的消息排在那个 run 的记录上（`chat_runs.waiting_for["queued"]`），不追加进 Session；run 再次启动时读到它，run 被丢弃时它一起丢。**

- **为什么。** 被打断的 run 的回合还在检查点里。报告若先进了 Session，恢复时 Session 历史排在检查点之前，报告就落在派出它的 `spawn_subagent` 调用前面，恢复的 run 也不把它当新输入读（#732）。
- **在哪里排。** 在 `_hold` 里判断，不在各个 `keep()` 分支里：对话的指针指着可恢复的检查点、它的记录读作 `waiting` 或 `interrupted`，就 `queue_for_run`；否则照旧追加进 Session。关服时留下的、续跑失败留下的、重试用尽的、`redeliver` 第二次留下的，都经过这里。被停止的 run 还在收尾时记录读作 `running`，不排队，报告照旧跟在它存下的回合后面。
- **在哪里取。** 只有一处：run 的任务启动时 `store.start_run` 把记录翻回 `running`，同一个事务里取走队列，放进 mailbox，排在恢复它的那条消息和此后注入的消息之前（先到的先读）。消息续跑、`/api/chat/reconnect`、回答卡片（`resume_waiting` 不再自己带队列）都经过这里，所以卡片的队列也只送一次。
- **丢弃时不折进 Session。** 不恢复而丢弃被打断 run 的路径（新消息另起、编辑回退、清空）本来就丢掉它自己的回合，包括那次 spawn；它的报告随记录一起作废。新 run 用新的记录 id，只有恢复才会重用旧记录，旧队列不会复活。
- **上限不由报告解除（#726）。** 被 `max_turns` 或预算打断的 run 在等人：报告和退出通知不再恢复它（原先每来一条就发一份新额度），而是排进它的队列，人的下一条消息续跑时一并读到。出错打断的照旧由报告恢复。
- **评审后补的两条。** 报告要续跑一个出错打断的 run、`run_deps` 钩子还在跑时，人先续了它、它又撞上限：`resume_interrupted` 对非人的消息重新看一次检查点为什么停，是上限就不续，`notify_chat` 下一轮把它排进队列。关服打断一个还能恢复的 run 时，它 mailbox 里没读到的报告和退出通知原先直接丢掉（刚从队列取出、还没读的也在其中），现在在记录写成 `interrupted` 之后排回记录上。
- **重启。** `sweep_stale_runs` 保留被打断记录的 `waiting_for`，队列跨重启。任务对话里被打断的 run 不留检查点，无队列可言。
- **页面不变。** 排着队的消息在 run 读到之前不显示，和卡片的队列一样。
