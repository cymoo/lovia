# 自己的 Agent，模型在页面里配：`create_app(settings_dir=)`

> 状态：第 1 期已实现（#776，v0.9.379），第 2 期已实现（v0.9.380），第 3 期已实现（v0.9.381），第 4 期（用户文档）已写（v0.9.382）；§6 的决定都已定（第 5 条：拒绝）。与本文的出入见文末"实现时的出入" · 2026-12-07 · 范围：只改 `lovia/web`（`config/runtime.py` 拆成两半、`app.py` 一个参数、`api/config.py` 拆路由、`api/__init__.py` 两个 feature、设置页和 composer 的几处门控）。core 不动；`lovia web` 的行为不变。
>
> v0.9.384：追问建议的单独请求和 `followup_model` 已移除，改为主模型在回答里写 `#ask` 链接；下文 aux 只管标题。
>
> 行号指向 `main`（`a6800306`，v0.9.369）。标"（推断）"的是读代码推出来、没跑过验证的。相关：[web-single-agent-and-entry.md](web-single-agent-and-entry.md)（第 2 期 `default_app`、第 5 期模型跟对话走、"不做"一节）。

## 摘要

**问题。** lovia web 只有两个入口：`default_app(customize=)` 给你整个 lovia 助手（Settings、模型 chip、首次设置、记忆、定时、子代理），`customize` 只能往上加东西、不能换模型、换掉的基础指令每个对话都会被重建；`create_app(agent)` 原样托管你的 Agent，但没有任何 Settings，模型写死在代码或环境变量里。自己做 harness 的人（`lovia-db-agent`、`lovia-react` 都用 `model_from_env()`，最终用户得去填 `.env`）要的是中间那一档：**我的 Agent（我的指令、工具、插件，可以没有工作区），但模型连接和 API key 由最终用户在页面里配，每个对话能选模型，没配时给首次设置页。** 今天做不到，除非拿走整个 lovia 助手。

**建议（方案 b）。** 给 `create_app` 加一个参数，不加新的公开名字：

```python
create_app(agent, settings_dir="~/.my-app")   # agent 构建时 model=None
```

目录里的 `config.json` 与 `lovia web` 的格式完全相同（version 4）。页面上只有 **设置 → 模型**、composer 的模型 chip、首次设置页；助手、技能、MCP、网页搜索、语音不出现。**没有工厂回调**：Agent 只建一次，每次运行由服务端把对话选中的模型放上去——这正是今天"每条对话选模型"已经在做的 `on_model` clone（`builder.py:611–635`），默认模型也走同一条路。内部把 `ConfigRuntime` 拆成"模型"和"lovia 助手"两半：读 `config_runtime` 的地方，9 处只关心模型、7 处只关心助手，只有绑定和 rebinding 守卫两边都要（见 §1.3），缝本来就在那里。

**代价。** 公开面：`create_app` 多一个参数；HTTP 上 `features.chat_model` 的含义从"对话能选模型"扩成"模型在页面里配（并能按对话选）"。代码：约 4 个 PR，生产代码净增约 200 行（Python ~150、JS ~40），测试约 300 行，文档中英各 ~70 行。`default_app` 的签名、行为、`customize` 语义都不变。

**要你定的三件事**（详见 §6）：

1. **形状**：b（`create_app` 的参数）还是 a（`default_app(agent=…)`）。建议 b。
2. **页面怎么知道只有模型页**：复用已有的 `features.chat_model`，还是新加 `features.models`。建议复用。
3. **Agent 自带模型怎么办**：拒绝（`UserError`，"模型来自设置页，构建时 `model=None`"），还是作为未配置前的兜底。建议拒绝。

## 1. 背景：今天怎么耦合的

### 1.1 两个入口

- `default_app`（`default.py:71–192`）：`protect_home` → `load_active(home)` → 建 `Deployment` 和 `ConfigRuntime`（`:138–144`）→ 有工作区就建 `WorkspaceSwitch`，其 `build/agent_for/agent_for_remote` 都是 runtime 的方法（`:145–156`）→ 已配置就 `runtime.build()` 得到 `{lovia: agent}` 和 aux 模型（`:159–165`）→ `create_app(agents, max_turns=runtime.max_turns(), followups=runtime.followups, title_model=aux, followup_model=aux, config_runtime=runtime, …)`（`:173–192`）。
- `create_app`（`app.py:265` 起）：`config_runtime` 参数文档写明"留空；要设置页就调 `default_app`"（`app.py:384–394`）。传了它才允许空的 agents（首次设置状态，`:401`），并且和 `transcribe=` 互斥（`:417`）；`bind(deps)` 并设置 DNS rebinding 守卫（`:508–512`）。

