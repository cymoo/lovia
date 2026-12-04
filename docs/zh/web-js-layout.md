# Web UI 模块

内置页面的 JavaScript（`lovia/web/static/js/`）原先是一个目录里的约一百个文件。0.9.360
之后的版本按功能分进了子目录。没有模块改名，也没有模块改变行为，变的只是所在目录。这一页写给
绕过 [`window.lovia`](web-server.md#扩展脚本) 直接用到这些文件的人：按 URL 导入过某个模块、
链接到某个文件，或者在工具里写了它的路径。

## 没有变的

- **`window.lovia`**、它的事件和 `lovia.d.ts`（仍在 `lovia/web/static/lovia.d.ts`）。只用
  `window.lovia` 的扩展不需要改。
- 页面唯一的模块入口 **`js/main.js`**，以及 **`vendor/`**：
  `url_for('ui-assets', path='vendor/preact.js')` 等内置第三方文件都在原处。
- 每个模块的文件名和导出。

## 新的布局

`main.js` 仍在 `js/` 顶层。它旁边，`core/` 放整个应用依赖的部分（API 客户端、store、翻译、
`window.lovia` 接口、视图路由、对话的目录）；`ui/` 放共用的界面零件（图标、菜单和对话框、
提示、Preact 辅助）。其余按页面的部分各占一个目录：`chat/`（对话记录和输入框）、`render/`
（回复里画出来的东西：工具卡片、组件、图表、表格、图示）、`files/`（右侧面板：文件和后台）、
`settings/`、`sidebar/`（对话列表）和 `schedules/`。

## 需要改什么

按下表在模块路径里加上它的目录：

```diff
- import { api } from '/static/<token>/js/api.js';
+ import { api } from '/static/<token>/js/core/api.js';
```

指向仓库的链接（`lovia/web/static/js/chat.js` → `lovia/web/static/js/chat/chat.js`），以及从
已安装的包里读文件的工具，也照此修改。

旧路径没有重定向，也没有留副本：旧 URL 返回 404。这些模块从来不是公开 API（见
[稳定性](stability.md)），这一页只是让你不必为一次搬家去搜索。如果你依赖某个模块的功能，
请提出把它加到 `window.lovia` 上。

| 原路径 | 新路径 |
| --- | --- |
| `js/activity.js` | `js/chat/activity.js` |
| `js/agent-chip.js` | `js/chat/agent-chip.js` |
| `js/api.js` | `js/core/api.js` |
| `js/appearance.js` | `js/settings/appearance.js` |
| `js/approvals.js` | `js/chat/approvals.js` |
| `js/assistant-config.js` | `js/settings/assistant-config.js` |
| `js/attachment-note.js` | `js/chat/attachment-note.js` |
| `js/attention.js` | `js/sidebar/attention.js` |
| `js/background-items.js` | `js/files/background-items.js` |
| `js/background.js` | `js/files/background.js` |
| `js/build-check.js` | `js/core/build-check.js` |
| `js/builtin-commands.js` | `js/chat/builtin-commands.js` |
| `js/builtin-views.js` | `js/render/builtin-views.js` |
| `js/changed-files.js` | `js/files/changed-files.js` |
| `js/charts.js` | `js/render/charts.js` |
| `js/chat-approvals.js` | `js/chat/chat-approvals.js` |
| `js/chat-attachments.js` | `js/chat/chat-attachments.js` |
| `js/chat-context.js` | `js/chat/chat-context.js` |
| `js/chat-dom.js` | `js/chat/chat-dom.js` |
| `js/chat-notices.js` | `js/chat/chat-notices.js` |
| `js/chat-title.js` | `js/chat/chat-title.js` |
| `js/chat-welcome.js` | `js/chat/chat-welcome.js` |
| `js/chat.js` | `js/chat/chat.js` |
| `js/commands.js` | `js/chat/commands.js` |
| `js/components.js` | `js/render/components.js` |
| `js/composer-complete.js` | `js/chat/composer-complete.js` |
| `js/desktop.js` | `js/core/desktop.js` |
| `js/diagrams.js` | `js/render/diagrams.js` |
| `js/diff.js` | `js/render/diff.js` |
| `js/elapsed.js` | `js/core/elapsed.js` |
| `js/export.js` | `js/chat/export.js` |
| `js/extensions.js` | `js/core/extensions.js` |
| `js/figure.js` | `js/render/figure.js` |
| `js/file-menu.js` | `js/chat/file-menu.js` |
| `js/files-head-view.js` | `js/files/files-head-view.js` |
| `js/files-list-view.js` | `js/files/files-list-view.js` |
| `js/files-list.js` | `js/files/files-list.js` |
| `js/files.js` | `js/files/files.js` |
| `js/followup-cache.js` | `js/chat/followup-cache.js` |
| `js/form-view.js` | `js/ui/form-view.js` |
| `js/glyph.js` | `js/ui/glyph.js` |
| `js/html.js` | `js/render/html.js` |
| `js/i18n.js` | `js/core/i18n.js` |
| `js/icons.js` | `js/ui/icons.js` |
| `js/log-text.js` | `js/files/log-text.js` |
| `js/log-view.js` | `js/files/log-view.js` |
| `js/lovia.js` | `js/core/lovia.js` |
| `js/mcp-config.js` | `js/settings/mcp-config.js` |
| `js/mcp-options.js` | `js/settings/mcp-options.js` |
| `js/mcp-pane-view.js` | `js/settings/mcp-pane-view.js` |
| `js/mcp-pane.js` | `js/settings/mcp-pane.js` |
| `js/memory.js` | `js/settings/memory.js` |
| `js/message-actions.js` | `js/chat/message-actions.js` |
| `js/model-chip-view.js` | `js/chat/model-chip-view.js` |
| `js/model-config.js` | `js/settings/model-config.js` |
| `js/model-pick.js` | `js/chat/model-pick.js` |
| `js/models-pane-view.js` | `js/settings/models-pane-view.js` |
| `js/models-pane.js` | `js/settings/models-pane.js` |
| `js/originals.js` | `js/files/originals.js` |
| `js/page-config.js` | `js/core/page-config.js` |
| `js/plan.js` | `js/chat/plan.js` |
| `js/preact-html.js` | `js/ui/preact-html.js` |
| `js/process-notice.js` | `js/chat/process-notice.js` |
| `js/process-view.js` | `js/files/process-view.js` |
| `js/project-mcp.js` | `js/settings/project-mcp.js` |
| `js/registry.js` | `js/core/registry.js` |
| `js/run-notices.js` | `js/sidebar/run-notices.js` |
| `js/sandbox.js` | `js/render/sandbox.js` |
| `js/schedule-time.js` | `js/schedules/schedule-time.js` |
| `js/schedules.js` | `js/schedules/schedules.js` |
| `js/send-queue.js` | `js/chat/send-queue.js` |
| `js/session-list-view.js` | `js/sidebar/session-list-view.js` |
| `js/session-list.js` | `js/sidebar/session-list.js` |
| `js/sessions.js` | `js/sidebar/sessions.js` |
| `js/settings.js` | `js/settings/settings.js` |
| `js/skill-menu.js` | `js/chat/skill-menu.js` |
| `js/store.js` | `js/core/store.js` |
| `js/stream-blocks.js` | `js/chat/stream-blocks.js` |
| `js/subagent-report.js` | `js/chat/subagent-report.js` |
| `js/tables.js` | `js/render/tables.js` |
| `js/task-view.js` | `js/files/task-view.js` |
| `js/toast.js` | `js/ui/toast.js` |
| `js/tool-views.js` | `js/render/tool-views.js` |
| `js/tools.js` | `js/render/tools.js` |
| `js/ui.js` | `js/ui/ui.js`；0.9.362 起拆为 `js/ui/theme.js`、`layout.js`（侧栏与栏宽）、`dialog.js`、`menu.js` 和 `copy.js` |
| `js/util.js` | `js/core/util.js` |
| `js/viewer-chrome-view.js` | `js/files/viewer-chrome-view.js` |
| `js/viewer-chrome.js` | `js/files/viewer-chrome.js` |
| `js/views.js` | `js/core/views.js` |
| `js/voice-recorder.js` | `js/chat/voice-recorder.js` |
| `js/voice-settings.js` | `js/settings/voice-settings.js` |
| `js/voice.js` | `js/chat/voice.js` |
| `js/workspace-mode.js` | `js/chat/workspace-mode.js` |
| `js/workspaces.js` | `js/core/workspaces.js` |
