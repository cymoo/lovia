# Session 与 Checkpoint

**Session** 保存跨 Run 的对话历史；**Checkpoint** 保存单次 Run 的执行进度，用于崩溃恢复
和幂等处理。两者解决的问题不同，也不会相互替代。

| 如果你需要… | 使用 | 标识 |
| --- | --- | --- |
| 让下一次 Run 记得此前对话 | Session | `session_id` |
| 让同一次 Run 在崩溃后继续 | Checkpoint | `run_id` |
| 既保留对话，又恢复在途工作 | 两者一起使用 | 两个标识都需要 |

## Session

```python
from lovia import Runner, SQLiteSession

session = SQLiteSession("chat.db")

await Runner.run(agent, "我的项目叫 Atlas。", session=session, session_id="u1")
result = await Runner.run(agent, "我的项目叫什么？", session=session, session_id="u1")
# "Atlas"：第二次运行把第一次运行的 transcript 加载为历史
```

`session_id` 由调用方指定，可以按用户、线程、工单或产品中的其他“对话”实体来划分。
Runner 在运行开始时加载历史记录；运行**完成**后，将本次运行产生的 entries 作为一个
`Segment` 追加进去，其中包含 run id、entries 和不透明的单次运行 `meta`。内置两个实现：
`SQLiteSession(path, *, wal=False)` 和 `InMemorySession()`（在 `lovia.stores` 中）。

### 契约

`Session` protocol 有四个方法：`segments(session_id)`、`load(session_id)`（扁平拼接）、
`append(session_id, entries, *, run_id=None, meta=None)`、`clear(session_id)`。
主要语义来自两个性质：

- **追加式。** 不提供 `replace`：已保存运行不可变。这让恢复运行可以安全重新加载历史，
  也让运行边界和每次运行 `meta`（例如携带的[压缩状态](context.md)）保持一致。
- **按 `run_id` 幂等。** 对已保存的 `run_id` 再次 append 不会做任何事，所以重放运行不会重复写入 entries。

Runner 写入每个 segment 时都会记录用时：`meta["timing"]` 为 `{"started_at", "finished_at"}`
（epoch 秒），从运行最初开始（恢复的运行通过 checkpoint 的 `RunHead.started_at` 保留原始开始时间）
到写入为止。因此 Session 同时也是一份带时间的运行记录；记录用时之前写入的 segment 没有这一项。

中断的运行**不会**自动写入 Session，而是保留在 checkpoint 中。是否将放弃的部分结果作为
已完成 segment 写入，由**调用方**决定；内置 Web UI 会在用户停止运行时这样处理。写入前必须
移除没有对应结果的工具调用，保持 transcript 完整，可使用
`lovia.transcript.drop_dangling_tool_calls` 处理。

### 维护

除 `Session` protocol 已定义的 `clear()` 外，内置存储还允许在两种维护场景下修改已有数据。
下面几项能力（包括只读的 `search_text`）不属于 protocol，自定义存储无需实现。

长期使用的 session 可能积累大量旧工具输出。可用 `trim_tool_results` 回收空间：

```python
trimmed = await session.trim_tool_results("u1", keep_chars=400, keep_runs=1)
```