`config_runtime` 不是公开 API：`lovia.web.config` 在 `stability.md:61–63` 列为不保证，`/api/config/*` 也不在 HTTP 约定里（`stability.md:31–33`、`:75–76`）。这是本设计能自由调整内部的前提。

### 1.2 `ConfigRuntime` 持有什么（`config/runtime.py`）

| 成员 | 行 | 关于 |
| --- | --- | --- |
| `loaded`、`config`、`_save`、`catch_up`、`writable` | 94, 148, 395, 400, 167 | **模型**（其实是"这份文件"：读、原子写、接住手改） |
| `serveable`、`configured` | 177–191 | **模型**：有默认 profile 且官方端点有 key |
| `apply()`：先建后存再换；换 registry、退役旧 provider、换 aux、发 `config_changed` | 416–525 | **模型**为主；其中 `max_turns` 一行（461）是**助手** |
| `on_model`、`_served`、`_chat_models`、`_retire*` | 293–351, 136, 529–566 | **模型**：每条对话的模型、provider 缓存与退役 |
| `_route`（进程级 `LOVIA_HTTP_TRUST_ENV`） | 152–165 | 设置 → 通用 → 系统代理；进程级，注释写明"一个进程一个 lovia web" |
| `build()` | 206–256 | 一半一半：从 profile 建 provider 是**模型**；`build_agent(...)`（244）是**助手** |
| `deployment`、`_memory`、`mcp`、`project_mcp`、`originals`、`question_channel`、`customize` | 93–132 | **助手** |
| `max_turns()`、`followups()` | 258, 353 | **助手**（`assistant.max_turns`、`assistant.followups`） |
| `workspace_for`、`agent_for`、`agent_for_remote` | 264–291 | **助手**：每个对话按设置页和 `AGENTS.md` 重建指令和技能 |
| `transcriber()`、`take_seconds()` | 365–391 | **助手**（设置 → 语音） |
| `keeps_awake`、`launch_trust_env` | 143, 139 | **助手**（通用页的两行） |

`build_agent`（`builder.py:465–593`）就是"lovia 助手"本身：工作区、技能、Todo、Scheduling、Introspection、Goal、originals、Memory、MCP、web 工具、视觉工具、子代理 `lovia.sub`、`ask_human`、图表/表格/页面、`SURFACE_NOTE`，最后过 `customize`。它和模型相关的只有三处：`provider` 参数、按 `profile.context_window` 建 `Compaction`（497）、视觉工具（529）——而这三处 `on_model`（`builder.py:611–635`）在每次运行时已经能重新做一遍。

### 1.3 谁在读 `deps.config_runtime`：真正的缝

| 调用处 | 用来 | 属于 |
| --- | --- | --- |
| `api/deps.py:745` `check_chat_model` | 请求里的 `model` 是否是已配置的 profile | 模型 |
| `api/deps.py:766` `run_model` | 这次运行在哪个 profile id 上 | 模型 |
| `api/deps.py:777` `on_chat_model` | 把对话的模型放到 Agent 上 | 模型 |
| `api/__init__.py:86` `features.chat_model` | 页面能否选模型 | 模型 |
| `subagents.py:182` `_own_clone` | 有 runtime 时 spawn 的模型按 profile id 由 runtime 放 | 模型 |
| `subagents.py:277–292` | 子任务的模型（spawn 选的 / 父对话的 / 默认） | 模型 |
| `subagents.py:615` `_wire` | `Subagents.current_model` 接上 | 模型 |
| `introspection.py:338` | 自省里列出已配置模型 | 模型 |
| `app.py:401` | 允许空 agents（首次设置） | 模型 |
| `api/__init__.py:42` `_workspace_modes` | 新对话默认权限 = `assistant.mode` 经 `Deployment` 裁剪 | 助手 |
| `api/__init__.py:60` | originals 路由 | 助手 |
| `api/__init__.py:85` `features.settings` | 页面显示整套服务器设置 | 助手 |
| `api/agents.py:88` | `AgentInfo.mode` 同上 | 助手 |
| `api/deps.py:858/864` | 语音转写器（两处算一处） | 助手 |
| `app.py:417` | 和 `transcribe=` 互斥 | 助手 |
| `__main__.py:636` | CLI 启动摘要 | 助手 |
| `app.py:508–512`、`:646` | 绑定、rebinding 守卫、`allowed_hosts` | 两者都要 |

