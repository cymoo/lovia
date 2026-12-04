# Web UI modules

The bundled page's JavaScript (`lovia/web/static/js/`) used to be about a
hundred files in one folder. After 0.9.360 they are grouped into feature
folders. No module was renamed and none changed what it does: only its folder
moved. This page is for whoever reached past [`window.lovia`](web-server.md#extension-scripts)
into those files — imported one by URL, linked to one, or copied its path into
a tool.

## What did not change

- **`window.lovia`**, its events and `lovia.d.ts` (still at
  `lovia/web/static/lovia.d.ts`). An extension that only uses `window.lovia`
  needs nothing.
- **`js/main.js`**, the page's one module entry, and **`vendor/`**:
  `url_for('ui-assets', path='vendor/preact.js')` and the other vendored files
  are where they were.
- Every module's file name and exports.

## The layout

`main.js` stays at the top of `js/`. Beside it, `core/` holds what the whole
app runs on (the API client, the store, translations, the `window.lovia`
surface, the views router, the chat's directories); `ui/` the shared building
blocks (icons, menus and dialogs, toasts, Preact helpers). The rest is one
folder per part of the page: `chat/` (the transcript and the composer),
`render/` (what is drawn inside a reply: tool cards, components, charts,
tables, diagrams), `files/` (the right panel: Files and Background),
`settings/`, `sidebar/` (the chat list) and `schedules/`.

## What to change

Insert the module's folder into its path, from the table below:

```diff
- import { api } from '/static/<token>/js/api.js';
+ import { api } from '/static/<token>/js/core/api.js';
```

The same goes for links into the repository
(`lovia/web/static/js/chat.js` → `lovia/web/static/js/chat/chat.js`) and for
tooling that reads a file from the installed package.

There are no redirects and no copies at the old paths: an old URL answers 404.
These modules were never public API ([Stability](stability.md)); this page
exists so that a move does not cost you a search. When a module you depend on
does something you need, ask for it on `window.lovia` instead.

| Before | After |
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
| `js/ui.js` | `js/ui/ui.js`; since 0.9.362 split into `js/ui/theme.js`, `layout.js` (the sidebar and column widths), `dialog.js`, `menu.js` and `copy.js` |
| `js/util.js` | `js/core/util.js` |
| `js/viewer-chrome-view.js` | `js/files/viewer-chrome-view.js` |
| `js/viewer-chrome.js` | `js/files/viewer-chrome.js` |
| `js/views.js` | `js/core/views.js` |
| `js/voice-recorder.js` | `js/chat/voice-recorder.js` |
| `js/voice-settings.js` | `js/settings/voice-settings.js` |
| `js/voice.js` | `js/chat/voice.js` |
| `js/workspace-mode.js` | `js/chat/workspace-mode.js` |
| `js/workspaces.js` | `js/core/workspaces.js` |