它会截断最后 `keep_runs` 次运行之前的**已存**工具输出（结构、顺序和 `call_id` 配对保持不变；
操作幂等）。在依赖它之前，先在上下文策略上配一个
[`FileResultStore`](context.md#结果存储)：归档输出仍可通过 `recall_tool_result` 恢复；
没有归档的输出被截断后就无法恢复。

`rewind` 从指定位置截去 transcript 尾部，是“编辑后重发”和“重新生成”的底层操作。
它会直接修改现有历史，不会创建分支：

```python
removed = await session.rewind("u1", keep_entries=12)
```

`keep_entries` 按 `load()` 返回的扁平视图计数。切点之后的运行会被整段删除；如果切点
落在某次运行内部，该运行会被截断，同时移除切点处失去结果的工具调用，以保证记录仍然
完整。被截断运行的 `meta` 也会清除，因为其中的上下文状态是在运行结束时计算的，已与
回退后的 transcript 不一致。`keep_entries=0` 会清空 session；切点位于末尾或超过末尾时
不做任何操作。若被回退的运行仍留有 checkpoint，也应一并删除，否则后续恢复会重新写入
已经撤销的尾部内容。

`search_text` 找出用户或助手的文字中含有某个查询词（不区分大小写）的 session。它只读，
是 [Web UI](web-ui.md) 搜索对话的底层操作：

```python
matches = await session.search_text("port 5432", limit=50)
# [TextMatch(session_id="u1", snippet="…listens on port 5432",
#            run_id="9f2c…", index=3), …]
```

每个结果都指出命中的条目：所在的运行（`run_id`），以及它在该运行条目中的位置（`index`），
取最新的命中运行里最新的命中条目。这个位置不会变成指向别的条目：运行只会追加，回退只截掉
运行的尾部，不会重新编号。

`SQLiteSession` 中，最近一次命中的运行越新，session 越靠前（`InMemorySession` 按 session
开始的先后，新的在前）；`session_ids` 把搜索限定在这些 session 里。
system prompt、推理、工具调用和结果都不参与搜索。它不建索引，而是从最新的运行往回扫，
凑够 `limit` 个 session 就停。自定义 `Session` 同样可以不实现它，没有时 Web UI 只搜对话标题。

自定义 `Session` 可以选择实现 `rewind`。只要按上述语义实现
`async rewind(session_id, *, keep_entries) -> int`，[Web UI](web-ui.md) 就会提供“编辑后重发”和
“重新生成”；Web 层会检测这个方法，没有时隐藏这两项操作。

## Checkpoint

如果运行需要在进程崩溃后恢复，或需要安全地重复提交，应启用 checkpoint：

```python
from uuid import uuid4

from lovia import CheckpointOptions, Runner, SQLiteCheckpointer

cp = SQLiteCheckpointer("runs.db")

result = await Runner.run(
    agent,
    "迁移报告格式。",
    checkpoint=CheckpointOptions(cp, f"report-migration-{uuid4().hex}"),
)
```

循环会在模型轮次后、**每个工具结果**后保存 snapshot，所以崩溃最多丢失正在执行中的工作。
`RunSnapshot` 保存本次运行自己的 entries，再加一个小的可变 head（`RunHead`）：agent 名、
usage、轮次计数、状态（`running` / `interrupted` / `completed` / `failed`）和上下文策略
携带的状态。你的 `deps` 对象**不会**被 snapshot；恢复时需要重新传入。

!!! note "实验性"

    自己实现 checkpointer（`lovia.checkpointer` 里的 `Checkpointer` 协议、`RunSnapshot` 和
    `RunHead`）可能在任何版本中变化。

### `run_id` 是幂等键

`run_id` 是 checkpoint 的**唯一、全局**键；和 session 不同，它没有作用域。所以它必须在一个
checkpointer 内唯一（UUID、job id 都可以）。id 已存在时怎么处理，由 `if_run_exists` 策略决定：

| 策略 | 已存在运行 | 没有已存运行 |
| --- | --- | --- |
| `"resume"`（默认） | 继续它（如果已完成则原样重放） | 开始新运行 |
| `"restart"` | 丢弃并重新开始 | 开始新运行 |
| `"fail"` | 抛 `UserError` | 开始新运行 |
| `"resume_only"` | 继续它 | 抛 `UserError` |

Worker 崩溃后，只需重新提交同一个调用：中断的运行会恢复；已经完成的运行会直接重放结果，
不再调用模型。两种情况都会返回答案，但有两个细节需要注意：

- **恢复时新的 `input` 会被忽略**，因为 transcript 已经带着原始输入。`run_id` 是每次运行的
  幂等键，不是对话键；对话连续性请用 session。要按 id 继续一个已知运行且不带新输入：

  ```python
  Runner.run(agent, [], checkpoint=CheckpointOptions(cp, rid, if_run_exists="resume_only"))
  ```

- **重放只会再次发送终止事件。** 钩子和输出护栏已在原运行结束时执行，不会重复运行；用量会计入
  调用方；`finish_reason` 与原运行一致（0.9.323 之前保存的 checkpoint 为 `None`）。
  session 持久化会重新应用，但因为幂等，
  可以修复“checkpoint 完成后、session 追加前”崩溃留下的窗口。

`CheckpointOptions` 还接受 `delete_on_success=True`（运行写入 session 后删除 snapshot，适合持久记录
已经在 session 里的运行；删除发生在 session 追加**之后**，两者之间的存储错误仍会留下可重放的
snapshot）和 `resume_from=`（从你自己拿到的 `RunSnapshot` 恢复）。

### 恢复运行的过程

恢复会重建运行：重新渲染 system prompt，加载 Session 历史，追加 snapshot entries，然后
**处理未完成的工具调用**（同一个轮次编号），之后循环继续。已完成结果不会重跑。没有结果的调用：

- 还没开始的（排在屏障后面，或在等一个现在才回答的审批）照常执行；
- 可能已经开始、且工具是 [`idempotent=True`](tools.md#被打断的调用与-idempotent) 的，再执行一次；
- 其余不执行：它的结果说明结果未知，由模型决定下一步。

run 干净地停下时（取消、挂起、超限、出错、调用方关闭了事件流），snapshot 会记下哪些调用可能已经开始；
硬崩溃时记不下来，所有未完成的调用都按“可能已经开始”处理。请恢复一个 run 的最新 snapshot，同一时间
只有一个所有者：经 `resume_from=` 传入的旧 snapshot 不知道之后又跑了什么。lovia 0.9.331
之前写下的 snapshot 没有这些记录，恢复时还按原来的方式：所有未完成的调用都会再执行。

恢复时用的是你传入的 Agent，所以请传入运行开始时用的那个：snapshot 记录了它的名字
（`agent_name`），未完成的运行不会以另一个名字的 Agent 继续；已完成的只是重放存下的输出，谁来要都一样。

## 两个存储的关系

```text
完整 transcript = session.load(session_id)   +   snapshot.entries
                  （所有已完成运行）             （唯一在途运行）
```

成功时顺序固定：先完成 checkpoint，再追加 session。因此一次运行不会同时处于
“已经作为完成结果持久化”和“仍然可恢复”的状态。两步之间的崩溃窗口会在下次重放时修复，因为
session append 是幂等的。

两个 SQLite 存储都接受 `wal=True`（默认关闭）：WAL journal mode 加上 busy timeout，适合多个写入者
共享一个数据库文件，比如一个文件里有多个 store，或多进程部署。

跨 lovia 版本时，每个 SQLite 存储会在自己文件里的 `lovia_schema` 表中记录表结构版本，首次打开旧数据库时
自动迁移。如果数据库已被更新版本的 lovia 迁移到当前版本不认识的版本，会直接报错并提示升级 lovia，
而不会用错误的表结构去读。读取已存条目则是宽松的：当前版本不认识的字段会被忽略，所以新版本写入的
数据仍能读出；只有未知的条目 `type` 才会报错。

## 使用建议

- **复用已完成的 `run_id` 会忽略你的新输入**，这是设计（重放）。如果你想要“对话的下一轮”，
  那是 session，不是 checkpoint。
- **读取类工具请标 `idempotent=True`。** 不标的话，被崩溃打断的读取在恢复时不会重跑，模型
  会被告知结果未知，只能再调一次。反过来，给扣费、发送类工具标上它，崩溃可能导致重复扣费。
- **跨 session 的 `run_id` 碰撞不会破坏数据，但会让语义混乱。** checkpointer 是全局的；
  两个“运行”共用 id，对它来说就是同一个运行。请生成 id，不要从用户输入拼。
- **`InMemory*` 存储无法跨进程存活。** 它们用于测试和临时聊天；把
  `lovia.stores.InMemoryCheckpointer` 和“崩溃恢复”配在一起就不合适。

## 延伸阅读

- [核心概念：Session 与 Checkpoint](concepts.md#session-与-checkpoint)：关键区别
- [上下文管理](context.md)：携带状态和结果存储
- [Web 服务端](web-server.md)：内置服务端如何接入 Session
- 示例：[`05_sessions.py`](../../examples/05_sessions.py)，
  [`15_resume.py`](../../examples/15_resume.py)