`api/__init__.py:98–101` 挂整个 config 路由。路由本身也能按同一条线切开（`api/config.py`）：

- **模型**：`GET ""`（只取 `configured/missing/writable/scope.label/scope.exists/defaults/models/roles`）、`POST /models`、`PUT|DELETE /models/{id}`、`POST /models/{id}/duplicate`、`PUT /roles`、`POST /test`（504–600、999–1051）。
- **助手**：`/search`、`/search/test`、`/proxy`、`/keep-awake`、`/voice`、`/skills`、`/assistant`、`/mcp*`、`/project/mcp`，以及 `GET` 里的 `search/skills/mcp/assistant/permissions/proxy/keep_awake/voice/scope.history/scope.memory`。

### 1.4 页面

- `main.js:305–306`：`store.canConfigure = features.settings`，`store.configured = info.configured`（`api/__init__.py:73` 定义为 `bool(deps.agents)`）。**`features.chat_model` 今天页面完全没读**（只出现在 `schemas.py:354` 和 `http-api.md:225,257`），两个 flag 现在恒等。
- 设置页：`settings.js:369–386` 和 `settings-model.js:11–17`——`canConfigure` 一个开关同时决定 模型/助手/技能/MCP/搜索/语音 六页；通用页的"保持唤醒、系统代理"两行也是它（`settings.js:183`）。记忆页按 Agent 有没有 Memory（`memory.js:30`），与设置无关。
- 模型 chip：`model-chip.js:243` 仅 `canConfigure`；它读 `cfg().models/roles`。
- 首次设置：`chat-welcome.js:34`（`canConfigure && !configured` 时画 SetupHero，按钮发 `open-model-settings`，由 chip 的 init 接住）、`models-pane-view.js:491`（首个模型保存后的引导）、`config.js:60–74`（首次配置后 reload）。
- 错误行里的"打开模型设置"按钮：`notice-rows.js:66`。
- 关于页：`about-pane.js:23` 读 `config?.assistant.memory`——`assistant` 缺席时会抛 TypeError（读到的，需要改）。

### 1.5 现实中的 harness

- `~/repo/lovia-db-agent/db_agent/app.py`：`build_agent(settings, db, *, model=None)` 自建 Agent（自己的指令、SQL 插件、Skills、Memory、可选工作区、图表工具），`model=model or model_from_env()`，`create_app(agent, db_path=…, ui=ChatUI(...), max_turns=…, followups=…)`。README 让用户 `cp .env.example .env` 填 `LOVIA_MODEL` 和 key。
- `~/repo/lovia-react/backend/app/main.py`：同样 `model_from_env()`，`create_app(build_agent(), ui=ChatUI(...))`。

两者都想要"我的 Agent + 用户在页面里填 key"，都不想要 lovia 助手的指令重建、技能、MCP、定时任务等。需求证据只有这两个内部仓库；我没有查 GitHub issue 里有没有外部用户提过——这件事值不值得做，先请你确认。

## 2. 目标与非目标

**用户的一件事：** "我托管自己的 Agent，让最终用户在页面里填模型连接和 key、每个对话选模型、第一次打开时被引导去配置。"

**目标**

- 自己的 Agent 原样托管：指令、工具、插件、hooks、工作区（或没有）都是代码里写的那样，不被重建。
- 设置 → 模型、模型 chip、首次设置页，与 `lovia web` 一致，同一份 `config.json` 格式。
- 每条对话的模型、子任务的模型、aux（标题/追问）、视觉、上下文窗口、`max_tokens` 按 §3.3 解析。

**非目标**

- 页面里配置 lovia 助手的其它部分（指令、技能、MCP、搜索、语音、权限）。要这些就用 `default_app`。
- 给 harness 作者一个"挑选哪些设置页"的通用机制。
- 两个进程共用一份 `config.json` 时实时同步（今天也没有：另一方的保存要等本方下次写入时的 `catch_up` 或重启才生效）。
- 子代理在 spawn 时从配置列表里挑模型（§3.3）。

## 3. 方案

### 3.1 公开面

