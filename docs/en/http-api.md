# HTTP API

The bundled chat page and JSON + SSE API are independent. Disable the page when
you want to keep the endpoints and provide your own front end. A running server
exposes the interactive schema at `/api/docs`.

| Integration | Use it when |
| --- | --- |
| `create_app(agent, ui=False)` | You want a standalone service without the bundled page |
| `create_app(...)` | You want a complete ASGI app but will start the server yourself |
| `app.mount(prefix, create_app(...))` | An existing app should host lovia under a prefix |

## Serving the API without the UI

Turn the page off:

```python
from lovia.web import create_app

app = create_app(agent, ui=False)   # no GET / and no /static — API only
```

Run it as it is, or mount it into your own FastAPI app (below).

### Mounting a `create_app()` app

An app built by `create_app()` — with the page or with `ui=False` — can be
mounted under a prefix of yours. Starlette runs only the outer app's
lifespan — a mounted app's never starts, and nothing reports it — so enter it
from yours:

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI

lovia_app = create_app(agent, ui=False)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # your own startup
    async with lovia_app.router.lifespan_context(lovia_app):
        yield
    # your own shutdown

app = FastAPI(lifespan=lifespan)
app.mount("/lovia", lovia_app)            # API at /lovia/api/...
```

That lifespan runs the machinery behind the API: on startup it settles runs a
dead process left `running` and starts the schedule poller; on shutdown it
winds live runs down to resumable checkpoints and closes chat workspaces with
their background processes. It also enters the `lifespan=` you built the app
with, and for a `default_app()` what keeps the machine awake during a run.
Without it, schedules never fire.

If your outer app needs the store too (an admin view, a search), build it and
pass it in — `store = ChatStore.sqlite(path); create_app(agent, store=store)`
— rather than reading it back off the app.

An app built with neither `token` nor `auth` is taken for this machine's own:
to a request whose `Host` and `Origin` are local it offers the file manager
and editor actions (`/api/info`'s `desktop`), which act on the server's
desktop. When your outer app is what signs people in, pass `auth=` to the
mounted one as well — the same dependency, or one that only returns — so it
is served as a guarded app.

## Authentication

With `create_app(token=...)` or `create_app(auth=...)`, every API route
requires authentication. `serve(agent)` on a non-loopback host generates a
token when neither was supplied.

Plain requests, `POST /api/chat/stream`, and `POST /api/chat/reconnect` send
`Authorization: Bearer <token>`. `GET /api/events` uses `EventSource`, which
cannot set custom headers, so the bundled UI authenticates it with the
`lovia_token` cookie. `GET /healthz` is served by `create_app` outside the
guard, so it stays open under `token` and `auth` alike. Missing or invalid credentials
return `401` with code `server_token` — distinct from a model provider
rejecting its API key, which arrives as a run error (`provider_auth`).

An app `lovia web` or `serve()` runs on loopback with neither `token` nor
`auth` asks no credentials: a script calls it as is. It refuses, with `403`
`local_origin_required`, a request whose `Host` is not this machine's and
one a page of another site or port sends (its `Origin`); see
[Web security](web-security.md#lovia-web-on-this-machine).

`/api/docs` and `/api/openapi.json` are FastAPI's own and remain public by
default.

## Errors

Every error an API route raises has one body:

```json
{"detail": {"code": "session_not_found", "message": "session not found", "hint": "..."}}
```

Branch on `code`, never on `message` wording; `hint`, when present, is a
suggested fix. Two exceptions keep FastAPI's own shapes: request validation
(422, `detail` is a list) and a custom `auth=` dependency (whatever it
raises). `apiError(response)` in the [bundled client](#the-bundled-browser-client)
normalizes all three.

| Error code | Status | Meaning |
| --- | --- | --- |
| `invalid_request` | 400 / 422 | a malformed or empty input the route rejected |
| `server_token` | 401 | missing or invalid server token |
| `local_origin_required` | 403 | a request without auth, on a server bound to loopback, from a non-local `Host` or a page of another origin (`Origin`) |
| `path_denied` | 403 | the workspace policy refuses the path |
| `agent_not_found` | 404 | no served agent by that name |
| `session_not_found` | 404 | no such chat |
| `schedule_not_found` | 404 | no such schedule |
| `model_not_found` | 404 | no such model profile |
| `mcp_server_not_found` | 404 | no MCP server by that name in Settings |
| `extension_not_found` | 404 | no installed extension by that id |
| `file_not_found` | 404 | no such workspace file or directory |
| `version_not_found` | 404 | no such version of a file, or one that holds no content (`hint` says why) |
| `turn_not_found` | 404 | rewind or fork named a user turn the chat doesn't have |
| `image_not_found` | 404 | no servable image at that tool-result index |
| `ui_data_not_found` | 404 | no component data under that ref in this chat |
| `approval_not_found` | 404 | no pending approval matches |
| `question_not_found` | 404 | no pending `ask_human` question matches |
| `elicitation_not_found` | 404 | no request of an MCP server waits under that id in this chat (answered already, timed out, or its run stopped) |
| `process_not_found` | 404 | no such background process |
| `run_not_found` | 404 | no live or resumable run to cancel or reconnect to |
| `feature_unavailable` | 404 / 501 | the server or agent lacks it (no workspace, memory, checkpointer, question channel, or `rewind`) |
| `run_active` | 409 | a run owns this chat |
| `run_stopping` | 409 | a stopped run is still winding down; retry shortly |
| `run_waiting` | 409 | the chat's run is suspended on an approval: answer its card to resume it, or stop it |
| `run_interrupted` | 409 | the chat's run stopped at a limit or on a failure: a message to the chat continues it (refused by reconnect, and for a stream sent with `busy="reject"`) |
| `run_unfinished` | 409 | the chat's last run was interrupted and can still resume; a whole-chat fork waits for it |
| `task_chat_read_only` | 409 | the chat is a subagent's task chat, which takes no message, steer, attachment or rewind from a person, and no schedule may continue it: send instructions from the chat that spawned it. Its approvals, questions, stop and reconnect work as in any chat |
| `nothing_to_fork` | 409 | the fork would be empty: no finished history before that point |
| `run_cancelled` | 409 | a blocking turn's run was stopped (cancel, chat deletion, or shutdown) |
| `agent_unregistered` | 409 | the interrupted run's agent is no longer served |
| `schedule_not_fired` | 409 | the schedule couldn't fire right now |
| `model_exists` | 409 | a model profile with that id exists |
| `mcp_server_exists` | 409 | an MCP server with that name exists |
| `model_in_use` | 409 | the default chat model can't be deleted |
| `config_read_only` | 409 | `config.json` is not writable (e.g. a read-only mount) |
| `workspace_locked` | 403 | the workspace settings are fixed by how `lovia web` was started, or `--readonly` / `--no-workspace` refuse a new command (a stdio MCP server, an extension) |
| `workspace_not_allowed` | 409 | this server doesn't let a chat work in that directory (`hint` names the constraint); a chat is refused, never moved |
| `workspace_missing` | 409 | the chat's directory no longer exists |
| `workspace_unassociated` | 409 | a chat from before chats had a directory: bind it to one first (`POST /api/sessions/associate`) |
| `workspace_fixed` | 409 | the chat already works in a directory, which never changes |
| `workspace_not_found` | 404 | no such entry in the workspace list (the fixed ones can't be removed) |
| `workspace_unreachable` | 502 | a remote location's host could not be reached — to look the directory up, or to read or write its files (`hint` carries what it said) |
| `workspace_io_error` | 500 | the workspace's system could not do a read or write — a full disk, say; the message is what it said. A missing OS permission is 403 `path_denied` |
| `version_damaged` | 409 | a file version's stored copy no longer matches its record: it was changed on disk |
| `file_moved` | 409 | the path a file version belongs to now leads to another file (a link changed) |
| `file_changing` | 409 | a restore found the file saved again three times while it worked |
| `extension_busy` | 409 | an extension is being installed or updated: wait for it, or cancel it |
| `extensions_from_source` | 403 | the server runs an extension from its source (`--dev-extension`): it manages none |
| `attachment_io_error` | 500 | an upload could not be saved in the chat's attachment folder — a full disk, say; the message is what the system said |
| `launch_failed` | 502 | the system's file manager or editor launcher refused (`open`, `xdg-open`); the message is what it said |
| `file_too_large` | 413 | over the workspace read or upload limit |
| `unsupported_file_type` | 415 | not previewable inline, or an extension uploads don't allow |
| `too_many_runs` | 429 | at the concurrent-run cap |
| `shutting_down` | 503 | the server is stopping: it starts and resumes no run |
| `run_failed` | 500 | a blocking turn's run failed; `message` is its error |
| `transcription_failed` | 502 | the speech-to-text service refused a take, timed out or could not be reached; `message` says which, with its status and words. Never the service's own status: its 401 is about its key, not the caller's |

## Endpoints

| Method & path | Purpose |
| --- | --- |
| `GET /healthz` | liveness, open under `token` and `auth` |
| `GET /api/info` | title, agents, default agent, version, [`features`](#feature-flags), `workspace_modes: {modes, default}` when chats can pick a permission mode (`create_app(workspaces=)`; else `null`), and `desktop: {reveal, edit}` when the server can show files on its own desktop (`reveal`: `finder`, `explorer` or `folder`; else `null`). `take_seconds` is the longest voice-input take the transcription service accepts, where the server knows it (else `null`). `update: {latest, command}` names a newer lovia and the command that upgrades it, on a server the `lovia web` CLI runs (else `null`, as when it is up to date or hasn't heard yet) |
| `GET /api/agents` · `GET /api/agents/{name}` | agent introspection (instructions, tools, capabilities — `workspace`, `vision`: whether its model sees images) |
| `POST /api/chat` | one **blocking** turn → `{output, direct, session_id, usage}`: a supervised Run, waited for ([details](#blocking-turns)); `direct` as on the stream's `run_completed` |
| `POST /api/chat/stream` | **SSE**: start a run, or attach to the session's live run (injecting the new message). A chat whose last run was interrupted (a limit, a failure, a shutdown) continues that run instead, the message read at its next turn and its limits counted afresh; `POST /api/chat` does the same |
| `POST /api/chat/reconnect?session_id=` | **SSE**: re-attach after refresh, or resume an interrupted checkpoint |
| `POST /api/chat/approve` | resolve a pending approval: `{session_id, call_id, decision, remember?, scopes?, reason?}` → `{ok, remembered, resumed}`. Answering a run suspended on that request (`suspended`) resumes it with the answer, with no client attached (`resumed: true`): attach with `POST /api/chat/reconnect`. `POST /api/chat/answer` does the same for a suspended `ask_human` question (`{ok, resumed}`). `remember` (approve only) also saves an "always allow" grant for each of the request's own `scopes` in this chat — or only for the ones listed in `scopes`, which may narrow but never widen them (one the request does not offer → `400 invalid_request`, and nothing is decided); `reason` (deny only) reaches the model. The grants are written before the run wakes, so a repeat call in those scopes never asks meanwhile; `remembered` is false when nothing was picked, the request had no scopes, or saving failed (the approval still stands) |
| `POST /api/chat/elicit` | answer what an MCP server asked the chat's user in the middle of a tool call (the `elicitation` frame): `{session_id, id, action, content?}` → `{ok}`. `action` is `accept` or `decline`; `content` is an accepted form's values by property name (strings, numbers, booleans, lists of strings), left out for a link. The server validates nothing against the form's schema: the MCP server does. `404 elicitation_not_found` when it no longer waits; `404 feature_unavailable` on an app built without `elicitations=` |
| `POST /api/chat/cancel?session_id=` | stop the live run (completed turns are kept) |
| `POST /api/chat/inject` / `uninject` | queue / withdraw a [steering message](cancellation.md#steering-a-live-run) for the live run. `inject` answers `{accepted, id}`; `accepted` means queued, and the run's `input_injected` or `input_rejected` frame, naming that `id`, says what became of it. Send an `id` of your own (a unique string) to know it before the answer. `uninject` takes `{session_id, id}` and is **UI-internal** (not part of the [stable API](stability.md)) |
| `POST /api/chat/send_now` | **UI-internal** (not part of the [stable API](stability.md)): have the live run read its waiting steers now rather than after the tool calls under way: `{session_id, run_id, id}` (`id`: a waiting steer's) → `{accepted}`. Those calls are cut, each ending in an error `tool_call_completed` that says a new message arrived; one waiting on an approval card, or on the Agent's `approval_handler` [reviewing it](web-ui.md#approvals) before the card, is denied. `accepted: false` when `run_id` is not the chat's live run (or it is a task's) or the steer was already read or withdrawn |
| `GET /api/sessions?q=&limit=&offset=&per_workspace=&archived=` | list / search chats (pinned first, paged). `per_workspace=N` (**UI-internal**, not part of the [stable API](stability.md)) pages by directory instead: every pinned chat, plus the `N` most recent of each directory, so a busy one can't crowd the others out (chats with no directory all come). Archived chats are left out; `archived=true` lists those instead, and a search (`q`) covers both — each row says which with `archived`. A search lists the chats whose title has `q` first, then those where the user or the assistant said it, each with a `snippet` of what was said and the `entry` it was said in — `{run, index}`, its run's id and its place in that run's entries, what [`openChat(id, { entry })`](web-extensions.md#opening-a-chat-at-a-message) takes (both `null` on a title match); `limit` and `offset` page through the two as one list. `DELETE` clears all |
| `GET /api/runs` | live supervised runs, then those suspended on an approval (`status: "waiting"`, holding no slot). A run's `run_id` is the one its lifecycle events and history record carry, kept across auto-chained legs and a resume. `pending_approval` is the request a `blocked_on_approval` or `waiting` run waits on, shaped like its `approval_required` frame (`null` otherwise) — so a page can offer it outside that run's chat, as the web UI does for a chat's subagent tasks; answer it with `POST /api/chat/approve` and the run's `session_id`. `waits_on` (`{kind, id, name, arguments}`, `null` otherwise) names what the run waits on a person for — an `approval` card, an ask_human `question`, or another tool's wait (`call`) — and the call: its id, its tool, and its arguments as JSON text (`null` past 4 KB, as in a chat's `approvals`): what a page tells the user about, once per call, without reading the chat. An `elicitation` is an MCP server's own question, asked in the middle of a call it does not name: `id` is the `elicitation` frame's, `name` the server's, `arguments` `null`. `step` (`{name, args}`, `null` between calls) is the tool call under way, with only its short plain arguments: enough for one line |
| `GET /api/sessions?parent={id}` | the chat's subagent tasks. Each row also has `spawn_id` (the `task` of its `spawn_subagent` call's `tool_call_completed`), `last_run_status`, `last_run_seconds` and `last_run_ended_at` (how long the latest run took and when it ended, once over) |
| `GET /api/sessions?ids={id},{id},…` | the rows of those chats, in the order asked, shaped as in the list: task chats (with `parent_id` and their `last_run_*`) and archived chats too. An id with no chat is left out — that chat was deleted. At most 100 ids; with `q` or `parent` it is a 400, and the paging and `archived` parameters are ignored |
| `GET /api/sessions/{id}/summary` | **UI-internal** (not part of the [stable API](stability.md)): the chat in short — a task's detail without its transcript → `{prompt, step, report, error}`: what it was first asked, the tool call under way, the last answer once no run is live, and why the latest run failed (a [run error](#run-errors), `null` otherwise). 404 `session_not_found` |
| `GET /api/runs/history?session_id=&source=&since=&run_id=&limit=&offset=` | persisted [run records](#run-records), newest started first; `since` filters to runs finished after that timestamp, `run_id` picks one run, `limit` is at most 500 |
| `GET /api/events` | **SSE**: subscribe to process-wide lifecycle events (no history replay) |
| `GET` / `PATCH` / `DELETE /api/sessions/{id}` | transcript · rename/pin/archive/switch `workspace_mode` · delete (with its subagent tasks and the schedules bound to it; [what was spent stays](#run-records)). `{"title": ""}` clears the title for good (no generated one replaces it). `{"archived": true}` puts a chat away without deleting anything (and unpins it); pinning it, or a message from the user, brings it back. `{"background_cleared": [<mark>, …]}` is the web UI's *Clear finished* (**UI-internal**, not part of the [stable API](stability.md)): the whole list of the chat's ended tasks and commands its Background tab hides (`cmd:<process id>`, or `task:<id>@<end>` so a task's next end shows), at most 1000, repeats dropped; nothing is deleted, `[]` shows them all again, and the detail reports it. Each user message carries a `ref` — `"<run_id>:<n>"`, where `run_id` is its run's [leg](#run-records), stable across reloads and rewinds; `null` until its run has finished — and a message-level `origin`, [who produced it](cancellation.md#who-produced-an-input) (`"subagent"` for a task's report; `null` in a record from before origins). Every message of a finished run carries `at` — `{run, first, last}`, the entries of its run it is made of (an answer holds its reasoning, text and calls) — so an `entry` `{run, index}` finds its message: the one with that `run` and `first ≤ index ≤ last`; none means the entry is gone (a rewind cut it). `at` is `null` until the run has finished, and on a compaction card. The answer that ends a run carries its `duration` in seconds, and timestamps are real where the run recorded its timing. A `tool` message with `direct: true` is its run's answer: a [`return_direct`](tools.md#the-result-as-the-answer-return_direct) tool's result (the `duration` is then on the assistant message that made the call). `cut: true` (from 1.5.2) says a run's answer was cut at the output token limit: it is on the run's last message that is not a tool result — the partial or empty answer, or what came before it when nothing of it was kept. A chat that came from another carries `origin` — `kind` is `"fork"` (a branch) or `"spawn"` (started by that chat's agent with `start_session`), or `"schedule"` for a chat a schedule's fire created (`schedule_id` instead of `session_id`; `title` is the schedule's name) — and the list's `origin_kind` says the same. An id the store doesn't have (from another database, or deleted) still answers, with an empty placeholder and `exists: false`; a first message with it starts a new chat. `last_error` (a [run error](#run-errors), `null` otherwise) is the error of the chat's last run when it failed for good and nothing ran since — what its `run_failed` event said, for a page opened afterwards. `approvals` says, by call id, how each call that asked for approval was settled: `{name, arguments, outcome, cause, reason, scopes, decided_at}` — `arguments` is the call's JSON text (`null` past 4 KB), which tells apart calls under a reused id; `outcome` is `"approve"`, `"deny"`, `"cancel"` (a stop), `"superseded"` (Send now: a new message came first; `cause` is `"cancel"`) or `"auto"` (remembered approvals answered it; `cause` is then `null`), `cause` is `approval_resolved`'s (`"reviewer"` with `"approve"`: the Agent's reviewer approved it, no card shown), and `reason` a person's reason for a denial. The last settlement under an id is kept; the model never sees these |
| `GET /api/sessions/{id}/todos` | current [Todo list](todo.md), rebuilt from the Transcript |
| `POST /api/transcribe` | an audio file as the raw body → `{text}`: one recorded take as text, for voice input (experimental, see [Stability](stability.md#not-covered)). The page sends `Content-Type: audio/wav`; `audio/ogg`, `audio/mpeg`, `audio/mp4`, `audio/webm` and `audio/flac` (and `audio/x-wav`, `audio/x-m4a`, `audio/opus` and other common aliases) are passed to the service as they are. Up to 10 MiB, checked as it arrives; nothing is kept. 404 `feature_unavailable` when the server has no transcriber (`/api/info`'s `features.transcription`), 415 for another media type, 413 past the limit, 422 for an empty body, 502 `transcription_failed` when the service fails |
| `POST /api/sessions/{id}/rewind` | drop everything from a user message onward, named by its `ref` or by `user_turn`, its zero-based index among the user messages; the subagent tasks and background processes the dropped tool calls started are stopped (a task sends no report, its chat stays); 404 for a `ref` no longer in the chat, 409 while a run is live, 501 if the store lacks `rewind`. A rewind that went through sends `session_rewound` |
| `POST /api/sessions/{id}/fork` | `{ref?}` → `{session_id}`: copy the chat's finished history into a new, independent chat — up to just before the user message `ref` names, or whole. The new chat's detail carries `origin: {kind: "fork", session_id, ref, title, exists}`; deleting either chat leaves the other. A fork copies the conversation, not the workspace: files stay as they are now. A whole copy is refused (409) while a run is live, stopping, or resumable |
| `GET /api/sessions/{id}/export?format=md\|json\|txt` | export a chat. In JSON a `tool` message carries `direct` as the chat's detail does; Markdown and text show such a result as the assistant's answer |
| `GET /api/sessions/{id}/grants` | **UI-internal** (not part of the [stable API](stability.md)): the chat's remembered approvals: `[{scope, context, created_at, active}]` — `active` is false for a grant given under another agent or workspace root (listed, inert). A subagent task shares the grants of the chat at the top of its task tree: an "always allow" given in either is saved there, and a task lists (and revokes) that chat's |
| `DELETE /api/sessions/{id}/grants?scope=&context=` | **UI-internal**: revoke one grant → `{removed}`; later calls in that scope ask again, a call it already approved is unaffected |
| `GET /api/sessions/{id}/ui-data/{ref}` | a UI component's full props, stored by `put_ui_data` during a run of this chat ([details](web-extensions.md#bulk-data)) |
| `GET` / `POST /api/schedules`, `GET` / `PATCH` / `DELETE /api/schedules/{id}`, `POST .../run` | [scheduled runs](web-server.md#scheduling): list, create, retime/pause, delete, fire now. A schedule reports its latest fire as `last_status` (`"ok"`, `"error"`, or `null` before one has ended) and `last_error` (a [run error](#run-errors), `null` when there was none) |
| `GET /api/schedules/{id}/runs` | a schedule's fire history (its [run records](#run-records), newest first); a fire skipped because the previous one was still going reads `status: "skipped"`. Deleting a schedule deletes the records of its fires that started no run; the runs it started stay in their chats' history |
| `POST /api/schedules/preview` | **UI-internal** (not part of the [stable API](stability.md)): `{trigger_kind, trigger_expr}` → `{next_fires, utc_offset}`: the next three fire times were it saved now, and the server's UTC offset in seconds; 422 for an invalid trigger |
| `GET /api/workspace` · `/files` · `/file` · `/raw` | **UI-internal** (not part of the [stable API](stability.md)), as is every `/api/workspace/*` route below: the read-only file panel over the agent's [workspace](workspace.md) — the chat's directory with `?session_id=`, a not-yet-sent draft's with `?root=` (checked like a new chat's) |
| `GET /api/workspace/paths` | **UI-internal**: every file under the folder → `{paths, truncated}`: root-relative and sorted, the composer's `@` menu's list. The Agent's own `list_files('.', pattern='**/*')` through the panel's read-only view — git's ignore rules in a work tree, no dotfiles, nothing `denied_paths` hide, no directories — run on the host for a remote chat. `truncated` when the 20,000-entry cap (directories count toward it) left files out. `?hidden=1` adds the dotfiles the panel's tree shows (never `.git`; ignored and denied files stay out): the Files tab's Go to file. `?session_id=` / `?root=` as for the panel |
| `POST /api/workspace/changes` | **UI-internal**: `{paths}` (up to 500, as the chat's tool calls spelled them) → `{git, head, truncated, uncounted, files: [{path, is_dir, touched, status, old_path, added, removed, size, mtime, base}]}`: the paths that still exist, newest first (`touched: true`), then — when the folder is in a git work tree — the other uncommitted changes `git status` sees under it, up to 200 (`truncated` says more exist). `status` is `modified`, `added`, `untracked`, `deleted`, `renamed` or `null`; `added` / `removed` are line counts against what `base` says: `version` — with `?session_id=`, on a server that keeps earlier versions, a chat's file against the one kept before the chat first changed it (a file it deleted listed too) — or `head`, `HEAD` (`head: true`: the work tree has a commit). A list reads a few MB at most to count from versions; `uncounted` says some rows went without. `?session_id=` / `?root=` as for the panel |
| `POST /api/workspace/reveal` · `/edit` | **UI-internal**: `{path}` (`.` is the root) → 204: select the entry in this machine's file manager (Finder, Explorer; on Linux, open its folder), or open a file in an editor — the app its type opens with when that is a known editor, else the plain-text editor, so the file is never run (macOS and Windows only). Only on a server with no auth guard (`/api/info`'s `desktop`, else `null` and no routes), for a request whose `Host` and `Origin` are local; the panel's read rule applies, and a remote workspace is 404 `feature_unavailable`. `?session_id=` / `?root=` as for the panel |
| `GET /api/workspace/diff?path=&old=` | **UI-internal**: `{path, diff, binary, truncated}`: the file against `HEAD`, unified (`old`: a rename's former path, so the move diffs as one), cut to the workspace's shell output limit. 404 `feature_unavailable` outside a git work tree or before its first commit |
| `GET /api/originals?session_id=` · `GET /api/originals/content?session_id=&key=&version=&download=` · `GET /api/originals/diff?session_id=&key=&version=&end=` · `POST /api/originals/counts` · `POST /api/originals/restore` | **UI-internal** (not part of the [stable API](stability.md)): the earlier versions of the files a chat's `write_file` / `edit_file` changed, kept by the CLI's server (`default_app`, `/api/info`'s `features.originals`; else no routes). The list → `{entries: [{key, workspace, path, versions: [{id, turn, at, label, task, source, kind, existed, kept, reason, sha, size}]}]}`, the chat's and its tasks' (a task's id lists its top chat's). `content` is one version's bytes, answered as `/raw` answers. `diff` → `{path, diff, binary, truncated}`: the version against the file now, or with `end` against version `end` (one message's own change); `binary` when either side is not UTF-8, `truncated` with no diff when either is over 1 MB or 20,000 lines; an identical copy is an empty diff with neither flag. `counts` takes `{session_id, spans: [{key, start, end}]}` (up to 500) → `{counts: [{added, removed} | null], uncounted}`: the lines each span changed, from version `start` to version `end` (`null`: to the file now) — what an edited-files card shows; `null` where a side holds no text to count (not kept, binary, too large, or an unknown id), `uncounted` when the request's read budget ran out. `restore` takes `{session_id, key, version, spare?}` → `{path, undo}`: writes the version back, having first kept what the file held as a version whose id is `undo` (restore it to undo; `null` when the file was not there and was made again). `spare` lists version ids (a batch's earlier `undo`s) whose content keeping this one must not evict, even past the storage quota. Refused while a run in the chat or its tasks is live or stopping, where the deployment denies the write (`--readonly`), and when the path now leads elsewhere; the version's download still works |
| `POST /api/sessions/{id}/attachments` | multipart `file` → `{name, mime, kind, size}`: save one composer attachment in the chat's attachment folder (beside the chat history, never in the workspace), within the extension allowlist and size limit, at a collision-free `name` the message then sends back as `attachments: [{name, mime, kind}]`. `{id}` may name a chat that doesn't exist yet — a draft's, which its first send then creates the chat with — and must be 32 lowercase hex characters (422 otherwise). When the chat's agent (`?agent=` for a draft) has no workspace it takes images only (PNG, JPEG, GIF, WebP; 415 `unsupported_file_type` otherwise) — sent inline, there being no file tools; 404 `feature_unavailable` when its workspace is bound to a session the caller opened itself — shared by every chat, it can't keep one chat's attachments read-only |
| `GET /api/sessions/{id}/attachments/{name}?download=` | one attachment's bytes, by that `name`: inline for images and PDFs, a download for any file with `download=1` (as `/api/workspace/raw`). A fork or a task reads its source's — they share the folder; a deleted chat's are gone (404) |
| `GET /api/sessions/{id}/processes` | **UI-internal** (not part of the [stable API](stability.md)), as are the three process routes below: the chat's [background processes](workspace.md#background-processes), oldest first → `[{process_id, command, title, status, exit_code, cwd, started_at, ended_at, ended_by, output_chars, last_line}]`, `title` is the `description` the model gave the shell call (`""` when none), `status` one of `running` / `exited` / `killed`; `ended_by` is `exit`, `user` (the kill route below), `model`, `task_end` (the subagent task that started it finished), `rewind` (a rewind dropped the tool call that started it), `shutdown` (the server went down), `closed` (its workspace session did: the chat moved to another directory) or `lost` (the connection to its host dropped). A finished process leaves a record, listed across restarts (the newest 30 per chat; none for a chat whose id the client chose in another form than 32 hex digits). Listing reads no output, so the model's own reads are unaffected |
| `GET /api/sessions/{id}/processes/{process_id}/output?after=&limit=` | **UI-internal**: one page of a process's output → `{text, base, next, eof}`. Offsets count characters from the start of the process; `base` is the oldest still kept, and `text` starts there when it is past `after`. Follow a running process by asking again from `next` until `eof`. `limit` is at most 262144, the default. 404 `process_not_found` |
| `GET /api/sessions/{id}/processes/{process_id}/log` | **UI-internal**: everything kept of its output, as a text file. 404 `process_not_found` |
| `POST /api/sessions/{id}/processes/{process_id}/kill` | **UI-internal**: stop one background process → the refreshed list. Its unread output and its exit stay for the model: the next status reminder announces it killed. 404 `process_not_found` for an unknown process or no live session |
| `GET /api/workspaces` | **UI-internal** (not part of the [stable API](stability.md)), as is every `/api/workspaces` route below. With `create_app(workspaces=)`: the directories a new chat may pick — `{workspaces: [{id, root, name, kind, last_used_at}], default, can_add, roots}`. `kind` is `"default"` (the agent's own directory, where a new tab starts), `"general"` (the switch's catch-all) or `"added"`; the first two have no `id` and stay listed. `can_add` says whether others may be added; `roots` lists the allowed trees when only some are |
| `POST /api/workspaces` · `DELETE /api/workspaces/{id}` | **UI-internal**: `{path}` → the entry: add an existing, allowed directory (symlinks resolved) · drop one from the list (its files and chats stay; a new chat there lists it again) |
| `PATCH /api/workspaces` | **UI-internal**: `{root, name}` → the entry: a listed directory's display name (the folder is not touched; `""` restores its own name). The general directory keeps the page's name for it |
| `GET /api/workspaces/dirs?path=` | **UI-internal**: completions for a directory being typed: subdirectory paths as typed (`~` kept), within what may be added. With `&host=` — the front of a remote location's key, `ssh://box` — the folders are that host's; a host that isn't offered or can't be reached suggests nothing |
| `POST /api/sessions/associate` | **UI-internal** (not part of the [stable API](stability.md)): `{session_ids, root}` → `{associated, root}`: bind chats from before chats had a directory (`workspace_root: null`) to one, for good — one at a time is `PATCH /api/sessions/{id}` with `workspace_root`. A chat whose run is live in another directory (a schedule fire in the agent's own) is refused with `run_active` until it ends |
| `GET /api/skills?agent=` | **UI-internal** (not part of the [stable API](stability.md)): the skills a run sees → `[{name, description}]`, in the prompt index's order: the agent built as the run builds it (a [workspace switch](web-ui.md#workspaces)'s project hooks included), then each `Skills` plugin's catalog with its filter and precedence. `?session_id=` for an existing chat, `?root=` for a draft about to open there |
| `GET` / `PUT` / `DELETE /api/memory?agent=&layer=&session_id=&root=` | **UI-internal** (not part of the [stable API](stability.md)): read / replace / clear the [Memory notes](memory.md#how-memories-get-written) → `{content, used, budget, layer, scope_key}`. `layer` is `user` (the default: what the agent remembers about the user) or `project` — the project of the chat `session_id` names (its agent's memory, whatever `agent` says), of a draft about to open in `root` (checked like a new chat's), else of the agent's own directory; `scope_key` names that project (`null` for `user`). `PUT` takes `{content}` and answers with the notes as stored. `DELETE` forgets a project for good — its notes and its conversation archive — and answers with the now-empty notes; only with `layer=project` (400 `invalid_request` otherwise). 404 `feature_unavailable` when the agent has no memory, or for `layer=project` when its memory is not kept per project; 400 `invalid_request` when the chat belongs to no project; 404 `session_not_found` |
| `GET /api/config` · `POST /api/config/models` · `PUT`/`DELETE /api/config/models/{id}` · `PUT /api/config/roles` · `PUT /api/config/search` · `PUT`/`GET /api/config/skills` · `PUT /api/config/assistant` · `PUT /api/config/voice` · `POST /api/config/test` · `POST /api/config/mcp` · `PUT`/`DELETE /api/config/mcp/{name}` · `PUT /api/config/mcp/{name}/enabled` · `GET /api/config/mcp/{name}/secrets` · `GET`/`PUT /api/config/project/mcp` · `POST /api/config/mcp/test` | **UI-internal**, serving the CLI's built-in settings UI and not part of the [stable API](stability.md): the CLI's [model configuration](web-settings.md#models-and-switching), [skill directories](web-settings.md#skills), [MCP servers](web-settings.md#mcp-servers) and [assistant settings](web-settings.md#the-assistant). `GET /api/config` and the `models`, `roles` and `test` routes are present when `/api/info` reports `features.chat_model`, the others only when it reports `features.settings`. Keys are write-only (`null` keeps, `""` clears; reads carry `{set, hint}`); MCP `env` and `headers` values read back masked, and a mask sent back unchanged keeps the stored value; `…/secrets` returns one server's values unmasked (Settings' Show secrets), to a local origin or with the token. Writes validate the whole document, persist it, and hot-swap the served agents. `GET /api/config/skills` reports per-directory discovery |
| `GET`/`POST /api/extensions` · `POST /api/extensions/resolve` · `POST /api/extensions/{id}/update` · `POST /api/extensions/cancel?job=` · `POST /api/extensions/{id}/enable`, `/disable`, `/restore` · `DELETE /api/extensions/{id}` · `POST /api/extensions/restart` | **UI-internal** (not part of the [stable API](stability.md)): Settings → [Extensions](web-settings.md#extensions) — list (`{boot, job, extensions}`: the server process's own id; the install or update under way or last ended, `{id, action, target, state, code, message}` or `null`; and `[{id, version, source, status, enabled, restart, error, from_source}]`, `status` one of `running` / `error` / `pending` / `disabled` / `removed`), the source as the installer receives it, install and update (both answer `202` with the job, which goes on in the background), cancel it, turn one on or off, remove it or put it back, restart. Present (`features.extensions`) on a `lovia web` server started without `--no-extensions`, or on [an app of your own](web-writing-extensions.md#in-an-app-of-your-own) that mounts them (with no `restart` there: `features.restart`); one install or update at a time (`409 extension_busy`); every change takes effect at the next start. Under [`--dev-extension`](web-writing-extensions.md#run-from-source) the list is that one project's row (`from_source: true`, `source` its directory), and every change answers `403 extensions_from_source`. `restart` answers `202`, then the server shuts down as on Ctrl+C and starts again from its own command line (`409 extension_busy` while an install runs) |

`POST /api/chat` and `/api/chat/stream` take
`{message, session_id?, agent?, attachments?, context?}`, and `POST /api/schedules`
takes a `context` too. `context` is a JSON object of at most 64 KB — the client
context `create_app(run_deps=...)` receives as `trigger.client_context` (see
[Run deps](web-server.md#run-deps)). A message that joins a live run
doesn't change that run's context.

On a server with `create_app(workspaces=)` (`features.workspace_switch`), a
new chat's request may carry `workspace_root` — its directory, an absolute path
(`~` expands), checked against the server's `roots` (else the agent's own) —
and `workspace_mode` (`"readonly"`, `"coding"` or `"trusted"`, one of
`/api/info`'s `workspace_modes.modes`). The directory is fixed for the chat's
life and checked again on every run: one this server no longer allows is
refused (409 `workspace_not_allowed`), never swapped. An existing chat keeps
its mode too, which `PATCH /api/sessions/{id}` changes at once — for a run in
flight and for the chat's subagent tasks as well.
Sessions report `workspace_root` (`null`: from before chats had one). Sessions report
`workspace_mode` as stored, with `workspace_mode_rev`, which each switch
bumps: of two reports of a chat's mode (a list, a detail, a `PATCH` answer,
an event), the higher revision is the newer, in whatever order they arrive.
A mode the server no longer offers runs as the widest offered one below it.

On a server whose models are configured in Settings (`features.chat_model`), a chat's request may carry
`model` — the `id` of a configured model profile, or `null` for the
default — and its run is on that model. A new chat keeps it as its own; for
an existing chat it applies to that message's run only (left out, the chat's
own applies). `PATCH /api/sessions/{id}` changes the chat's own from its next
run (`null`: follow the default again). An unknown id is refused (400
`invalid_request`). Sessions
report `model`, `null` while the chat follows the default; a stored id whose
profile was deleted runs on the default.

`/api/chat/stream` also takes `busy`: what a message for a chat with a live
run does. `"inject"` (the default) steers it into that run; `"reject"` answers
409 `run_active` instead and never injects — for a message that must start a
run of its own, such as a follow-up queued until the current run ends. A chat
already busy on arrival is refused before anything runs or is written; a run
that starts meanwhile is still refused, with no injection and no new run.

### Feature flags

`/api/info`'s `features` says what this server can do. Every key is a boolean
and always present:

| Key | True when |
| --- | --- |
| `checkpointing` | the store has a checkpointer: an interrupted run keeps a checkpoint and can be resumed. Without one, a run that Stop cuts short (in a model reply or a tool) leaves nothing in the chat |
| `titles` | new chats get a generated title |
| `transcription` | `POST /api/transcribe` has a transcriber; on the CLI's server Settings can turn it on and off while the server runs |
| `workspace` | at least one agent has a workspace: the `/api/workspace/*` routes have files to serve |
| `memory` | at least one agent has the Memory plugin: `/api/memory` has notes to serve |
| `rewind` | the session store can drop a chat's tail: `POST /api/sessions/{id}/rewind` works (else 501) |
| `settings` | the lovia assistant's settings are configured from the page: its `/api/config/*` routes exist (`default_app()` and `lovia web` only) |
| `chat_model` | models are configured in Settings and a chat may pick one: the models' `/api/config` routes, and `model` on a chat request and on `PATCH /api/sessions/{id}` (`default_app()`, and `create_app(settings_dir=)`) |
| `workspace_switch` | chats pick a directory and a permission mode (`create_app(workspaces=)`): `/api/workspaces`, and `workspace_root` / `workspace_mode` on a chat request |
| `originals` | the `/api/originals` routes exist: the earlier versions of the files a chat changed |
| `extensions` | extensions are managed from the page: the `/api/extensions` routes exist |
| `restart` | the server can start itself again: `POST /api/extensions/restart` exists (`lovia web` only) |

Schedules (`/api/schedules`) and lifecycle events (`/api/events`) are part of
every server and have no flag.

### Lifecycle events

`GET /api/events` uses GET + `EventSource` to publish:

| Lifecycle event | Payload |
| --- | --- |
| `run_started` | `{session_id, run_id, agent, source}` |
| `run_finished` | `{session_id, run_id, status, error, source}` — `error` is a [run error](#run-errors), `null` for a run that completed or suspended. The run's [record](#run-records) is written before the event is sent |
| `run_status` | `{session_id, run_id, status}` — a live run started (`blocked_on_approval`) or stopped (`running`) waiting on an approval, or started or stopped waiting on an `ask_human` question or on what an MCP server asked (`status` stays `running`); `GET /api/runs` carries the request and `waits_on` |
| `session_created` | `{session_id, agent, title, workspace_root?}` — `workspace_root` is there when the agent started the chat in another directory (`start_session(workspace=)`), which may be new to the folder list |
| `session_retitled` | `{session_id, title}` — `title` is `null` once it was cleared |
| `session_updated` | `{session_id, pinned, archived}` — the chat was pinned, unpinned, archived or brought back |
| `session_deleted` | `{session_ids, all}` — chats were deleted: one with its tasks (`session_ids`), or every chat (`all: true`, `session_ids` empty) |
| `session_appended` | `{session_id}` — entries landed in the chat without a run (a subagent report held after a stop); refetch the session |
| `session_rewound` | `{session_id}` — the chat was rewound (`POST /api/sessions/{id}/rewind`): messages were cut from its end; refetch the session |
| `session_workspace_changed` | `{session_id, workspace_mode, workspace_mode_rev, workspace_root}` |
| `processes_changed` | `{session_id, running}` — a background process of the chat started or ended; refetch its list |
| `config_changed` | `{configured, model, profile_id, name}` — refetch `/api/config` |

It does not replay history. On every connection or reconnection, fetch current state from
`/api/sessions` and `/api/runs` before processing new events. The server closes
subscribers that fall behind; recover them with the same snapshot-first flow.
To find Runs that finished while disconnected, query `/api/runs/history` with
`since`.

### Run records

`/api/runs/history` and `/api/schedules/{id}/runs` return run records: one
per run, from its first leg to its end and across a resume.

| Field | |
| --- | --- |
| `run_id` | the id the run's stream and lifecycle events carry: its first leg's |
| `session_id` | the run's chat; `null` for a schedule's fire that started no run, and for a run whose chat was deleted |
| `agent`, `source` | the agent it ran on, and what started it: `"user"` or `"schedule:<id>"` |
| `status` | `running`, `waiting` (suspended on a card), `completed`, `failed`, `cancelled`, `interrupted`, or `skipped` (a fire that started no run) |
| `error` | a [run error](#run-errors); `null` for a run that completed, or still runs or waits |
| `started_at`, `finished_at` | epoch seconds; `finished_at` is `null` while it runs |
| `usage` | what the run spent, `null` when it called no model: `input_tokens` (cached ones included), `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `total_tokens`, each summed over the run's model calls; and, when known, `last_input_tokens` — the last call's prompt size — and `context_window`, the window that call was budgeted against |
| `model` | the name of the model the run ran on — the value `/api/agents` gives as `model`; `null` when it can't be named, and on a record from before 0.9.453 |
| `model_label` | the name Settings → Models gives that model now, read when you ask: a renamed profile renames its past runs; `null` when no profile is on it, or the server has no model settings (`create_app` without `settings_dir=`) |

- **One run, one or more legs.** A message queued while a run streams that
  is still waiting when it ends starts a new leg of the same run: a run of
  its own to the agent, with its own id — `ctx.run_id` in a
  [hook](observability.md#hooks), and the `run` of the `ref`, `at` and
  `entry` of the messages it holds — recorded under the first leg's
  `run_id`. A resume stays in its leg. For a run's first leg the two ids
  are the same.
- **`model` is the latest leg's.** A run that failed and was continued after
  a model switch is still one record: all of its usage then reads as the new
  model's. Two model profiles on the same model name read as one.
- **The record comes first.** When `run_finished` arrives, the run's record
  already holds its final `status` and `usage`: read it with
  `/api/runs/history?run_id=`.
- **Paging.** `since` filters by `finished_at` while the order is by
  `started_at`, so a run that ends while you page may be returned twice,
  never skipped: drop repeats by `run_id`.
- **Deleting a chat deletes all of its content. Each run's token counts,
  times and model stay, for usage statistics; deleting every chat deletes
  them too.** Such a record has
  `session_id: null` and `error: null`, and reads `cancelled` if the run had
  not ended; a run that spent nothing leaves no record.

### Run errors

Why a run did not complete is one object wherever the API reports it —
`error` on a run record (`/api/runs/history`, `/api/schedules/{id}/runs`), on
`run_finished` and on a chat's summary; `last_error` on a chat and on a
schedule — or `null` where there is nothing to report:

```json
{"message": "Incorrect API key provided", "code": "provider_auth"}
```

`message` is the text to show. `code` is always there: one of the
[run error codes](#chat-sse-streams) a stream's `run_failed` event carries. A run
that was stopped reads `cancelled`. `internal` also stands for an outcome
recorded with no finer code: a schedule's fire that started no run (`message`
says why), or a record written before codes were kept.

The chat stream's own `run_failed` event is a different, richer payload (see
below).

### Other behavior

- Starting a chat stream for a Session with a live Run attaches to that Run
  instead of starting a second one or failing.
- Workspace routes always access the workspace in read-only mode, regardless
  of the Agent's mode, and preserve its `denied_paths`. They hide regenerable
  files such as `__pycache__`, `*.pyc`, `venv`, and `node_modules`. The
  folder listing (`/api/workspace/files`) shows dotfiles, except `.git` and
  any the read rules don't allow (`.env`, credential stores).

### Blocking turns

`POST /api/chat` runs its turn as the same supervised Run a stream starts,
and answers once that Run ends. So the Run holds the chat for the whole
turn: another `/api/chat` for it gets 409 `run_active`, while a stream's
message, a subagent's report, or a scheduled fire for the chat is injected
into it — `output` is then the Run's last answer.
`/api/chat/cancel`, deleting the chat, or shutdown stops it (409
`run_cancelled`); a failure answers 500 `run_failed`; it counts toward the
concurrent-run cap (429). A client that disconnects mid-turn doesn't stop
it: the Run finishes into the chat, as a detached stream's does.

No client sees a blocking turn's approval requests, so its gated Tool calls
don't wait for one: the Agent's `approval_handler` decides, else the call is
denied — as for [`Runner.run`](tools.md#tool-approval).

## Chat SSE streams

`POST /api/chat/stream` and `/api/chat/reconnect` return a `text/event-stream`
of `event:` / `data:` pairs: the Runner's
[typed events](streaming.md#event-catalog), with JSON-encoded data. An event
the Runner emits keeps its name, in snake_case: `ToolCallStarted` is
`tool_call_started`. Those with nothing to show have no frame (`RunStarted`,
`ModelCallStarted`, `TurnEnded`); the other names below are the server's own.
Not to be mixed up with [`run_started` and `run_finished`](#lifecycle-events),
which `/api/events` sends for every chat's runs.

`?` marks a field that may be absent.

| SSE event | Payload |
| --- | --- |
| `session` | `{session_id, run_id}` — first frame of every stream: the chat, and the run it follows (the id its lifecycle events carry) |
| `snapshot` | `{session_id, status, entries}` — re-attach prologue: the completed turns so far |
| `text_delta` | `{delta}` |
| `reasoning_delta` | `{delta}` |
| `output_discarded` | `{}` — clear the current turn's rendered deltas |
| `model_call_completed` | `{message, usage}` — the model's reply, assembled; `usage` is that model call's, with `last_input_tokens` its prompt size and, when known, `context_window` the window it was budgeted against (run records keep the last one) |
| `input_injected` | `{content, turn, origin, token}`: `origin` is [who produced it](cancellation.md#who-produced-an-input) — `"user"`, or `"subagent"` for a task's report, `"scheduler"` for a schedule's fire. `token` is the message's id: the `id` its `/api/chat/inject` gave or was given |
| `input_rejected` | `{token, origin, reason, turn}`: an [input guardrail](guardrails.md) refused a queued message. It is dropped and the run goes on; the frame carries no content, `token` says which message it was |
| `tool_call_started` | `{id, name, arguments, elapsed?}` — `arguments` is the raw JSON string. `elapsed` is how many seconds the call has run, on a call `/api/chat/reconnect` replays while it still runs; a live frame has none — the call just started |
| `tool_call_progress` | `{id, message, progress, total}` — how far running call `id` has got ([tool progress](tools.md#reporting-progress)). Each replaces the call's previous one; none comes after its `tool_call_completed`. `message` is free text, possibly several lines (at most 16,384 characters); `progress` and `total` are numbers or `null` |
| `tool_call_completed` | `{id, name, output, is_error, images?, arguments?, task?}` — `images` lists `{index, mime_type}` stubs served by `GET /api/sessions/{id}/tool-images/{call_id}/{index}`. An error carries the call's `arguments`: a call rejected before it started (denied by policy, unknown tool, malformed arguments, …) sends no `tool_call_started` first. `task` is the `spawn_id` of the subagent task the call started or continued (`spawn_subagent`, `send_to_subagent`); a session's `tool` messages carry it too |
| `tool_call_failed` | `{id, name, type, message, hint?}` — call `id` raised an error (`type` is its class). The run goes on: the call's `tool_call_completed` follows, with what the model is told |
| `todo` | `{call_id, name, todos}` — a structured todo update, in place of that call's `tool_call_completed` |
| `approval_required` | `{id, name, arguments, reason, scopes, granted, expires_at}` → answer via `POST /api/chat/approve`. `reason` says why the call asks (empty when nothing stands out beyond "not pre-approved"); `scopes` is what "always allow" would cover — every entry, remembered together (`[]` = don't offer it); `granted` is true when remembered approvals already answered it — show a note, not a card; `expires_at` (epoch seconds, `null` = never) is when an unanswered request stops waiting live: the run suspends |
| `approval_resolved` | `{id, approved, cause, superseded?}` — the request `id` was settled: `cause` is `user` (an answer from any tab), `cancel` (the run was stopped, or `POST /api/chat/send_now` denied the card nobody had answered — then `superseded: true`: the call did not run because a new message came first; `input_injected` says when the run reads it) or `policy` (the chat's permission mode was switched while it waited, and the new mode allows or refuses the call), or `reviewer` (always `approved: true`: the Agent's `approval_handler`, [asked before the card](web-ui.md#approvals), approved this one call; no `approval_required` came first, so a client starts a fresh record for the id). Sent to every attached client and replayed with the turn, so a card never stays open once decided |
| `suspended` | `{id}` — the run stopped at call `id` to wait for its answer: an approval card nobody answered by `expires_at`, an `ask_human` question nobody answered within `suspend_after`, or a tool that put its answer off. The stream ends, with no `run_completed` or `run_failed`. The card stays open; answering it (`POST /api/chat/approve` or `POST /api/chat/answer`, any time, even after a restart) resumes the run. Meanwhile the chat's `GET /api/sessions/{id}` carries it as `waiting` (`kind` `approval`, `question`, or `call` for another tool's wait, which a message to the chat resumes) and `GET /api/runs` lists the run as `waiting` |
| `turn_started` | `{turn, agent}` |
| `model_call_retrying` | `{attempt, max_attempts, delay, message}` — the model call failed transiently; attempt `attempt + 1` follows in `delay` seconds |
| `context_compacting` | `{active}` — the context policy began (`true`) or ended (`false`) slow [compaction](context.md) work; always a pair, and `false` precedes any `context_compacted` |
| `context_compacted` | `{reason, reactive, summary, tokens_before, tokens_after, detail, position, usage}` — a [compaction notice](context.md); `position` is how many of the run's own entries came before it, `usage` what its summary calls spent (`{input_tokens, output_tokens, cache_read_tokens, cache_write_tokens}`, or `null` when it made none) |
| `refs` | `{refs, entries}` — the `ref`s of the user messages the run just finished holds, in order, and one for one their `entries`: `{question, answer}`, the `{run, index}` of the message and of its reply's first answer (`null` when none came), as a reload's `at.first` places them; precedes `run_completed`. Absent without a checkpointer, or when the run holds a user entry the stream never showed (a structured-output repair prompt): the next load of the chat names them |
| `timing` | `{finished_at, duration}` — the run just finished, as its segment recorded it (epoch seconds; seconds), so a live answer reads as on reload; precedes `run_completed`. Absent when the segment went untimed |
| `mcp_unavailable` | `{servers}` — `[{name, error}]`: Settings → MCP servers this run could not connect to, as it starts; it goes on without their tools. Live only, not replayed on reload |
| `elicitation` | `{id, server, message, schema, url, timeout, expires_at}` — an [MCP server asks the user](mcp.md#servers-that-ask-the-user) in the middle of a tool call → answer via `POST /api/chat/elicit`. `server` is its name (`null` when it has none) and `message` its words, plain text. Either `schema` is the form to fill in (MCP's flat JSON Schema; no `properties` means a yes or no) and `url` is `null`, or `url` is an `http(s)` link the user is asked to open and `schema` is `null`. `timeout` is how many seconds it waits and `expires_at` (epoch seconds) when that ends, both `null` when it waits as long as its call. Replayed by `/api/chat/reconnect` while the run lives; in no transcript |
| `elicitation_resolved` | `{id, action, cause}` — request `id` was settled: `action` is what the MCP server was told (`accept`, `decline` or `cancel`), `cause` is `user` (an answer from any tab), `timeout` (nobody answered in time) or `cancel` (its call ended first: the run was stopped). It carries no values: what the user filled in goes to the server only. A client that stopped the run closes the card itself, as its stream ends before this |
| `run_completed` | `{output, usage, direct?, cut?}` — the run answered. The stream then ends, unless messages were still queued: the next run over them follows on the same stream. `direct` (only ever `true`): `output` is the run's last tool result, from a [`return_direct`](tools.md#the-result-as-the-answer-return_direct) tool, and the page draws it as the answer. `cut` (likewise; from 1.5.2): the answer was cut at the output token limit, so `output` is partial, or empty |
| `run_failed` | `{type, message, code, status_code?, retryable?, hint?}` — the run ended without an answer, stopped (`code` `cancelled`) or failed; always the stream's last frame |

A `run_failed` event's `code` classifies the failure; `status_code` and
`retryable` come from a provider error, `hint` from any lovia error carrying
one:

| Run error code | Meaning |
| --- | --- |
| `provider_auth` | the provider rejected the credentials (401 / 403) |
| `provider_not_found` | the provider has no such model or address (404) |
| `rate_limited` | the provider rate-limited the request (429) |
| `overloaded` | the provider is overloaded (503 / 529) |
| `timeout` | the provider request timed out |
| `network` | the connection to the provider failed |
| `provider_error` | any other provider failure |
| `context_overflow` | the prompt exceeds the model's context window |
| `budget_exceeded` | a `RunBudget` limit tripped |
| `max_turns` | the run hit `max_turns` without finishing |
| `cancelled` | the run was cancelled |
| `guardrail` | a guardrail rejected the input or output |
| `output_invalid` | the output didn't parse into the agent's `output_type` |
| `internal` | anything else |

Chat streams do not use Last-Event-Id. After a disconnect, POST
`/api/chat/reconnect` again to receive the latest `snapshot`, a replay of the
in-flight Turn (including any pending `approval_required`, and the latest
`tool_call_progress` of each call still running), and then live events. The same recovery applies when the server disconnects a slow client.
Comment lines (`:`) are keep-alives and should be ignored.

When to reconnect: a chat whose `GET /api/sessions/{id}` carries a non-null
`active_run_id` has a run going; and an `/api/chat/approve` or
`/api/chat/answer` that returns `resumed: true` has just restarted a
suspended run with no client attached. In both cases POST
`/api/chat/reconnect` to follow it.

Clients must ignore what they do not know: an SSE event with an unknown name
(here and on `/api/events`), an unknown field in a payload or a JSON
response, an unknown key in `/api/info`'s `features`. New ones are added in
any release and are not a breaking change.

## The bundled browser client

`lovia/web/static/js/core/api.js` is a dependency-free client for chat, Session,
scheduling, Workspace, Memory, and related endpoints. Methods that decode JSON
reject with an `Error` carrying `status`, `code`, and `hint`. The streams
(`streamChat`, `reconnect`) and the bodiless actions (`approve`, `answer`,
`cancel`, `deleteSession`, `deleteAllSessions`) resolve to the raw `Response`
instead; turn a failed one into the same `Error` with `apiError(response)`,
which is exported for your own `fetch` calls too. `readSSE(response)` is an
async generator over a stream's `{event, data}` pairs:

```js
import { api, readSSE } from "./api.js";

const res = await api.streamChat({ message: "hello" });
for await (const { event, data } of readSSE(res)) {
  if (event === "text_delta") render(data.delta);
}
```

Copy it into your own front end, or read it as the reference implementation
for any language — it is intentionally small. Like the page's other
JavaScript modules it is not part of the [stable surface](stability.md).

## Types for your client

`/api/openapi.json` describes every route and, under `components.schemas`,
every SSE payload. Generate TypeScript from a running server, again after
each upgrade:

```bash
npx openapi-typescript http://127.0.0.1:5683/api/openapi.json -o lovia-api.d.ts
```

OpenAPI has no way to describe an event stream, so each stream's events are
one schema whose properties map an event's name to its payload:
`ChatStreamEvents` for `/api/chat/stream` and `/api/chat/reconnect`,
`LifecycleEvents` for `/api/events`. With `readSSE` from the
[bundled client](#the-bundled-browser-client):

```ts
import type { components } from "./lovia-api";

type ChatEvents = components["schemas"]["ChatStreamEvents"];
type ChatFrame = { [K in keyof ChatEvents]: { event: K; data: ChatEvents[K] } }[keyof ChatEvents];

const res = await api.streamChat({ message: "hello" });
for await (const frame of readSSE(res) as AsyncIterable<ChatFrame>) {
  if (frame.event === "text_delta") render(frame.data.delta);
  else if (frame.event === "tool_call_started") showCall(frame.data.name, frame.data.arguments);
  // anything else, a newer event included: ignore it
}
```

The types describe the server you generated them from. A newer one may send
events, fields and `features` keys they lack: handle what you know and ignore
the rest, as [Chat SSE streams](#chat-sse-streams) requires — so no
exhaustive `switch` over `frame.event`.

## ChatStore

`ChatStore` is the storage bundle behind the API: a `Session` for transcripts,
a metadata table for `ChatMeta` rows (titles, timestamps, pins, and the
resumable `active_run_id`), a checkpointer, and schedule and run-record tables.
`ChatStore.sqlite(path, wal=True)` keeps everything in one file, in WAL mode so
the stores sharing it do not queue behind each other (see
[Web server](web-server.md));
`ChatStore.in_memory()` is for tests and demos; `ChatStore(session=...,
meta_path=...)` wraps a custom `Session` backend while keeping the
metadata features.

## Sharp edges

- **The API has no rate limits, and no authentication unless you ask.**
  `create_app(token=...)` adds token authentication, and `serve()` never
  exposes the API anonymously off loopback ([Authentication](#authentication)). User identities, permissions, quotas,
  and other multi-user concerns belong in your gateway. `cors_origins` stays
  unset (no CORS) until configured.
- **Chat SSE responses are POST-initiated.** Use `fetch` + a reader for
  `/api/chat/stream` and `/api/chat/reconnect`; native `EventSource` will not
  work for them. `GET /api/events` is the `EventSource`-compatible stream.
- **`output` in `tool_call_completed` is a string**: the rendered result the model
  received ([`ToolCallCompleted.output`](streaming.md#tools-and-approval)),
  not the tool's raw return value. Structured results reach a client as their
  own frames (`todo`) or as [UI components](web-extensions.md#ui-components).
- **Snapshots are per-turn, not per-token.** A re-attach mid-sentence
  replays that sentence's deltas from the turn buffer; your renderer must
  tolerate re-seeing deltas it already drew (idempotent rendering by turn,
  or just clear on `snapshot`).

## See also

- [Web server](web-server.md) — the server around these routes
- [Streaming](streaming.md) — the in-process form of the same events
- Example: [`27_web_api.py`](../../examples/27_web_api.py)
