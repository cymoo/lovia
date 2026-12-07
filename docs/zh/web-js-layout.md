# Web UI 模块

内置页面的 JavaScript（`lovia/web/static/js/`）原先是一个目录里的约一百个文件。0.9.360
之后的版本按功能分进了子目录，0.9.362 之后较大的目录又分了一层（见[第二次调整](#第二次调整)）。
没有模块改变行为，变的只是所在目录，另有五个设置模块改了名，`render/tool-views.js` 改成了 `render/tool-cards.js`。这一页写给
绕过 [`window.lovia`](web-extensions.md#扩展脚本) 直接用到这些文件的人：按 URL 导入过某个模块、
链接到某个文件，或者在工具里写了它的路径。

## 没有变的

- **`window.lovia`**、它的事件和 `lovia.d.ts`（仍在 `lovia/web/static/lovia.d.ts`）。只用
  `window.lovia` 的扩展不需要改。
- 页面唯一的模块入口 **`js/main.js`**，以及 **`vendor/`**：
  `url_for('ui-assets', path='vendor/preact.js')` 等内置第三方文件都在原处。
- 每个模块的导出；文件名也没变，[第二次调整](#第二次调整)里的五个设置模块和 `render/tool-views.js`
  除外（后者现在是 `render/tool-cards.js`，导出随之改名：`registerToolCard`、`toolCardField` 等）。

## 新的布局

`main.js` 仍在 `js/` 顶层。它旁边，`core/` 放整个应用依赖的部分（API 客户端、store、翻译（`i18n.js`，中英文案在 `i18n/`）、
`window.lovia` 接口、视图路由、对话的目录、`modes.js` 里的权限模式）；`ui/` 放共用的界面零件（图标、菜单和对话框、
提示、`tab-strip.js` 里的标签条、Preact 辅助）。其余按页面的部分各占一个目录：`chat/`（对话记录，里面有 `composer/`、
`voice/` 和 `approvals/`，见 [chat/ 的分工](#chat-的分工)）、`render/`（回复里画出来的东西：工具卡片、组件、图表、表格、图示）、
`files/`（右侧面板的文件标签页，文件查看器在 `viewer/`）、`background/`（面板的后台标签页）、
`settings/`、`sidebar/`、`schedules/` 和 `workspaces/`。`sidebar/` 里有对话列表（`sessions.js`）、
事件流和它跟踪的运行（`run-watch.js`），以及打开、切换对话（`navigate.js`）。

## chat/ 的分工

`chat/chat.js` 拆开了。留在里面的是中枢：把一次运行的事件画进对话记录（`applyEvent`），
打开和结束流（`runStream`、`runReconnect`、`showStream`、`settleStream`），还有发送队列和插话、
审批卡片的流程、历史重绘（`renderHistoryWindow`）和光标（流正在写入的那一轮和气泡）。
从它拆出去的模块都不导入 `chat.js`。它们需要 `chat.js` 提供的东西，由 `chat.js` 调用
`init…()` 或 `bind…()` 交给它们。

- `chat-view-state.js`：屏幕上是哪个对话、画出来的内容有多新。手上的历史和它的窗口、
  视图的版本、用户轮次的编号、新对话的 id。
- `chat-scroll.js`：回复变长时跟住末尾、回到底部按钮，以及加载更早的轮次时保持阅读位置。
- `history-window.js`：页面手上的历史，和屏幕上显示的那一段。不碰 DOM。
- `composer/composer.js`：输入框、它的按键、发送和停止按钮，以及排队消息条。`chat.js` 用
  `bindComposer(hub)` 把它需要的交给它；`initComposer()` 完成初始化。
  `composer/composer-drafts.js` 保存每个对话没发出去的文字，`composer/composer-attachments.js`
  管附件栏。
- `ask-links.js`：点击回复里的 `[问题](#ask)` 链接，把链接文字作为用户的下一条消息发出。
- `run-errors.js`：一次运行的错误怎么说：归到哪个错误码、显示哪句话、下面提供哪个设置页。不碰 DOM。
- `notice-rows.js`：对话记录里说明运行出了问题的那几行：错误提示、"发消息继续"、没能启动的
  MCP 服务器、被拒绝的消息、正在等待的调用、重新连接。
- `message-footer.js`：每一轮下方的页脚：复制、消息操作（`lovia.registerMessageAction`）、
  分支、编辑、重新生成，以及这次运行用了多久。
- `question-card.js`：`ask_human` 的提问卡片。

有些名字从 `chat.js` 移走了。如果你从 `chat/chat.js` 导入过它们，改从新模块导入：
`setDraft`、`insertText`、`composerChat` 和 `gateSend` 在 `chat/composer/composer.js`；
`appendDraft` 在 `chat/composer/composer-drafts.js`。`chat.js` 不再导出 `initComposer`；
`main.js` 调用 `initChat()`，由它来调用。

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
| `js/agent-chip.js` | `js/chat/composer/agent-chip.js` |
| `js/api.js` | `js/core/api.js` |
| `js/appearance.js` | `js/settings/appearance-pane-view.js` |
| `js/approvals.js` | `js/chat/approvals/approvals.js` |
| `js/assistant-config.js` | `js/settings/assistant-pane-view.js` |
| `js/attachment-note.js` | `js/chat/attachment-note.js` |
| `js/attention.js` | `js/sidebar/attention.js` |
| `js/background-items.js` | `js/background/background-items.js` |
| `js/background.js` | `js/background/background.js` |
| `js/build-check.js` | `js/core/build-check.js` |
| `js/builtin-commands.js` | `js/chat/composer/builtin-commands.js` |
| `js/builtin-views.js` | `js/render/builtin-views.js` |
| `js/changed-files.js` | `js/chat/changed-files.js` |
| `js/charts.js` | `js/render/charts.js` |
| `js/chat-approvals.js` | `js/chat/approvals/chat-approvals.js` |
| `js/chat-attachments.js` | `js/chat/composer/chat-attachments.js` |
| `js/chat-context.js` | `js/chat/composer/chat-context.js` |
| `js/chat-dom.js` | `js/chat/chat-dom.js` |
| `js/chat-notices.js` | `js/chat/chat-notices.js` |
| `js/chat-title.js` | `js/chat/chat-title.js` |
| `js/chat-welcome.js` | `js/chat/chat-welcome.js` |
| `js/chat.js` | `js/chat/chat.js` |
| `js/commands.js` | `js/chat/composer/commands.js` |
| `js/components.js` | `js/render/components.js` |
| `js/composer-complete.js` | `js/chat/composer/composer-complete.js` |
| `js/desktop.js` | `js/core/desktop.js` |
| `js/diagrams.js` | `js/render/diagrams.js` |
| `js/diff.js` | `js/render/diff.js` |
| `js/elapsed.js` | `js/core/elapsed.js` |
| `js/export.js` | `js/chat/export.js` |
| `js/extensions.js` | `js/core/extensions.js` |
| `js/figure.js` | `js/render/figure.js` |
| `js/file-menu.js` | `js/chat/composer/file-menu.js` |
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
| `js/log-text.js` | `js/background/log-text.js` |
| `js/log-view.js` | `js/background/log-view.js` |
| `js/lovia.js` | `js/core/lovia.js` |
| `js/mcp-config.js` | `js/settings/mcp-config.js` |
| `js/mcp-options.js` | `js/settings/mcp-options.js` |
| `js/mcp-pane-view.js` | `js/settings/mcp-pane-view.js` |
| `js/mcp-pane.js` | `js/settings/mcp-pane.js` |
| `js/memory.js` | `js/settings/memory.js` |
| `js/message-actions.js` | `js/chat/message-actions.js` |
| `js/model-chip-view.js` | `js/chat/composer/model-chip-view.js` |
| `js/model-config.js` | `js/settings/config.js`、`js/chat/composer/model-chip.js` |
| `js/model-pick.js` | `js/chat/composer/model-pick.js` |
| `js/models-pane-view.js` | `js/settings/models-pane-view.js` |
| `js/models-pane.js` | `js/settings/models-pane.js` |
| `js/originals.js` | `js/files/viewer/originals.js` |
| `js/page-config.js` | `js/core/page-config.js` |
| `js/plan.js` | `js/chat/plan.js` |
| `js/preact-html.js` | `js/ui/preact-html.js` |
| `js/process-notice.js` | `js/chat/process-notice.js` |
| `js/process-view.js` | `js/background/process-view.js` |
| `js/project-mcp.js` | `js/settings/project-mcp.js` |
| `js/registry.js` | `js/core/registry.js` |
| `js/run-notices.js` | `js/sidebar/run-notices.js` |
| `js/sandbox.js` | `js/render/sandbox.js` |
| `js/schedule-time.js` | `js/schedules/schedule-time.js` |
| `js/schedules.js` | `js/schedules/schedules.js` |
| `js/send-queue.js` | `js/chat/composer/send-queue.js` |
| `js/session-list-view.js` | `js/sidebar/session-list-view.js` |
| `js/session-list.js` | `js/sidebar/session-list.js` |
| `js/sessions.js` | `js/sidebar/sessions.js` |
| `js/settings.js` | `js/settings/settings.js` |
| `js/skill-menu.js` | `js/chat/composer/skill-menu.js` |
| `js/store.js` | `js/core/store.js` |
| `js/stream-blocks.js` | `js/chat/stream-blocks.js` |
| `js/subagent-report.js` | `js/chat/subagent-report.js` |
| `js/tables.js` | `js/render/tables.js` |
| `js/task-view.js` | `js/background/task-view.js` |
| `js/toast.js` | `js/ui/toast.js` |
| `js/tool-views.js` | `js/render/tool-cards.js` |
| `js/tools.js` | `js/render/tools.js` |
| `js/ui.js` | `js/ui/ui.js`；0.9.362 起拆为 `js/ui/theme.js`、`layout.js`（侧栏与栏宽）、`dialog.js`、`menu.js` 和 `copy.js` |
| `js/util.js` | `js/core/util.js` |
| `js/viewer-chrome-view.js` | `js/files/viewer/viewer-chrome-view.js` |
| `js/viewer-chrome.js` | `js/files/viewer/viewer-chrome.js` |
| `js/views.js` | `js/core/views.js` |
| `js/voice-recorder.js` | `js/chat/voice/voice-recorder.js` |
| `js/voice-settings.js` | `js/settings/voice-pane-view.js` |
| `js/voice.js` | `js/chat/voice/voice.js` |
| `js/workspace-mode.js` | `js/chat/composer/workspace-mode.js` |
| `js/workspaces.js` | `js/core/workspaces.js` |

## 第二次调整

0.9.362 之后，输入框、语音输入和审批卡片在 `chat/` 里各有自己的子目录，文件查看器在 `files/`
里有了子目录，后台标签页从 `files/` 移到了 `background/`。五个设置模块改了名，让每个设置页都是
`<name>-pane.js`（决定什么）加 `<name>-pane-view.js`（怎么画）；`render/tool-views.js` 也随
`lovia.registerToolCard` 改名为 `render/tool-cards.js`。上面第一张表给出的已经是每个模块
现在的路径；这张表供手里是 0.9.360 到 0.9.362 之间路径的人对照。

| 0.9.360 到 0.9.362 | 现在 |
| --- | --- |
| `js/chat/agent-chip.js` | `js/chat/composer/agent-chip.js` |
| `js/chat/approval-card-view.js` | `js/chat/approvals/approval-card-view.js` |
| `js/chat/approval-card.js` | `js/chat/approvals/approval-card.js` |
| `js/chat/approvals.js` | `js/chat/approvals/approvals.js` |
| `js/chat/attach-tray-view.js` | `js/chat/composer/attach-tray-view.js` |
| `js/chat/attachment-face.js` | `js/chat/composer/attachment-face.js` |
| `js/chat/builtin-commands.js` | `js/chat/composer/builtin-commands.js` |
| `js/chat/chat-approvals.js` | `js/chat/approvals/chat-approvals.js` |
| `js/chat/chat-attachments.js` | `js/chat/composer/chat-attachments.js` |
| `js/chat/chat-context.js` | `js/chat/composer/chat-context.js` |
| `js/chat/commands.js` | `js/chat/composer/commands.js` |
| `js/chat/complete-menu.js` | `js/chat/composer/complete-menu.js` |
| `js/chat/composer-chips.js` | `js/chat/composer/composer-chips.js` |
| `js/chat/composer-complete.js` | `js/chat/composer/composer-complete.js` |
| `js/chat/context-meter.js` | `js/chat/composer/context-meter.js` |
| `js/chat/context-ring-view.js` | `js/chat/composer/context-ring-view.js` |
| `js/chat/file-menu.js` | `js/chat/composer/file-menu.js` |
| `js/chat/menu-chip-view.js` | `js/chat/composer/menu-chip-view.js` |
| `js/chat/model-chip-view.js` | `js/chat/composer/model-chip-view.js` |
| `js/chat/model-pick.js` | `js/chat/composer/model-pick.js` |
| `js/chat/send-queue.js` | `js/chat/composer/send-queue.js` |
| `js/chat/skill-menu.js` | `js/chat/composer/skill-menu.js` |
| `js/chat/voice-recorder.js` | `js/chat/voice/voice-recorder.js` |
| `js/chat/voice-take.js` | `js/chat/voice/voice-take.js` |
| `js/chat/voice-view.js` | `js/chat/voice/voice-view.js` |
| `js/chat/voice.js` | `js/chat/voice/voice.js` |
| `js/chat/workspace-mode.js` | `js/chat/composer/workspace-mode.js` |
| `js/files/background-items.js` | `js/background/background-items.js` |
| `js/files/background-pages.js` | `js/background/background-pages.js` |
| `js/files/background-view.js` | `js/background/background-view.js` |
| `js/files/background.js` | `js/background/background.js` |
| `js/files/changed-files.js` | `js/chat/changed-files.js` |
| `js/files/csv.js` | `js/files/viewer/csv.js` |
| `js/files/diff-lines.js` | `js/files/viewer/diff-lines.js` |
| `js/files/log-blocks.js` | `js/background/log-blocks.js` |
| `js/files/log-text.js` | `js/background/log-text.js` |
| `js/files/log-view.js` | `js/background/log-view.js` |
| `js/files/originals.js` | `js/files/viewer/originals.js` |
| `js/files/process-view.js` | `js/background/process-view.js` |
| `js/files/task-view.js` | `js/background/task-view.js` |
| `js/files/upload-preview.js` | `js/files/viewer/upload-preview.js` |
| `js/files/viewer-body-view.js` | `js/files/viewer/viewer-body-view.js` |
| `js/files/viewer-chrome-view.js` | `js/files/viewer/viewer-chrome-view.js` |
| `js/files/viewer-chrome.js` | `js/files/viewer/viewer-chrome.js` |
| `js/files/viewer-model.js` | `js/files/viewer/viewer-model.js` |
| `js/render/tool-views.js` | `js/render/tool-cards.js` |
| `js/settings/appearance.js` | `js/settings/appearance-pane-view.js` |
| `js/settings/assistant-config.js` | `js/settings/assistant-pane-view.js` |
| `js/settings/looks.js` | `js/settings/appearance-pane.js` |
| `js/settings/shell.js` | `js/settings/settings-model.js` |
| `js/settings/voice-settings.js` | `js/settings/voice-pane-view.js` |

有一个模块被拆开了，也是唯一导出换了位置的：`js/settings/model-config.js` 现在是
`js/settings/config.js`（页面持有的服务端配置：`loadConfig`、`cfg`、`refreshAgents`）和
`js/chat/composer/model-chip.js`（对话自己的模型和输入框的模型 chip：`sendModel`、
`chatModelInfo`、`chatModelSeesImages`）。