```text
def create_app(
    agent_or_agents: Agent | Mapping[str, Agent],
    *,
    ...,                                   # 现有参数不变
    settings_dir: str | Path | None = None,
) -> FastAPI:
```

文档草稿：

> `settings_dir` is a directory whose `config.json` keeps the model connections **Settings → Models** edits — the same file, in the same format, as `lovia web`'s home. With it, build your agents with no model (`model=None`): every run is on a configured one — the chat's pick, else the default — and until one is configured the page shows the first-run setup. Settings shows Models only; the rest of your agent stays as you built it.

用法：

```python
agent = Agent(name="data-analyst", instructions=..., tools=[...], plugins=[db])  # no model
app = create_app(agent, settings_dir="~/.db-agent", db_path="data/chats.db")
```

新增公开名字：0。`lovia.web.config` 仍然不保证；`config.json` 的格式事实上被库用户依赖了（见 §6 Q7）。

### 3.2 Agent 拿到什么、什么时候

没有工厂。服务端保存一份**模板**（传入的 Agent，`model=None`），served registry 里放的是模板的 clone：

| 时刻 | 发生什么 |
| --- | --- |
| 启动，文件已可服务 | `served[name] = on_model(template, provider(default), profile, vision_tool)` |
| 启动，未配置 | registry 为空 → `/api/info.configured=false` → 首次设置页（与 `default_app` 同一状态） |
| 设置 → 模型 保存 | `apply()` 同上重建 served（只是 clone，不重新执行用户代码），然后照旧换 registry、退役旧 provider、换 aux、`_wire`/`_carry_over` 子代理、发 `config_changed` |
| 每次运行 | 不变：`on_chat_model` 对非默认的选择再 clone 一次（`runtime.py:293–340`） |

为什么不要工厂 `build(model) -> Agent`：模板 + clone 已经覆盖"默认模型""每条对话""子任务"三处；需要在工具里用当前模型的人，运行时有 `ctx.agent.model`。工厂只在"Agent 的构造依赖于模型"时有用，现在没有这样的用例——拒绝之前不设计。若签名把 `WebConfig` 也传进去（选项 a 的变体），就把不保证的 `lovia.web.config` 拖进了公开签名。

### 3.3 各项怎么解析

| 项 | 解析 | 改动 |
| --- | --- | --- |
| 默认模型 | `roles.chat` 的 profile（`schema.py:499`） | 无 |
| 每条对话的选择 | `on_chat_model` → `runtime.on_model`，原样 | `_served()`（`runtime.py:347`）按 `deps.default_agent` 取而不是写死 `"lovia"`，否则默认模型会多建一个 provider（推断，功能上仍对） |
| 子任务（fresh） | spawn 没选 → 父对话的模型（`subagents.py:290`）或默认；由 supervisor 的 `on_chat_model` 放上（`supervisor.py:1818`）。子 Agent 自带的模型会被对话的模型替换（推断，和 `default_app` 一致） | 无 |
| 子任务 spawn 时选模型 | **不提供**：`Subagents(models=)` 的说明表由 `build_agent` 从配置生成（`builder.py:567`），用户自己的插件没有这张表，`current_model` 接上也无效（`plugins/subagents.py:1125`） | 无 |
| fork | 父运行的模型 | 无 |
| aux（标题、追问） | `apply` 设 `deps.title_model/followup_model`，未指派则用 Agent 自己的模型（即对话的默认） | `create_app(title_model=/followup_model=)` 与 `settings_dir` 同传时拒绝，和 `transcribe`+`config_runtime` 同一做法 |
| 追问开关 | `create_app(followups=)`，用户的 | 无 |
| 视觉 | `on_model` 在"模型不能看图、配了视觉 profile、Agent 有本地工作区"时挂 `describe_image` | `runtime.on_model` 现在用 `resolve_workspace(self.deployment)` 判断有没有工作区（`runtime.py:333`）；模型模式改用 `workspace_of(agent)` |
| `context_window` | profile 的窗口 → `Compaction(context_window=)` | **要修**：`builder.on_model` 只在已有 `Compaction` 且窗口不同时替换（`builder.py:625–630`）；用户的 Agent 通常 `context_policy=None`，于是 profile 填的窗口被忽略。改成 `None` 时也放一个按窗口的 `Compaction`（约 3 行）。用户自己的非 `Compaction` 策略、以及 `create_app(context_policy=)` 照旧优先 |
| `max_tokens` | 随 provider（`provider_from_string(max_tokens=)`，`runtime.py:328`） | 无 |
| `max_turns` | `create_app(max_turns=)`；文件里的 `assistant.max_turns` 不读 | `apply` 里那一行（461）只属于助手 |
| 顶层 `trust_env`（系统代理） | **不读**：`_route` 改的是进程级环境变量，一个进程里多个 app（`lovia-multiuser` 那种每用户一个 `create_app`）会互相覆盖。每个 profile 自己的 `trust_env` 照常生效 | `_route` 只属于助手 |

