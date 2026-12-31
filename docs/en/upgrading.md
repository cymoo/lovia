# Upgrading

This page lists the breaking changes to the surface
[Stability](stability.md#covered) covers, newest first, one section per
release; an **Unreleased** one on top holds what the next release brings.
Each table maps what you wrote before to what you write now. From 1.0 on,
each comes with a deprecation shim kept for at least one minor release and
30 days; before 1.0 they shipped in patch releases with no shim.

## Unreleased

No breaking changes. Fixed: `lovia web` stuttered while a long thought streamed
into an opened thinking block, and froze for a moment when such a chat was
reloaded or reopened mid-thought.

## v1.5.3

No breaking changes. Fixed: a model reply with nothing in it, a provider hiccup, is
[retried](retries.md#retry-policy) instead of ending the run at once with an
empty output.

Fixed: `lovia[web]` could reach no public HTTPS endpoint on a Linux without
system certificates; it now [uses `certifi`'s](providers.md#networking-timeouts-proxies-tls)
there. An error over a certificate says which setting to check.

## v1.5.2

No breaking changes. Changed: the workspace section of the system prompt states the root's absolute
path (on the remote host, for a remote workspace), so a model need not run
`pwd` to learn it.

Fixed: a model reply cut at the output token limit while still reasoning, with
no text and no tool call, [is sent back to the model](running.md#sharp-edges)
instead of ending the run with an empty output. When a run still ends on a
reply cut at that limit, partial or empty, `lovia web` says so under it, and the
HTTP API marks it `cut`.

## v1.5.1

No breaking changes. New: an SSH host may carry its port, `user@host:2222`, in
the [add dialog](web-ui.md) and in
[`RemoteHost.ssh`](workspace.md#remote-workspaces). Fixed: an image the assistant
drew again under the same file name showed its earlier version in the chat
until the page was reloaded.

## v1.5.0

No breaking changes. New: [`Extension(needs_setup=)`](web-writing-extensions.md#extension),
with which an extension says it waits to be set up. One that passes it needs
`lovia[web]>=1.5.0` in its `host` extra: an older lovia refuses the field.

## v1.4.0

No breaking changes. New: an [extension](web-settings.md#extensions) can be
turned off and on, an install can be cancelled, and a removal undone until
the next start. The `/api/extensions` routes, which no contract covers,
changed shape.

## v1.3.1

A bug fix that changes what a cancel does, with no shim: cancelling a run
while it was [compacting its context](context.md) did nothing until the
summary being written was complete.

| Before | Now |
| --- | --- |
| A custom `ContextPolicy` or `Summarizer` ran on after a cancel until it returned | It gets `CancelledError` where it awaits, as when the run's task is cancelled. One with a step that must finish catches it, finishes the step, and raises it again |
| The summary call's tokens were in `usage` | A call cut short is not counted |

## v1.3.0

`lovia.events` and the chat stream's SSE events get one name per family,
days after 1.0 and while few depend on them. There is no shim: an old event
name raises `AttributeError`, an old SSE name is never sent.

| `lovia.events` before | Now |
| --- | --- |
| `MessageCompleted` | `ModelCallCompleted`, with `agent` and `turn` too |
| `ModelRetrying` | `ModelCallRetrying` |
| `UserMessageInjected` | `InputInjected` |
| `MessageEvent`, the base of those about inputs | `InputEvent` |
| `OutputDiscarded` was a `DeltaEvent` without a `delta` | It is a `TurnEvent`, with `agent` and `turn`; a hook on `DeltaEvent` gets only text and reasoning |
| `ContextCompacted.session_id`, `.entries_after` | In a hook, `ctx.session_id`; the view is the next `ModelCallStarted.entries` |
| `ToolCallFailed(error, call=None)` | `ToolCallFailed(call, error)`: `call` is always there |
| A run whose task was cancelled (`asyncio.wait_for`) or whose consumer closed its stream (`aclosing`) sent its hooks nothing more | They get `RunFailed` with `RunCancelled`, its `__cause__` the original exception ([Observability](observability.md#hooks)) |

| [Chat stream](http-api.md#chat-sse-streams) before | Now |
| --- | --- |
| `message_completed` | `model_call_completed` |
| `retrying` | `model_call_retrying` |
| `user_injected` | `input_injected` |
| `tool_call` | `tool_call_started` |
| `tool_progress` | `tool_call_progress` |
| `tool_result`, its text in `result` | `tool_call_completed`, its text in `output` |
| `done` | `run_completed` |
| `error`, the run's when the stream then ended | `run_failed` |
| `error` with `code: "tool_error"`, a tool's | `tool_call_failed`, with the call's `id` and `name` and no `code` |
| `context_compacted` carried `session_id` | It doesn't: the stream's `session` event does |

`/api/events` and `window.lovia` are unchanged.

## v1.2.1

A bug fix that changes what a cancel does, with no shim: cancelling a run
while the model was replying did nothing until the reply had been read to its
end.

| Before | Now |
| --- | --- |
| `CancelToken.cancel()` / `handle.cancel()` during the final answer's stream: the run read the whole reply and ended in `RunCompleted` | The reply is [cut at once](cancellation.md#cancellation) and the run ends in `RunCancelled` (`RunFailed` on the stream), saved as interrupted without that turn. Code that cancelled and then read `result()` now handles `RunCancelled` |
| A cancel during a reply that called tools ended in `RunCancelled` once the reply was read, with its text and calls in the checkpoint | It ends at once, and that turn is not in the checkpoint: a resume asks the call again |
| The cancelled call's tokens were in `usage` | They are not: the provider is never asked for the rest, and reports usage only at a reply's end |

## v1.2.0

No breaking changes. New: the `ModelCallStarted` event,
`MessageCompleted.finish_reason` and `CompactionNotice.usage` (see
[What the model was sent](observability.md#what-the-model-was-sent)). Code
that matches on every event type skips the ones it doesn't know, as
[Stability](stability.md#covered) says.

## v1.1.1

A bug fix that changes what `lovia web` sends for a server added in
[Settings → MCP](web-settings.md#mcp-servers).

| Before | Now |
| --- | --- |
| `${VAR}` and `${VAR:-default}` in a Settings server were sent as written | Filled from lovia web's environment each time the server connects; a server naming an unset variable doesn't connect, and its row says which |

## v1.1.0

No breaking changes. New: an MCP server can
[ask the user](mcp.md#servers-that-ask-the-user) mid-call
(`MCPServer(elicitation=…)`, `create_app(elicitations=…)`); off unless a
handler is passed, and `lovia web` passes one.

## v1.0.0

No breaking changes: code that runs on v0.9.504 runs on 1.0 unchanged. From
an older 0.9, read the sections below from your version up. They start at
v0.9.352; releases before it are not covered here.

## v0.9.500

Browser pairing (v0.9.496) is gone again: it cost every browser a step and
still didn't keep out a program running as you, the agent's shell included.
`lovia web` on loopback answers any browser and any script, as before
v0.9.496, and now refuses a page of another site or port: see
[Web security](web-security.md#what-it-keeps-out) for what each mode keeps
out.

| Before | Now |
| --- | --- |
| A browser paired once, through the link the first start opened or Settings → General → Pair another browser | Open `http://127.0.0.1:5683` in any browser; nothing to pair. `~/.lovia/web-pairings-*.json` can be deleted |
| `lovia web --no-open`, `LOVIA_WEB_NO_OPEN=1` | Gone, as is opening the browser at the first start: drop the flag (it is now an unknown argument) |
| A script on this machine sent `LOVIA_WEB_TOKEN`, or got `401 pairing_required` | No credentials needed while the server has no token; one started with `LOVIA_WEB_TOKEN` still needs it |
| Behind a reverse proxy without a token, `--allowed-host` named the address for pairing | It is needed for every change the page makes: under nginx's default `Host`, a POST from the page gets `403 local_origin_required` (its `Origin` is the public name) until `--allowed-host NAME` names it |
| An extension's page script had to use `lovia.fetch` | `lovia.fetch` still adds the path prefix and handles a 401, and a bare `fetch('/api/…')` works again on a server with no token; `lovia.fetch('//other.host/…')` no longer throws. `ctx.api` is unchanged |
| `serve(app)` on loopback paired browsers and opened one | It does neither; `token=` and `auth=` are unchanged |

## v0.9.498

An extension installed by lovia before 0.9.465 loads again (v0.9.493 had
stopped loading it): at its first start lovia names its bare `site/` in its
`extension.json`, once. Nothing to do. One with no site directory at all
says how to get it back: **Update** in Settings → Extensions when it has a
recorded source, else remove it and install it again from its package.

## v0.9.497

lovia ships a skill, `write-lovia-extension`: where extensions load, the
assistant knows how to write, test and hand over one. See
[Skills](web-settings.md#skills).

| Before | Now |
| --- | --- |
| `Extensions.app_options()`'s `extension_skills` held the extensions' skill directories | It starts with lovia's own (`kind` `"builtin"`), so an app of your own that passes it gets the skill too: drop that entry to leave it out. `lovia.web.testing.serve_extension()` serves the extension's skills alone |

## v0.9.496

An app lovia serves on loopback with neither `token` nor `auth` — `lovia
web`, `lovia web --app`, `serve(app)` — no longer answers every program on
the machine, the agent's own shell included. Browsers pair. (Taken out
again in [v0.9.500](#v09500).)

| Before | Now |
| --- | --- |
| `http://127.0.0.1:5683` opened the page in any browser | The first start opens your browser on a one-time pairing link, and that browser stays paired: the plain address and your bookmarks work, across restarts. Another browser pairs through Settings → General → Pair another browser. With `--no-open`, `LOVIA_WEB_NO_OPEN=1` or over SSH the link is printed instead |
| A script or `curl` called the local API without credentials | It gets `401 pairing_required`. Start the server with `LOVIA_WEB_TOKEN` set (or build the app with `token=`) and send `Authorization: Bearer <token>`; the browser then asks for that token |
| Started with its output redirected (a service, a log file), the page opened at the printed address | No pairing link is printed there: start it in a terminal once to pair a browser, or set a token |
| An extension's page script called the API with a bare `fetch('/api/…')`, or put an API route in a `src` | Use `lovia.fetch`: it sends the browser's pairing, which every route needs but the event stream and lovia's own file URLs (workspace files, attachments, tool images, logs) |
| An agent's file tools read the browsers' profiles (`~/Library/Application Support/Google/Chrome`, `~/.mozilla`, …) | Denied, as credential stores are |

## v0.9.495

`lovia web init-extension DIR` starts a standalone extension project, and an
extension declares the lovia it runs on in a `host` extra. See
[Start a project](web-writing-extensions.md#start-a-project) and
[Declare the lovia version](web-writing-extensions.md#declare-the-lovia-version).

| Before | Now |
| --- | --- |
| An install or update whose result held a second `lovia` distribution (`lovia` in `dependencies`, or a dependency's) was kept, beside the lovia that runs | It is refused, and the installed release stays. Drop lovia from `dependencies` and declare it as `host = ["lovia[web]>=X.Y.Z"]` under `[project.optional-dependencies]` |
| A version check of the extension's own, in its code (`_check_lovia()`), was the only one | A `host` extra is checked before an install or update is kept and before each import, against the lovia that runs: one outside the range is refused on install, and fails to load (its row says why) after lovia changed. Install a lovia in the range, or a release of the extension made for this one |
| An empty `host` extra, or one holding anything but one lovia range, meant nothing | It is refused: write one entry, `lovia` or `lovia[web]` with a version range |

## v0.9.494

A `customize` hook that changed what `lovia web` rebuilds for every chat
used to be dropped without a word; it is now refused, and an extension can
ship skills. See [What `customize` may change](web-writing-extensions.md#what-customize-may-change).

| Before | Now |
| --- | --- |
| A `customize` that replaced the base `instructions`, the workspace or the `Skills` plugin was served, and the change lost on the next chat | It is refused: an extension's is skipped and its row says why, `default_app(customize=)`'s raises `UserError`. Add a fragment with `agent.with_instructions(fn)`; ship skills with `Extension(skills=...)` or add the directory in Settings → Skills |
| An extension's `customize` could repeat Settings' MCP plugin's name, or replace an earlier extension's `approval_handler` | Refused, with a hint: give your `MCP(...)` a `name=`; an agent keeps the first extension's handler |
| A `customize` that appended to `agent.tools` and then raised left the tool on the agent the next extension got | Each extension's gets lists of its own: a failure changes nothing |
| `scripts` and `styles` names were not checked; `"/view.js"` was read as `"view.js"` | Each must be a file in `static`, by its relative path inside it, or the extension fails to load |
| `app_options()` gave `ui`, `lifespan` and `customize` | It also gives `extension_skills`, a `default_app` argument: keep passing `**extensions.app_options()` whole |

## v0.9.493

An extension installed by lovia before 0.9.465 no longer loads. See
[Extensions](web-settings.md#extensions).

| Before | Now |
| --- | --- |
| `<home>/extensions/<id>/site/` loaded where `extension.json` named no site directory (installed before 0.9.465, or placed by hand) | The row says it failed to load. To keep it as it is, add `"site": "site"` to its `extension.json`; or **Update** it in Settings → Extensions, which installs it again from its recorded source. Both keep its `data/`. Don't remove it: removing deletes its data |

## v0.9.492

The extension contract settles before 1.0: the connection signals take the
page's names, and [Stability](stability.md#covered) lists what an extension's
author can rely on.

| Before | Now |
| --- | --- |
| `ctx.events()` yielded `("connected", {})` at each (re)connection and `("disconnected", {})` when the stream ended | `("open", {})` and `("close", {})`. Only the new names are sent: match on `"open"` to read what is |
| `from lovia.http_config import client_options` | `from lovia import client_options`; the old path still imports, not covered |
| `from lovia.web.extensions import *` brought `Extensions` too | Only `Extension` and `ExtensionContext`; import `Extensions` by name |

## v0.9.490

The web UI asks the Agent's `approval_handler` before it shows an approval
card. See [Approvals](web-ui.md#approvals) and
[`review()`](tools.md#tool-approval).

| Before | Now |
| --- | --- |
| In a web chat, an Agent's `approval_handler` was never consulted: the card always decided | It is asked first (for at most 10 s, if `async def`); its yes approves that one call with no card, anything else puts the card up. Return `"ask"` when unsure — `"deny"` and `False` also show the card. A blocking `POST /api/chat` is unchanged |
| `approval_resolved.cause` was `user`, `cancel` or `policy` | It can also be `reviewer` (with `approved: true`), sent without an `approval_required` first; the same value appears as `cause` in a chat's `approvals`. A client keying its state on a prior card must start a fresh record for the id |
| A permission mode switched while remembered approvals were looked up could let a grant from the old mode approve the call | The call is judged again under the new mode: settled as `policy` if it allows or denies, else its card asks as the new mode does |

## v0.9.489

The assistant's tools can no longer read `lovia web`'s extension trees. See
[Workspace](workspace.md#modes) and [Extensions](web-settings.md#extensions).

| Before | Now |
| --- | --- |
| The assistant could read `<home>/extensions/` (writes were denied) | Reads and writes are denied in every mode, for a `--home` of your own too; `<home>/dev-extensions/` likewise. To work on an extension's code, open its source project |
| `PROTECTED_CONFIG` held the `~/.lovia/extensions` write rule | It is in `CREDENTIAL_PATHS`, as a read and write deny, with `~/.lovia/dev-extensions` |
| `project_agent(agent, root, config, policy=)` | `project_agent(agent, root, config, deployment=)`: the instructions' rules and the protected trees both come from the deployment |

## v0.9.453

A run's record outlives its chat: what was spent is kept for usage
statistics, and nothing of the chat is. See
[Run records](http-api.md#run-records).

| Before | Now |
| --- | --- |
| Deleting a chat deleted its run records | The records that carry `usage` stay, with `session_id: null` and `error: null`; one that had not ended reads `cancelled`. Skip records with a `null` `session_id` where you list a chat's runs from the whole history |
| Deleting a schedule deleted every run record it started | Only the records of fires that started no run go; the runs it started stay in their chats' history |

## v0.9.443

`--readonly` and `--no-workspace` now also keep Settings from starting a new
command on the server.

| Before | Now |
| --- | --- |
| Under `--readonly` or `--no-workspace`, Settings → MCP could add, edit and test a stdio server, a project's `.mcp.json` server could be turned on, and an extension installed or updated | Each is refused with `403 workspace_locked`. HTTP servers, switching and removing servers, and removing extensions still work; what is already configured keeps running. To add one, restart without the flag, or edit `config.json` |

## v0.9.440

[Stability](stability.md) promises less than it did: a class's documented
members only, a structural set of `data-part` names, the i18n mechanism but
not the page's key names, and fewer routes — those that serve the built-in
page alone are marked **UI-internal** in [HTTP API](http-api.md). Nothing
there changed in this release; read [Not covered](stability.md#not-covered)
for what may change later.

| Before | Now |
| --- | --- |
| `lovia.on('agent', ({ agent }) => …)` | `lovia.on('state', (s) => …)` and read `s.agent`: compare it with the last one you saw, since `state` comes for any field |
| `lovia.on('view', ({ view }) => …)` | The same, with `s.view`. `state` comes once the page's task is over, not during the change. `lovia.on` throws for the two removed names |
| `lovia web --trusted`, `--auto-allow`, `--max-turns`, `--max-retries`, `--max-tokens`, `--no-followups`, `--no-memory`, `--no-subagents`, `--instructions`, `--instructions-file`, `--memory-dir` (removed in 0.9.146) stopped with a message naming the setting that replaced each | argparse's "unrecognized arguments". The settings live in `config.json` ([Settings](web-settings.md#the-assistant)) |
| `LOVIA_WORKSPACE_MODE`, `LOVIA_AUTO_ALLOW`, `LOVIA_MAX_TURNS`, `LOVIA_MAX_RETRIES`, `LOVIA_FOLLOWUPS`, `LOVIA_MEMORY_DIR`, `LOVIA_INSTRUCTIONS_FILE`, `LOVIA_MAX_TOKENS` stopped the CLI the same way | Ignored. A server you kept read-only with `LOVIA_WORKSPACE_MODE=readonly` now needs `--readonly` |

## v0.9.439

The public Python surface shrinks before 1.0: what a package exports is what
[Stability](stability.md) covers. A name dropped from a package still imports
from its submodule, where it is not covered and may change in any release.
Nothing was renamed, so each row is a change of import path.

| Before | Now |
| --- | --- |
| `from lovia import AnthropicProvider, OpenAIChatProvider, Provider` | `from lovia.providers import ...` |
| `from lovia import InMemorySession, InMemoryCheckpointer` | `from lovia.stores import ...` |
| `from lovia import ResultStore, FileResultStore` | `from lovia.context import ...` |
| `from lovia import OpenAIEmbedder, SkillsError, SkillNotFoundError` | `from lovia.plugins import ...` |
| `from lovia import MCPError` | `from lovia.plugins.mcp import MCPError` |
| `lovia.ContextPolicy` | `lovia.context.policy.ContextPolicy` (not covered) |
| `lovia.Checkpointer`, `RunHead`, `RunSnapshot` | `lovia.checkpointer` (not covered) |
| `lovia.InvalidToolArguments` | `lovia.exceptions.InvalidToolArguments` (not covered); `except ToolError` catches it |
| `lovia.providers.supports_vision` | `lovia.providers.base.supports_vision` (not covered) |
| `lovia.transcript`: `messages_to_entries`, `input_to_entries`, `split_system`, `leading_system_count`, `unanswered_tool_calls`, `has_images`, `without_images`, `to_json_safe` | Same import, no longer in `__all__`: not covered |
| `lovia.tracing.SpanName` | Removed. Compare a span's name with the string: `"run"`, `"model_call"`, `"tool_call"` |
| `lovia.tracing.NoopTracer` | Same import, no longer in `__all__`: not covered. Pass no `tracer=` instead |
| `lovia.tools`: `Permission`, `PermissionFn`, `ToolPolicy`, `ToolInvoker`, `ToolResultRenderer`, `result_to_text` | `lovia.tools.base` (not covered) |
| `lovia.tools`: `HumanQuestion`, `QuestionOption`; `ProgressReporter`; `html_to_markdown` | `lovia.tools.human`; `lovia.tools.progress`; `lovia.tools.page` (not covered) |
| `lovia.plugins`: `Index`, `Doc`, `Hit`, `Fusable`, `HybridIndex`, `KeywordIndex`, `VectorIndex`, `NotesStore`, `FileNotesStore` | `lovia.plugins.memory` (not covered) |
| `lovia.plugins`: `SkillSource`, `SkillCatalog`, `DirectorySkillSource`, `Skill`, `SkillFilter` | `lovia.plugins.skills` (not covered) |
| `lovia.plugins`: `ChildSpec`, `RunChildFn`, `ForkSeed`, `DeliverFn` | `lovia.plugins.subagents` (not covered) |
| `lovia.plugins`: `TodoList`, `TodoStatus`, `render_todos`; `ViewInjector` | `lovia.plugins.todo`; `lovia.plugins.base` (not covered) |
| `lovia.plugins.mcp`: `MCPServer`, `MCPServerLike`, `normalize_schema`, `render_mcp_content` | Same import, no longer in `__all__`: not covered |
| `lovia.context`: `ContextPolicy`, `CompactionRequest`, `ContextResult` | `lovia.context.policy` (not covered) |
| `lovia.context`: `Summarizer`, `transcript_to_text`; `REQUIRED_SECTIONS`, `SUMMARY_SYSTEM_PROMPT`, `SUMMARY_WRAPPER` | `lovia.context.summarizer`; `lovia.context.prompts` (not covered) |
| `lovia.context`: `Stage`, `StageContext`, `ClearToolResults`, `OffloadToolResults`, `SummarizeHistory`, `TruncateHistory` | `lovia.context.stages` (not covered) |
| `lovia.context`: `CompactionState`, `OffloadRecord`, `SummaryState`; `TokenBudget`, `TokenCounter` | `lovia.context.state`; `lovia.context.tokens` (not covered) |
| `lovia.workspace`: `CommandResult`, `DirEntry`, `EditResult`, `FileBytes`, `FileChange`, `FileContent`, `GrepMatch`, `ProcessChunk`, `ProcessOutput`, `ProcessStart`, `ProcessStatus`, `WorkspaceMode` | `lovia.workspace.types` (not covered) |
| `lovia.workspace`: `LocalWorkspaceSession`; `FileTooLargeError`; `FileOp` | `lovia.workspace.local`; `lovia.workspace.errors`; `lovia.workspace.policy` (not covered) |
| `lovia.workspace.Verdict` | `lovia.Verdict` |
| `lovia.workspace`: `Decision`, `merge_verdicts` | `lovia.approvals` (not covered) |
| `lovia.workspace`: `DANGEROUS_COMMANDS`, `CREDENTIAL_PATHS`, `PROTECTED_CONFIG` | `lovia.workspace.rules` (not covered). `DEFAULT_BASELINE` stays, so does `from lovia.workspace import READ_ONLY, DEV_TOOLS, IRREVERSIBLE` |
| `lovia.workspace`: `WorkspaceLike`, `WorkspaceSession`, `ShellExecutor` (importable, never in `__all__`) | `lovia.workspace.protocol` (not covered) |
| `lovia.workspace`: `WorkspaceSessionBinding`, `setup_workspace`, `with_workspace` (importable, never in `__all__`) | `lovia.workspace.workspace` (not covered) |
| `lovia.web.RunDepsFn` | `lovia.web.run_deps.RunDepsFn` (not covered) |

Event base classes now sort by one thing, what the event is about:

| Before | Now |
| --- | --- |
| `events.ErrorEvent` | Removed. Subscribe to `ToolCallFailed` and `ModelRetrying` themselves |
| `ToolCallFailed` was an `ErrorEvent` | A `ToolEvent`: a handler or `isinstance` check on `events.ToolEvent` now sees it too |
| `ModelRetrying` was an `ErrorEvent` | A `TurnEvent`: a handler or `isinstance` check on `events.TurnEvent` now sees it too. Like `TurnStarted`, it carries the `agent` and `turn`; constructing one by hand needs them |
| `lovia.events` had no `__all__` | It lists `Event`, the six bases, the 19 events and `CompactionNotice`. `from lovia.events import *` no longer brings `ToolCall`, `Usage` or `TranscriptEntry` |

From v0.9.385 to v0.9.438, only the releases below changed the covered surface.

## v0.9.426

| Before | Now |
| --- | --- |
| The `/review` command and its `command.review` message key | Gone. Ask for a review in your own words, or add a `review` [skill](skills.md) |

## v0.9.409

| Before | Now |
| --- | --- |
| Message keys `composer.queuePlaceholder`, `composer.queueSend`, `composer.queueTip` | Gone: Enter steers a running chat instead of queueing. Drop your overrides of them ([Wording and languages](web-customizing.md#wording-and-languages)) |

## v0.9.401

| Before | Now |
| --- | --- |
| `lovia web` listened on port `8000` by default | `5683`. Pass `--port 8000` or set `LOVIA_PORT=8000` to keep the old address ([CLI options](web-settings.md#cli-options)) |
| `--log-level` / `LOVIA_LOG_LEVEL` defaulted to `info` | `warning`. Pass `--log-level info` to see each run's steps and every HTTP request again |

## v0.9.395

| Before | Now |
| --- | --- |
| `lovia.workspace.SCRATCH_DIR` (`"tmp"`): the agent's scratch folder inside the root | Gone. Scratch files go in a folder of the root's own under the host's temp directory ([Workspace](workspace.md#background-processes)) |

## v0.9.384

Follow-up suggestions are written by the chat's own model, as
[`#ask` links](web-server.md#follow-up-suggestions) in its answer, instead of
by a separate call after it.

| Before | Now |
| --- | --- |
| `create_app(followups=True)`: a separate model call after each run drew chips under the answer | The same flag adds a short instruction to each chat's agent; the model may end an answer with `- [question](#ask)` links, which the page draws as chips that send. Task chats' agents are not told |
| `create_app(followups=my_fn)` with a `FollowupFn` | Gone. Pass `followups=False` and tell your agent in its `instructions` when to write `[question](#ask)` links; the page sends any of them |
| `create_app(followup_model=...)` | Gone: no separate call is made. Drop it |
| `lovia.web.FollowupFn`, `FollowupRequest`, `generate_followups`; `lovia.web.followups.FOLLOWUP_INSTRUCTIONS`, `parse_followups`, `coerce_suggestions` | Gone |
| `POST /api/sessions/{id}/followups` | Gone (404) |
| `/api/info`'s `features.followups` | Gone |
| The aux role (Settings → Models) made titles and follow-ups | Titles only |

## v0.9.379 – v0.9.383

No breaking changes to the covered surface. The new
[`create_app(settings_dir=)`](web-server.md#models-from-settings) serves
`/api/info` with `features.chat_model` true and `features.settings` false, so
a client of your own that offers model settings when `features.settings` is
true checks `features.chat_model` instead
([Feature flags](http-api.md#feature-flags)).

## v0.9.378

| Before | Now |
| --- | --- |
| A [view](web-extensions.md#views)'s container had no padding beyond the top bar's height | It pads the content: 8px under the top bar, 20px at the sides, 40px below. A view that pads itself drops its own, or keeps the old container with `[data-part="view"] { padding: var(--lv-topbar-h) 0 0; }` |

## v0.9.377

| Before | Now |
| --- | --- |
| `registerMessageAction` with an `icon` that is a lower-case word but no built-in icon's name (`'thumbsup'`) drew the word as text | Throws, listing the built-in names. Other text (`'👍'`, `'OK'`) still draws as text, and `registerView`'s `nav.icon` now takes text too |
| An `index.html` filling a block the page doesn't have rendered without it | `create_app` raises `UserError` |
| The string `toast.extensionFailed` took `{name}` | It also takes `{reason}`, the error's message |
| A bare `<button>`, `<a>` or `<select>` directly in `topbar_actions` or `composer_actions` kept the browser's look | Draws like the page's own controls there. To keep your own look, give the element a class |
| `lovia.web.auth.token_dependency` (not exported since v0.9.363) | `from lovia.web import require_token`: the token check, for routes of your own |

## v0.9.376

| Before | Now |
| --- | --- |
| `[data-part="background"]` (never documented) | `[data-part="background-list"]` |
| `data-part` values `open`, `stop`, `ended`, `clear` in the Background and Files panels (never documented) | Gone: they were internal hooks, not parts |
| `localStorage` key `lovia.plan.open` | `lovia-plan-open`. Every key the page writes now starts with `lovia-` |

## v0.9.375

| Before | Now |
| --- | --- |
| A `ui_result` envelope longer than the tool's output cap was cut, and the card showed it as text | `ui_result` raises `ToolError` inside the tool call: return less, or keep the data with `put_ui_data` ([Bulk data](web-extensions.md#bulk-data)) |

## v0.9.370 – v0.9.374

No breaking changes to the covered surface.

## v0.9.369

The workspace is a plugin.

| Before | Now |
| --- | --- |
| `Agent(workspace=ws)` | `Agent(plugins=[ws, ...])`, the workspace listed first |
| `agent.workspace` | `workspace_of(agent)` (`lovia.workspace`) |
| `agent.clone(workspace=ws)` | `agent.clone(plugins=[ws, ...])` |
| A custom `WorkspaceLike` passed as `workspace=` | Give it `name = "workspace"` and a `setup` that returns `await setup_workspace(self, ctx)`, then list it in `plugins` |
| `Subagents()` with no catalog: the child had none of the parent's plugins | The child keeps the parent's plugins except `Subagents` (workspace, MCP, Skills, Todo, ...). In lovia web it also drops `Memory` and `Scheduling` |

## v0.9.368

No renames; two behaviour changes.

| Before | Now |
| --- | --- |
| Anthropic prompt caching off unless `cache_system` was set | On by default for the official API; a compatible gateway stays off. Set `cache_system: False` to turn it off |
| `@tool(strict=True)` marked the schema strict whatever its shape | Sends the schema's strict form; a signature with none (a `dict[str, X]` parameter, say) raises `UserError`. Drop `strict=True` there |

## v0.9.367

| Before | Now |
| --- | --- |
| `lovia.eval` | Removed. Score a `RunResult` with plain assertions, or with another `Agent` as the judge ([Testing](testing.md)) |
| `LOVIA_EVAL_JUDGE_MODEL` | Removed with `lovia.eval` |
| `render_view`, `clear_marker`, `offload_marker`, `summary_entry` from `lovia.context` | No longer exported (they stay in `lovia.context.render`, which is not covered) |
| A custom compaction stage in `Compaction(stages=[...])` | `stages=` picks, orders and configures the built-in stages. A new kind of decision takes a custom `ContextPolicy` ([Context](context.md)) |

## v0.9.366

| Before | Now |
| --- | --- |
| The `spawn_subagent` / `send_to_subagent` result text names the task (`[spawn <id>]`) | The text no longer carries the id. Read it from the result's `raw`: `{"subagent": {"id", "agent", "spawn", "kind"}}`, or from `task` on the `tool_result` SSE frame and on a session's `tool` messages |

Chats from before this release keep their old text: their earlier tasks can't
be followed up, and their cards lose *View task*.

## v0.9.365

| Before | Now |
| --- | --- |
| `lovia.transcript.safe_window` | Removed. To drop middle entries, cut where `lovia.context.render.pair_safe_cuts()` says it is safe (not covered) |

## v0.9.364

| Before | Now |
| --- | --- |
| `InMemoryResultStore` (`lovia`, `lovia.context`) | Removed. Without a result store, recall falls back to the transcript |
| `ContextCompacted.entries_before` | Removed. A handler reads the full transcript from `ctx.entries` |
| `lovia.transcript.assistant_to_entries` | Removed |
| `MCPConnection.refresh_tools()` | Removed |
| `SkillsError` subclassed `Exception`; its hint was glued on after two spaces | Subclasses `LoviaError`: `except LoviaError` catches it, and its hint renders as `\n  hint: ...` |

## v0.9.363

This release carries #743, #748 and #749 (web) and #755 (MCP).

**MCP**

| Before | Now |
| --- | --- |
| `MCPServer(auto_reconnect=...)`, `MCPConnection.auto_reconnect` | Removed. A server that dies mid-run is reported as a tool error and not reconnected |

**`lovia.web` (Python)**

| Before | Now |
| --- | --- |
| `RouterDeps`, `build_api_router`, `wire_subagents`, `subagent_deliver`, `QuestionRegistry`, `token_dependency` from `lovia.web` | No longer exported. To serve the API without the page, mount `create_app(agent, ui=False)` ([HTTP API](http-api.md#mounting-a-create_app-app)). `create_app(wire_subagents=...)` is unchanged |
| `ChatUI(empty_title=, empty_description=, empty_examples=)` | `ChatUI(welcome_title=, welcome_description=, welcome_examples=)` |

**HTTP API**

| Before | Now |
| --- | --- |
| `?session=` on `/api/workspace*`, `/api/memory`, `/api/skills` | `?session_id=` (also on `/api/originals*` and `/api/config/project/mcp`, which are not covered) |
| `workspace` on a chat request | `workspace_root` |
| `/api/info` `features` as a free-form dict, with `scheduling` and `events` | A fixed set of keys, always present ([Feature flags](http-api.md#feature-flags)). `scheduling` and `events` are gone: every server has both |
| A run's error as a string: run records' `error` + `error_code`, a schedule's `last_error`, a chat summary's `error`, `run_finished.error` | One shape everywhere: `{message, code}` or `null` ([Run errors](http-api.md#run-errors)). `error_code` is folded into `error` |

None of these keep an alias for the old name. The page's own URL
(`/?session=<id>`) is unchanged.

**The web page (`window.lovia`)**

| Before | Now |
| --- | --- |
| `lovia.openSession(id)` | `lovia.openChat(id)` |
| `lovia.on('session', fn)` | `lovia.on('chat', fn)`; the payload is still `{ sessionId }` |
| `lovia.registerToolView(name, view)` | `lovia.registerToolCard(name, card)` |
| Globals in `lovia.d.ts`: `View`, `ViewContext`, `MessageRef`, `MessageAction`, `SlashCommand` | `LoviaView`, `LoviaViewContext`, `LoviaMessageRef`, `LoviaMessageAction`, `LoviaCommand`; new: `LoviaRenderer`, `LoviaRenderContext`, `LoviaSnapshotContext`, `LoviaToolInfo`, `LoviaToolCard` |
| A `register*` call ignored fields it didn't know | It throws a `TypeError` naming the field, refuses a class instance, and keeps a frozen shallow copy of the object |
| Any component kind | Kinds starting `lovia.` are reserved: `registerRenderer` and `ui_result` refuse them |

## v0.9.352 – v0.9.362

No breaking changes to the covered surface. The page's JavaScript modules
moved into feature folders in this range (`js/api.js` → `js/core/api.js`, and
so on); they are internal, and the old paths answer 404.
