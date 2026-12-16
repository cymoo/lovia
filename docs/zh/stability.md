# 稳定性

本页说明 lovia 1.0 承诺跨版本保持不变的部分、不作承诺的部分，以及新版本仍能读取的已存数据。

## 版本策略

- **1.0 之前**，破坏性改动随补丁版本发布。
- **从 1.0 起**，重命名或移除下文“承诺范围”内的任何内容，都会保留弃用兼容层至少一个次版本。

[升级指南](upgrading.md)按版本列出了各次破坏性改动。

## 承诺范围

**Python API**：以下模块 `__all__` 中的名字。

| 模块 | 说明 |
| --- | --- |
| `lovia` | |
| `lovia.events` | 流式输出产生的事件类，以及它们的分类基类 |
| `lovia.tools` | |
| `lovia.plugins` 和 `lovia.plugins.mcp` | |
| `lovia.workspace` | |
| `lovia.providers` | 另含用于注册[第三方 Provider](providers.md#自定义-provider) 的 `lovia.providers` entry-point 组 |
| `lovia.transcript` | Provider 和插件使用的 entry 与 delta 类型 |
| `lovia.stores` | |
| `lovia.tracing` | |
| `lovia.testing` | |
| `lovia.context` | |
| `lovia.web` | 仅 Python API |

承诺一个类，指的是文档里写到的构造参数、方法和字段；它的其他公开成员不在承诺范围内。给 dataclass、
HTTP 响应或 SSE 帧新增字段不算破坏性改动。有三个类的成员远多于承诺的部分：

- `ChatStore`：`sqlite()`、`in_memory()`、构造函数、`get`、`list`、`search`、`delete`、
  `upsert`、`list_schedules` 和 `get_ui_data`。
- `ChatMeta`：`id`、`title`、`agent`、`created_at`、`updated_at`、`pinned`、`archived` 和
  `parent_id`。
- `ctx.workspace`：`read_text`、`write_text`、`edit_text`、`list_files`、`grep`、`run`、
  `decide_path`、`decide_command`，以及文档里写到的结果字段。进程相关的方法和结果类的类名不在承诺范围内。

`client_options()` 承诺的是[网络](providers.md#网络超时代理tls)一节展示的用法：展开到
`httpx.AsyncClient` 里，以及它的 `trust_env` 参数；其他参数是 lovia 内部用的。

`ApprovalRequired.review()` 保持[工具审批](tools.md#工具审批)里写的契约：只给建议，返回 `"allow"`
或 `"ask"`，本身不作决定；只有明确的同意才是 `"allow"`；每个请求只问一次 `approval_handler`，
复核过却没有处理的请求会被拒绝。`"ask"` 不作决定，交给人。在 `lovia web` 里，复核者的同意就是
`approval_resolved` 的 `cause: "reviewer"`。

**HTTP API**：[HTTP API](http-api.md) 中列出的路由、请求与响应结构、错误码和 SSE 帧，
标为 **UI 内部接口**的路由除外（[见下文](#不作承诺)）。

**Web 页面**：[定制页面](web-customizing.md)中的这些接口：

- 模板 block、`--lv-` 设计变量、[表单控件](web-extensions.md#表单控件)的类名和整个 `window.lovia`。
- 结构性的 `data-part` 名字：`sidebar`、`sidebar-header`、`sidebar-nav`、`topbar`、
  `topbar-actions`、`transcript`、`turn`、`tool`、`composer`、`welcome`、`view`、`sessions`、
  `new-chat` 和 `language`。页面的其他 part 可能变化。
- 替换文案的机制：`ChatUI(messages=)`，`data-i18n`、`data-i18n-title`、`data-i18n-aria` 和
  `data-i18n-placeholder` 属性，`lovia.t`，以及缺失时回退到英文的规则。页面自己的 key 名可能变化。

`lovia web contract` 从已安装的页面读出这些名字，以 JSON 输出：版本、`blocks`、`tokens`、
`parts`、`messages`（i18n key）和 `api`（`window.lovia` 的成员和事件）——所有 part 和 key 都在，
包括可能变化的那些——以及 `extensions`，即扩展用到的名字（见下文）。这些名字一旦改了，旧名字会悄无声息地失效——把输出存成快照放进你的测试，
升级时比对差异。页面写进 `localStorage` 和 `sessionStorage` 的 key 都以 `lovia-` 开头；具体的
key 名是内部实现。

**Web 扩展**：扩展作者用到的接口。[可安装扩展](web-writing-extensions.md)和[聊天桥](web-bridges.md)仍处于
Beta 阶段：1.0 之前和其他部分一样可能变化，下面这些是 1.0 会保持的：

| 接口 | 承诺范围 |
| --- | --- |
| `lovia.web.extensions` | `Extension` 和 `ExtensionContext`，以及文档里写到的字段和方法 |
| entry point 组 `lovia.web.extensions` | id 规则（即 entry point 的名字：小写字母、数字和 `-`）、入口函数的签名（传入 `ExtensionContext`，返回 `Extension`）、一个包一个 entry point |
| `ctx.events()` | lovia 的生命周期事件原样给出，每次（重新）连上时先给出它自己的 `("open", {})`，已连上的流结束时给出 `("close", {})` |
| `ctx.data` | 更新时保留，移除时删除 |
| `/ext/<id>/` | 路由前缀，与 API 相同的鉴权；其下的 `static/` 不鉴权 |
| `lovia.web.bridge` | `Bridge`、`File`、`Folder`、`Text`、`Ask`、`Notice`、`Typing` 和 `Send`，以及[聊天桥](web-bridges.md)里写到的成员；扩展列出可选目录只通过 `Bridge.folders()` |
| `lovia.web.testing` | `serve_extension` 和 `ServedExtension`，以及[测试扩展](web-writing-extensions.md#测试扩展)里写到的参数和字段 |
| `lovia web contract` | 其中的 `extensions` 键：`entry_point`、`fields`、`context`、`bridge`、`testing` 和 `connection_events` |

**内置工具名**：`read_file`、`shell`、`todo_write`、`recall_tool_result` 等。工具名会写进每条调用过它的
transcript，工具卡片、审批规则和评测也按名字匹配，所以给内置工具改名属于破坏性改动。

**命令与环境变量**：`lovia` 和 `lovia web` 命令及其子命令和参数（见 `lovia web --help`），以及文档中
列出的环境变量：CLI 的见[CLI 选项](web-ui.md#cli-选项)，Provider 的见
[模型字符串](providers.md#模型字符串)和[网络](providers.md#网络超时代理tls)，另有
`LOVIA_EMBEDDING_BASE_URL` / `LOVIA_EMBEDDING_API_KEY`。例外[见下文](#不作承诺)。

## 不作承诺

以下内容在任何版本中都可能变化：

- `lovia.runtime`。
- 不在上表各模块 `__all__` 里的名字，比如只能从子模块导入的名字。
- 实验性的扩展点，不论它们的名字从哪个模块导出：
    - 自定义 `ContextPolicy` 或 `Summarizer`，以及 Stage API（`Stage`、各 stage 类、
      `Compaction(stages=...)`、摘要提示词常量）；
    - Memory 的 `index=` 和 `notes=`；
    - Skills 的来源（`SkillSource`、`SkillCatalog`）；
    - Subagents 的 `run_child` 和 `ChildSpec`；
    - 工具的 `policies=`；
    - 自定义 `Checkpointer`（`RunHead`、`RunSnapshot`）；
    - 自定义工作区后端，以及 `ShellExecutor` 扩展点。
- 规则包 `READ_ONLY`、`DEV_TOOLS`、`IRREVERSIBLE`、`DEFAULT_BASELINE` 的内容：名字在承诺范围内，
  里面的命令和路径不在。
- `lovia.web` 的其他子模块：`lovia.web.api`、`lovia.web.config`（CLI 的模型配置）、
  `lovia.web.builder` 等。只有 `lovia.web` 本身导出的名字和上文的扩展模块在承诺范围内。
- 以 `_` 开头的名字。
- 页面的 DOM 结构、CSS 类名（表单控件的除外）、元素 id 和 JavaScript 模块（包括 `api.js`）。
- 结构性集合之外的 `data-part` 名字，以及页面的 i18n key 名。
- 只服务于内置页面的路由（[HTTP API](http-api.md) 中标为 **UI 内部接口**）：`/api/config*`、
  `/api/originals*`、`/api/workspace*`、`/api/workspaces*`、`/api/sessions/associate`、
  `/api/sessions/{id}/processes*`、`/api/sessions/{id}/summary`、`/api/sessions/{id}/grants*`、
  `/api/skills`、`/api/memory`、`/api/schedules/preview`、`/api/chat/send_now` 和
  `/api/chat/uninject`；`GET /api/sessions` 的 `per_workspace=` 参数；`PATCH /api/sessions/{id}`
  的 `background_cleared` 字段。
- 仍在实验阶段的语音输入：`POST /api/transcribe`、`create_app(transcribe=)` 和
  `lovia.web.transcribe`。
- 扩展的这几项：`/api/extensions` 路由；`<home>/extensions/` 和 `<home>/dev-extensions/` 的目录结构
  （`site-…` 目录、`extension.json`、`.removed`）和聊天桥保存的 `bridge.json`；测试服务的具体实现；
  仍在实验阶段的[在自己的应用里](web-writing-extensions.md#在自己的应用里)加载扩展（`Extensions`、`api_base_url`）；
  以及 `window.lovia.preact`，它随页面所用 Preact 的大版本变化。
- 仍处于 Beta 阶段的「打开到某条消息」：`lovia.openChat` 的 `entry` 选项、搜索结果的 `entry`，
  以及 `GET /api/sessions/{id}` 中消息的 `at`。
- CLI 的这几项：`--dev-extension`（随扩展处于 Beta）、`--reload` 和 `--reload-dir`、`--check` 输出的文字、`lovia web init` 生成的文件，
  以及环境变量 `LOVIA_MAX_UPLOAD_MB`、`LOVIA_UPLOAD_ALLOWED_EXT` 和 `LOVIA_MAX_PROCESS_LOGS_MB`。
- 写给模型或人看的文字：内置提示词、工具描述、压缩标记、日志消息，以及 `SURFACE_NOTE` 和
  `FENCE_NOTE` 的文本。

## 已存数据

新版本 lovia 能读取旧版本写下的数据：

| 数据 | 兼容方式 |
| --- | --- |
| `TranscriptEntry` JSON（`entry_to_dict` / `entry_from_dict`） | 忽略未知字段；遇到未知 `type` 抛出 `ValueError` |
| SQLite 存储（session、checkpoint、Web 聊天库、记忆索引） | 每个存储的 schema 版本记录在 `lovia_schema` 表中，迁移只追加。被更新版本迁移过的数据库会被拒绝打开，而不是按错误的结构读取 |
| `Segment.meta["context_state"]` | 自带 `version`；版本不符的状态会被丢弃并重新计算 |
| `Segment.meta["timing"]` | `{"started_at", "finished_at"}`，单位为 epoch 秒；较早的 segment 没有这一项 |
| `Segment.meta["calibration"]` | `{"input_tokens", "view_id"}`：本次运行最后一次调用的真实 input token 数，以及它测量的视图；缺失或格式不对时只少一个校准样本 |
| `Segment.meta["context_notice"]` | `CompactionNotice` 字典的列表，每个带 `position`；较早 segment 里的单个字典（没有 position）按位于该次运行末尾读取 |
| 工具输出中的 `lovia_ui` 信封 | `{"lovia_ui": {"kind", "props" 或 "from_args", "data"?}}`（见 [UI 组件](web-extensions.md#ui-组件)） |
| 消息 ref | `"<run_id>:<n>"` |
| 内置工具名 | 见上文 |
| `MEMORY.md` | 每行一条 `- fact`，其他行会被忽略，因此可以直接手动编辑 |
| `FileResultStore` | 每个值存为一个 `<key>.txt` 文件 |
| `lovia web` 的 home 里的 `config.json`（默认 `~/.lovia`），或 `create_app(settings_dir=)` 目录里的 | 忽略未知字段。旧版 lovia 写的文件照常读取；`version` 升级后，旧文件仍然读得了 |