### 3.4 页面

| 设置页 / 元素 | `lovia web` | `settings_dir` | 门控 |
| --- | --- | --- | --- |
| 通用（浏览器偏好）、外观、关于 | 有 | 有 | 总是 |
| 通用 → 保持唤醒、系统代理 | 有 | 无 | `features.settings` |
| 记忆 | Agent 有 Memory 时 | 同左 | Agent（`features.memory`） |
| 模型 | 有 | 有 | **`features.chat_model`** |
| 助手、技能、MCP、网页搜索、语音 | 有 | 无 | `features.settings` |
| 模型 chip、首次设置页、"打开模型设置"按钮、首次配置后 reload | 有 | 有 | **`features.chat_model`** |

已有的 flag 足够：`settings` 收窄为"lovia 助手的服务器设置"，`chat_model` 扩为"模型在页面里配置，对话可选"。`default_app` 两个都是 true，页面行为不变；裸 `create_app` 两个都是 false，不变。

JS 改动点：`main.js:305` 多读一个 `store.hasModels`；`settings-model.js:11` 的 `tabGroups` 分成 `models` 和 `configure`；`settings.js:374`、`model-chip.js:243`、`chat-welcome.js:34`、`config.js:74`、`notice-rows.js:66`（`models` 分支）改看 `hasModels`；`about-pane.js:23` 加 `?.`。模型页里"给助手的说明"字段在这种模式下没有作用（只给 spawn 选模型用），保留不藏。

### 3.5 内部结构（实现者可调整）

- 从 `ConfigRuntime` 拆出 `ModelRuntime`（`config/models.py`，内部）：文件（`loaded/_save/catch_up/writable`）、`serveable/configured`、`apply`（通过注入的 `build(config) -> (agents, aux)` 建）、`on_model/_served/_chat_models`、退役、`bind`、rebinding 守卫字段。
- `ConfigRuntime` 留下助手的部分并持有一个 `ModelRuntime`，给它 `build`（即现在的 `build_agent` 那条路）和一个 `on_applied(previous, config)`（`max_turns`、`_route`）。
- `RouterDeps` 加 `models: ModelRuntime | None`；§1.3 表里标"模型"的 9 处改读它，标"助手"的 7 处继续读 `config_runtime`。`default_app` 两个都给；`create_app(settings_dir=)` 只给 `models`。
- `build_config_router` 拆为 `build_models_router(models, deps)` 和 `build_assistant_router(runtime, deps)`；`GET /api/config` 由前者给模型字段，后者存在时合并它的字段（`/api/config*` 不在约定里，可以自由改）。
- `create_app(settings_dir=)`：`protect_home(dir)`（同样拒绝 Git 根、非全忽略的 `.gitignore`）→ `load_active(dir)` → `ModelRuntime(build=模板 clone)`。

### 3.6 拒绝的组合（启动时 `UserError`，带 `hint`）

- 模板 Agent 自带 `model`（Q3）。
- `title_model=` 或 `followup_model=` 与 `settings_dir=` 同传。
- `config_runtime=` 与 `settings_dir=` 同传（内部参数，防误用）。
- `settings_dir` 目录位于某个被托管 Agent 的本地工作区根之下（Q5）。

## 4. 备选与取舍

