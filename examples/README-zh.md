# lovia 示例

[English](./README.md)

每个编号示例都是自包含、可直接运行的小脚本，对应一个功能。按顺序读完就是一遍
框架之旅；任何一个文件复制出去就是一个起点。每项功能的完整指南都位于
[`docs/zh`](../docs/zh/README.md)。

想运行首页的 Agent？[订阅用户流失分析](subscription_analysis/README-zh.md) 演示了脚本调用、流式输出和 Web 应用。

## 准备

运行编号示例前，在仓库根目录执行以下命令。

```bash
pip install -e ".[examples,web]"     # 在仓库根目录执行
cp .env.example .env                 # 然后设置 LOVIA_MODEL 和你的 API key
python examples/01_hello.py
```

`LOVIA_MODEL` 决定编号示例使用的模型：OpenAI-compatible 服务使用其提供的裸模型名，
Anthropic-compatible 服务使用 `anthropic:<model>`。把 `OPENAI_BASE_URL` 指向任意
OpenAI-compatible 服务
（DeepSeek、Ollama、vLLM 等），模型名直接写服务提供的裸名即可。
需要写文件的脚本一律写入 `tmp/`（已被 gitignore）。

两个编号示例完全离线、无需 key：`10_custom_provider.py` 和 `19_workspace.py`。

## 学习路径

### 基础

| 文件 | 展示内容 |
| --- | --- |
| `01_hello.py` | 最小 agent，一次模型调用 |
| `02_tools.py` | `@tool` 函数：类型化 schema、同步/异步、错误语义 |
| `03_streaming.py` | 消费类型化事件流 |
| `04_structured_output.py` | 校验后的结构化输出、按调用覆盖 `output_type` |
| `05_sessions.py` | 用 `SQLiteSession` 持久化多轮对话 |
| `06_multimodal.py` | 通过 `ImagePart` 输入图片 |

### 多 Agent

| 文件 | 展示内容 |
| --- | --- |
| `07_routing.py` | 在应用代码里把每条消息路由给专家 Agent，共用一个 Session |
| `08_agent_as_tool.py` | 把有边界的子任务委派给子 Agent |
| `28_subagents.py` | 后台子 Agent 在父 Agent 继续工作时并行干活（`Subagents` 插件） |

### 模型与 provider

| 文件 | 展示内容 |
| --- | --- |
| `09_model_settings.py` | `ModelSettings`、`provider_options`、OpenAI 兼容端点 |
| `10_custom_provider.py` | 实现 `Provider` 协议（离线可跑） |

### 控制与生产

| 文件 | 展示内容 |
| --- | --- |
| `11_hooks.py` | 用 `AgentHooks` 观察运行中的每个事件 |
| `12_approval.py` | 人类审批，谓词决定哪些调用需要审 |
| `13_guardrails.py` | 输入/输出护栏 |
| `14_reliability.py` | 预算、provider 与工具重试、超时、取消、fallback |
| `15_resume.py` | 给运行做检查点，中途杀掉，再恢复 |
| `16_steering.py` | 向运行中的 Run 注入用户消息（`Mailbox`） |
| `17_context_compaction.py` | 让长对话在上下文窗口内存活 |
| `18_dependencies.py` | 按 Run 向指令和工具注入依赖（`RunContext`） |

### 工作区与插件

| 文件 | 展示内容 |
| --- | --- |
| `19_workspace.py` | 把工作区当作普通库使用（无 Agent） |
| `20_workspace_agent.py` | 带文件和 Shell 工具及命令策略的编码 Agent |
| `21_todos.py` | `Todo` 插件：外化计划、久未更新时提醒 |
| `22_skills.py` | 可复用的 Skill 指令包与渐进式披露 |
| `23_memory.py` | 跨 Run 的长期记忆（`Memory` 插件） |
| `24_mcp.py` | 来自 MCP server 的工具 |
| `25_custom_plugin.py` | 自己写插件（工具 + 注入器 + 清理） |

### 服务与应用

| 文件 | 展示内容 |
| --- | --- |
| `26_web_serve.py` | 内置 HTTP 聊天 UI（`pip install "lovia[web]"`） |
| `27_web_api.py` | 仅 JSON + SSE API，前端自建 |
| `29_data_analysis.py` | 基于 SQLite 的数据分析 agent + 图表报告 |
| `30_support_bot.py` | 综合练习：交互式终端客服 bot |
| `31_web_components.py` | 在聊天 UI 中把工具结果渲染成表格，并用自定义渲染器替换内置的表格渲染器（`ui_result` + `ChatUI(scripts=...)`） |
| `32_web_branding.py` | 给聊天 UI 换上自己的品牌：logo、主题变量、模板 block、隐藏区域、改写文案并新增一门语言（`ChatUI(assets=...)`；文件在 `web_branding/`） |
| `33_web_extensions.py` | 用 `window.lovia` 扩展聊天 UI 的行为：友好的工具摘要、自定义的搜索结果视图、由运行事件驱动的状态提示和 token 计数、发送或预填消息的按钮、用 Preact + htm 免构建绘制的替代聊天的页面（文件在 `web_extensions/`） |
| `34_web_run_deps.py` | 通过 `create_app(run_deps=...)` 把用户身份（`auth=`）和用户在页面上的选择（`provideContext`）交给工具（文件在 `web_run_deps/`） |
| `35_web_feedback.py` | 回答上的 👍 / 👎，由你自己的路由按每条消息稳定的 `ref` 保存，外加一个"引用"操作（`registerMessageAction`；文件在 `web_feedback/`） |

## 子目录

- [`tools/`](tools/) — 每个内置工具族一个脚本（HTTP、时间、搜索、问人）。
- [`workflows/`](workflows/) — Anthropic《Building effective agents》中的各
  模式（chaining、routing、parallelization、orchestrator、evaluator loop、
  自主 Agent）的纯 Python 实现。
- [`skills/`](skills/) — `22_skills.py` 使用的示例 Skill 目录。
