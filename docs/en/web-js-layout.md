# Web UI modules

The bundled page's JavaScript (`lovia/web/static/js/`) used to be about a
hundred files in one folder. After 0.9.360 they are grouped into feature
folders, and after 0.9.362 the larger folders into sub-folders
([the second move](#the-second-move)). No module changed what it does: only
its folder moved, five Settings modules were renamed, and
`render/tool-views.js` became `render/tool-cards.js`. This page is for whoever reached past [`window.lovia`](web-extensions.md#extension-scripts)
into those files — imported one by URL, linked to one, or copied its path into
a tool.

## What did not change

- **`window.lovia`**, its events and `lovia.d.ts` (still at
  `lovia/web/static/lovia.d.ts`). An extension that only uses `window.lovia`
  needs nothing.
- **`js/main.js`**, the page's one module entry, and **`vendor/`**:
  `url_for('ui-assets', path='vendor/preact.js')` and the other vendored files
  are where they were.
- Every module's exports, and its file name but for the five Settings modules
  in [the second move](#the-second-move) and `render/tool-views.js` (now
  `render/tool-cards.js`, its exports renamed to match: `registerToolCard`,
  `toolCardField`, …).

## The layout

`main.js` stays at the top of `js/`. Beside it, `core/` holds what the whole
app runs on (the API client, the store, translations — `i18n.js`, with its
English and Chinese strings in `i18n/` — the `window.lovia`
surface, the views router, the chat's directories, the permission modes in
`modes.js`); `ui/` the shared building blocks (icons, menus and dialogs,
toasts, the tab strip in `tab-strip.js`, Preact helpers). The rest is one
folder per part of the page: `chat/` (the transcript, with `composer/`,
`voice/` and `approvals/` inside it — see [Inside chat/](#inside-chat)),
`render/` (what is drawn inside a reply: tool cards, components, charts,
tables, diagrams), `files/` (the right panel's Files tab, its file viewer in
`viewer/`), `background/` (the panel's Background tab), `settings/`,
`sidebar/`, `schedules/` and `workspaces/`. `sidebar/` holds the chat list
(`sessions.js`), the event stream and the runs it tracks (`run-watch.js`),
and opening or switching chats (`navigate.js`).

## Inside chat/

`chat/chat.js` was split. What is left in it is the hub: it applies a run's
events to the transcript (`applyEvent`), opens and ends streams
(`runStream`, `runReconnect`, `showStream`, `settleStream`), and holds the
send queue and steering, the approval cards' flow, the history redraw
(`renderHistoryWindow`) and the cursor (the turn and bubble a stream writes
into). The modules split out of it import nothing from `chat.js`. What they need from
it is handed to them in an `init…()` or `bind…()` call that `chat.js`
makes.

- `chat-view-state.js`: which chat is drawn and how current that drawing
  is. The history in hand and its window, the view's version, the user-turn
  numbers, the new chat's id.
- `chat-scroll.js`: following the end while a reply grows, the
  jump-to-bottom button, and keeping the reader's place when earlier turns
  load.
- `history-window.js`: the history as the page holds it and the window of it
  on screen. No DOM.
- `composer/composer.js`: the message box, its keys, Send and Stop, and the
  strip of queued messages. `chat.js` hands it what it needs with
  `bindComposer(hub)`; `initComposer()` sets it up.
  `composer/composer-drafts.js` keeps each chat's unsent text, and
  `composer/composer-attachments.js` the attachment tray.
- `followups.js`: the follow-up chips under a finished reply: fetched,
  cached per chat, drawn and cleared.
- `run-errors.js`: what a run's error says: the code it is filed under, the
  sentence shown for it, and the settings page offered under it. No DOM.
- `notice-rows.js`: the rows the transcript shows for a run's trouble: the
  error notice, "send a message to continue", MCP servers that did not
  start, a refused message, a call that waits, Reconnect.
- `message-footer.js`: the footer under a turn: copy, message actions
  (`lovia.registerMessageAction`), branch, edit, regenerate, and how long
  the run took.
- `question-card.js`: the `ask_human` question card.

Some names moved out of `chat.js`. If you imported one from
`chat/chat.js`, import it from its new module: `setDraft`, `insertText`,
`composerChat` and `gateSend` from `chat/composer/composer.js`;
`appendDraft` from `chat/composer/composer-drafts.js`. `chat.js` no longer
exports `initComposer`; `main.js` calls `initChat()`, which calls it.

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
| `js/model-config.js` | `js/settings/config.js`, `js/chat/composer/model-chip.js` |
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
| `js/ui.js` | `js/ui/ui.js`; since 0.9.362 split into `js/ui/theme.js`, `layout.js` (the sidebar and column widths), `dialog.js`, `menu.js` and `copy.js` |
| `js/util.js` | `js/core/util.js` |
| `js/viewer-chrome-view.js` | `js/files/viewer/viewer-chrome-view.js` |
| `js/viewer-chrome.js` | `js/files/viewer/viewer-chrome.js` |
| `js/views.js` | `js/core/views.js` |
| `js/voice-recorder.js` | `js/chat/voice/voice-recorder.js` |
| `js/voice-settings.js` | `js/settings/voice-pane-view.js` |
| `js/voice.js` | `js/chat/voice/voice.js` |
| `js/workspace-mode.js` | `js/chat/composer/workspace-mode.js` |
| `js/workspaces.js` | `js/core/workspaces.js` |

## The second move

After 0.9.362 the composer, voice input and approval cards have folders of
their own inside `chat/`, the file viewer one inside `files/`, and the
Background tab moved out of `files/` into `background/`. Five Settings modules
were renamed so that every pane reads `<name>-pane.js` (what it decides) and
`<name>-pane-view.js` (how it is drawn), and `render/tool-views.js` became
`render/tool-cards.js`, after `lovia.registerToolCard`. The first table above already gives
each module's path as it is now; this one is for a path taken from 0.9.360 to
0.9.362.

| 0.9.360 to 0.9.362 | Now |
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

One module was split, the only one whose exports moved:
`js/settings/model-config.js` is now `js/settings/config.js` (the server's
config as the page holds it: `loadConfig`, `cfg`, `refreshAgents`) and
`js/chat/composer/model-chip.js` (the chat's own model and the composer's
chip: `sendModel`, `chatModelInfo`, `chatModelSeesImages`).