| | 形状 | 公开面 | 对 `default_app` 的影响 | 判断 |
| --- | --- | --- | --- | --- |
| **a** | `default_app(agent=…)`，或 `customize` 换成工厂 `build(model, config) -> Agent` | 一个参数；工厂版还把 `WebConfig` 带进公开签名 | `default_app` 变成"助手，或者不是助手"：`WorkspaceSwitch.agent_for` 每个对话按 `assistant.instructions` 重建指令（`runtime.py:277`，会覆盖用户的指令）、originals/Scheduling/Memory/MCP 都是 `build_agent` 加的、助手页的四个开关对用户 Agent 无效却仍显示。每处都要 `if agent is not None` | 否。和 `web-single-agent-and-entry.md` 定下的"`default_app` = 成品"冲突，Settings 会显示不起作用的页 |
| **b** | `create_app(agent, settings_dir=dir)`，只有模型页 + chip + 首次设置 | 一个参数；一个 HTTP flag 换说法 | 无（内部拆分后行为不变） | **建议**。需要推翻上一份设计的"不做：给 `create_app` 的页面加设置页"——那一条的理由是"嵌入方在代码里配置"，而这里的配置者是嵌入方的最终用户，不是嵌入方 |
| **c** | 公开 `config_runtime` 原样 | `ConfigRuntime`、`Deployment`、`LoadedConfig`、`load_active`… 全进 1.0 约定 | 无 | 否。而且做不到：`ConfigRuntime.build` 总是建 lovia 助手（`runtime.py:244`），第一次保存就把你的 Agent 换成 `lovia`。上一份设计已拒绝公开这些积木 |
| **d** | 什么都不做，写一份 recipe | 0 | 无 | 否。做不到 chip 和首次设置（页面只看 `features.settings`，只有 `config_runtime` 能让它为真），也做不到每条对话选模型（`check_chat_model` 在没有 runtime 时 404，`deps.py:745–751`）。能做到的是"一个全局模型"：一个 `registerView` 表单 + 一条自己的保存路由 + 改 `app.state.deps.agents`（内部对象）+ 自己的原子写和 key 掩码——估计 Python ~60 行、JS ~60 行，且依赖不保证的内部。不是 ~10 行 |

b 的两个变体：

- **b′ 公开一个 `ModelSettings(home=…)` 类**：现在只有一个字段，路径就够。以后要加字段时（比如只读模式）再引入类，1.0 之前没有 shim 负担。不选。
- **b″ 工厂 `create_app(agent_factory, …)`**：见 §3.2，没有用例。不选。

## 5. 不变的部分

- `lovia web` CLI：参数、启动摘要、首次设置、全部设置页及其行为。`default_app` 签名、`customize` 语义。
- `config.json`：格式与 `version: 4`（`schema.py:334`）不变。模型模式读写同一个 `WebConfig`；它不碰的段落（`assistant`、`mcp`、`voice`…）按原样写回（保存的是整份内存中的文档，`catch_up` 先接住手改）。可以和 `lovia web` 共用一个目录（共享 key），代价是两边的默认模型互相影响。
- 存储的对话：`ChatMeta.model` 仍是 profile id，`None` 跟随默认。之后去掉 `settings_dir` 的 app，旧对话照常运行（`on_chat_model` 在没有 runtime 时原样返回）。
- 不传 `settings_dir` 的 `create_app`：`features.settings` 与 `features.chat_model` 仍为 false，路由集合不变。
- HTTP 约定：flag 名字不变；`/api/config*` 仍不在约定内。

## 6. 决定（2026-12-07，Neo："按你推荐的来"）

1–4、6、7 已定，按下面每条的建议。第 4 条的名字改了：定为 **`settings_dir`**，不用原先的
`model_` + `settings`——core 已有 `ModelSettings` 类（`providers/base.py:44`，采样参数），
那个名字接一个路径会被读成传那个对象，而值其实是个目录。本文其余各处的
参数名已同步改成 `settings_dir`。第 5 条 Neo 问了"会不会误伤别的 `config.json`"，解释后（只按
`settings_dir` 这一个目录的位置判断，不按文件名）他同意：目录在工作区内时启动报错，其余写文档。
实现用 Opus 子代理（Neo："使用opus子代理搞"）。第 6 条可能要重看：Neo 打算移除
`followup_model` 及追问的单独请求，设计见 `web-followups-inline.md`（另一个本地分支）。

需求的前提（证据只有两个内部仓库）Neo 没有单独表态；"按你推荐的来"我理解为同意做。

1. **形状：b 还是 a？** 建议 **b**（§4）。
2. **页面门控：复用 `features.chat_model`，还是新加 `features.models`？** 建议**复用**：它今天和 `settings` 恒等且页面没读，"能选模型"必然意味着"有模型列表可配"；新 flag 是一个新公开名字。代价是 `http-api.md:257` 那一行改说法。
3. **模板自带 `model`：拒绝，还是当未配置前的兜底？** 建议**拒绝**。兜底意味着同一个 app 有两个模型来源，首次设置页何时出现、chip 显示什么都要另讲规则。迁移成本是把 `model_from_env()` 换成 `None`。
4. **参数名。** 定为 `settings_dir`（"设置存在这个目录里"；以后页面多存别的设置也不用改名）。原先建议的名字和 core 的 `ModelSettings` 撞义，见上；`models_home` 更像 CLI 的 `--home`，容易被以为聊天记录也在那。
5. **key 文件对 Agent 的可见性：只写文档，还是启动时拒绝"目录在工作区根之下"？** 建议**两者都做**：拒绝那一种（~10 行，和 `protect_home` 拒绝 Git 根同理），文档说清楚剩下的风险——core 基线只拒绝 `~/.lovia/config.*`（`workspace/rules.py:201`），coding 模式能读工作区外的文件，所以放在别处的 `config.json` 在 coding 模式下仍可能被 shell 读到。更强的做法是把配置路径注入每个被托管 Agent 的本地工作区 `denied_paths`，但那要改写用户的工作区插件，我倾向不做。
6. **aux 与 `title_model=`/`followup_model=`：拒绝同传，还是用户的优先、aux 只在用户没给时生效？** 建议**拒绝同传**：一个来源，规则一句话。
7. **`config.json` 进不进 `stability.md` 的"存储的数据"表？** 它从此是库用户的应用也会写的文件。建议**进**，只写一行"读旧版本写的文件；`version` 升级时旧文件照读"——这是现在已经在做的事（`schema.py:457` 的 v<4 处理）。

## 7. 分期

各期可独立合并，各发一个补丁版本。行数是粗估。

| 期 | 内容 | 生产代码 | 测试 |
| --- | --- | --- | --- |
| 1 | 内部拆分：`ModelRuntime` 出 `ConfigRuntime`；`RouterDeps.models`；9 处调用改读它；config 路由拆两半；`GET /api/config` 合并输出。**不改行为** | `runtime.py` 约 +180/−150，调用处约 ±30，`api/config.py` 约 +30 | 现有 `tests/web` 全部不改即过（`test_config_api.py`、`test_chat_model*.py`、`test_default_app.py` 是主要防线）；加一条：`default_app` 的 `GET /api/config` 键集合与拆分前相同 |
| 2 | `create_app(settings_dir=)`：模板、`build`、§3.6 的拒绝、`features` 两个 flag、`on_model` 的窗口修正、`_served` 按默认 Agent、视觉按 `workspace_of(agent)` | 约 +100 | 新文件 `tests/web/test_settings_dir.py`（照 `test_chat_model.py` 的做法 monkeypatch `provider_from_string`）：未配置时 `configured=false`、`chat_model=true`、`settings=false`；`POST /api/config/models` 后 Agent 上线，指令/工具/插件是用户的、provider 是配置的；对话选别的模型；`PUT /api/config/assistant` 404；模板带模型被拒；profile 的 `context_window` 到达 `Compaction`；`title_model=` 同传被拒；目录在工作区内被拒；子任务跑在对话的模型上 |
| 3 | 页面门控（§3.4） | JS 约 +40/−15 | `tests/web/js` 里 `tabGroups` 的单测；一个有针对性的浏览器测试（新站点 app）：首次设置页 → 加模型 → chip 出现、设置里没有"助手"页 |
| 4 | 文档：`web-server.md` 的"Two ways in"加第三行和一个小节；`web-ui.md` 的"Serve your own Agent"一句；`http-api.md` 两个 flag 的说法；两份 README 的速查表；Q7 定了就改 `stability.md` | 中英各约 +70 | — |

第 1 期是唯一有风险的一步（动 `apply` 的顺序和退役逻辑），所以单独发、不改行为。2–4 也可以合成一个 PR。

## 8. 我会砍掉的

本方案里对"那一件事"不是必需的部分：

- **视觉 profile 对用户 Agent 生效**：§3.3 那一行改动（`workspace_of(agent)`）。不做的话，用户 Agent 上视觉角色不起作用、但模型页仍显示它的选择框。留着只因为改动只有 2–3 行；若实现时发现牵扯更多就砍。
- **"目录在工作区内"的拒绝**（Q5）：可以只写文档。
- **`_served` 按默认 Agent 取**：不改也能工作，只是默认模型多一个 provider 实例。属于顺手修。
- **多 Agent（mapping）**：不刻意支持也不刻意拒绝；它是现有 `create_app` 的形状，所有 Agent 用同一个默认模型。不为它写额外代码或文档段落。

本方案已经砍掉、请不要在评审中加回来的：

- 工厂回调、公开的 `ModelSettings` 类、把 `WebConfig` 放进公开签名。
- 子代理 spawn 时从配置列表选模型。
- 顶层系统代理、保持唤醒、语音、助手/技能/MCP/搜索页在模型模式下出现（要语音就在代码里传 `transcribe=`）。
- 两个进程共用一份 `config.json` 的实时同步。
- 让最终用户在页面里改 `max_turns`。

## 实现时的出入

第 1 期（#776）：

- **`ModelRuntime` 拿到四个回调，不是两个。** `_route` 必须在 build 之前执行，并在 build 或保存失败时恢复，放不进 `on_applied`，所以多一个 `prepare(config)`；`on_applied` 只管 `max_turns`。第四个是 `chat_model(profile)`：对话选中的模型的 provider 和视觉工具。
- **config 路由共用一个 `ConfigDocument`**（守卫、`copy`、`apply`、`GET` 的正文），两个路由都从它来：`build_models_router(doc)`、`build_assistant_router(doc, runtime, deps)`。

第 2 期：

- **目录子代理要补一处。** §3.3 说子任务"无改动"，对 fork 和自克隆成立，对目录里的子 Agent 不成立：它在这种模式下也是 `model=None`，任务会以"没有配置模型"失败。`subagents.py` 里加了一条：有 `ModelRuntime` 且子 Agent 自己没有模型时，任务钉在对话的模型上，和 fork 一样记在任务对话里。
- **视觉是收窄，不是按 Agent。** 对话选中的模型按 profile 缓存，不按 Agent。所以只在**每个**模板 Agent 都有本地工作区时才挂 `describe_image`；有的有、有的没有时都不挂。单 Agent 的情况与 §3.3 一致。
- **两条已有的错误多了 `hint`**："no … configured" 和对话选中模型的未知厂商前缀。文字没变，`default_app` 也会看到这两条 hint。
- **第 5 条（Q5）定为拒绝**：`settings_dir` 位于某个 Agent 的本地工作区根之下时启动报错，只按目录位置判断；检查在 `protect_home` 之前，被拒绝的目录不会被创建。
- **这一期没有写用户文档，页面也还没有门控**（第 3、4 期）：参数已经可用，页面到第 3 期才显示模型页。

第 3 期：

- **`store.hasModels`（`features.chat_model`）管模型页、chip、首次设置、错误行的"模型设置"按钮和首次配置后的 reload；`store.canConfigure`（`features.settings`）只管助手的那几页。** 与 §3.4 的表一致。错误行里"改轮数上限"的按钮和 MCP 提示里的"MCP 设置"按钮留在 `canConfigure`。
- **关于页多做了一点**：除了 `?.`，"配置文件"一行在这种模式下也显示（§3.4 写的是"关于：总是"）；讲命令行参数的脚注仍只在 `canConfigure` 时显示。
- **三处文案在这种模式下不准确，按事实改了**（§3.4 没有提到）：
  - 首次设置页的正文在这种模式下不提 lovia（"需要一个模型端点才能开始对话…"）；`default_app` 的句子不变。
  - "也可以直接编辑 …"后面是服务端报告的真实路径（关于页"配置文件"一行的同一个值），两种模式都是。默认 home 下 `default_app` 的文字不变，用 `--home` 时显示的是那个 home 里的文件。
  - 模型表单高级项里系统代理的提示，在这种模式下是"跟随全局：按服务启动时的设置"：顶层 `trust_env` 不读，profile 没设时就是进程启动时的 `LOVIA_HTTP_TRUST_ENV`，没设则走系统代理。

## 参考

- 本仓库：`docs/design/web-single-agent-and-entry.md`（第 2、5 期，"不做"）、`docs/design/web-scopes-and-agents.md`、`docs/en/web-server.md`（Two ways in）、`docs/en/web-ui.md`（Models and switching、The assistant、Settings that apply without a restart）、`docs/en/http-api.md`（features）、`docs/en/stability.md`。
- 证据：`~/repo/lovia-db-agent/db_agent/app.py`、`~/repo/lovia-react/backend/app/main.py`（只读）。
