# Architecture

How lovia is put together, for anyone changing lovia itself — people and coding
agents alike. If you are *using* lovia, read [Core concepts](en/concepts.md)
instead.

It is one page on purpose. Each section says what a part is for and the few
rules it lives by; the depth is in the code's own docstrings and in
[`docs/design/`](https://github.com/cymoo/lovia/tree/main/docs/design).

## Three layers

```
web/         HTTP + SSE + the chat page          (lovia[web], optional)
  ↑
workspace/   files and shell under one policy
  ↑
core         everything else: the agent loop
```

Each layer imports only the ones below it. Core never imports `workspace/` or
`web/` (type-only imports aside).

## One run, start to finish

`Runner.run()` is a thin, stateless facade. The run itself is
`RunLoop.stream()` in `runtime/loop.py` — start reading there.

1. **Resume or start.** A stored snapshot for this `run_id` is picked up;
   otherwise the transcript is built: system prompt, Session history, input.
2. **Admit the input.** Input guardrails are asked about each new user
   message. Nothing is saved until they pass.
3. **Each turn:**
    1. Take what the mailbox holds (steering), past the same guardrails.
    2. Build this call's *view* of the transcript (compaction, injected
       reminders) and call the provider.
    3. Run the tool calls the model asked for — or, with none, settle the
       answer. A stop cuts the running calls and ends the run;
       `Mailbox.interrupt()` cuts them too, gives every call left an error
       result, and goes on to the next turn.
4. **Settle the answer.** Parse it (repair once if it must be structured),
   then ask the output guardrails: accept, reject, or send it back.
5. **Finish.** Mark the checkpoint completed, *then* append the run to the
   Session.

Every step emits events; hooks and the stream consumer see the same ones.

## Where things live

| Area | Files | What it is |
| --- | --- | --- |
| Public surface | `agent.py`, `runner.py`, `events.py`, `exceptions.py` | `Agent` (config, immutable by convention), `Runner` (facade), event and error types |
| The loop | `runtime/` | `loop.py` orchestrates; `model_turn.py` calls the provider; `tool_calls.py` gates and runs tools; `run_state.py` holds the run's state; `checkpoint.py` saves it |
| Transcript | `transcript.py`, `messages.py`, `parts.py` | Entries (canonical), messages (a view of them), content parts |
| Providers | `providers/` | One adapter per wire format: transcript in, deltas out |
| Tools | `tools/`, `schema.py`, `approvals.py` | `@tool`, JSON Schema from type hints, allow / ask / deny verdicts |
| Checks | `guardrails.py`, `hooks.py` | Guardrails decide; hooks observe |
| Persistence | `session.py`, `checkpointer.py`, `stores/` | Finished runs, the run in flight, and their SQLite stores |
| Context | `context/` | What part of a long transcript one model call sees |
| Extensions | `plugins/` | `Plugin` and the built-ins: MCP, Skills, Todo, Memory, Subagents |
| Multi-agent | `agent_tool.py`, `plugins/subagents.py` | Agent-as-tool, background children |
| Steering | `steering.py`, `reliability.py` | Mailbox (messages into a run), cancel token, budget, retries |
| Workspace | `workspace/` | Policy, the session that enforces it, file and shell tools, remote hosts — attached to an agent as a plugin |
| Web | `web/` | `supervisor.py` runs chats; `api/` is the HTTP surface; `static/` is the page, its modules in `static/js/` grouped by feature (`core/`, `ui/`, `chat/`, `render/`, `files/`, `settings/`, `sidebar/`, `schedules/`, `workspaces/`) |

## The ideas to hold on to

### One place owns state

`Agent` is configuration: clone it, never mutate it. `Runner` holds nothing.
All mutable state of a run is one `RunState`, owned by `RunLoop`.

### The transcript is the truth

- `TranscriptEntry` is canonical: input, assistant text, reasoning, tool call,
  tool result. The loop, Sessions and checkpoints all store entries.
- `Message` is a lossy chat-shaped view derived from entries. Providers
  receive entries, never messages.
- An input entry carries an `origin` — who produced it. It is a label, and
  gives content no authority.

### Session and checkpoint

| | Session | Checkpoint |
| --- | --- | --- |
| Holds | runs that finished | the run in flight |
| Keyed by | `session_id` | `run_id` |
| Written | once, when a run completes | after each model call and each tool result |

Both are append-only. The full transcript is `session.load()` plus the
snapshot's entries. A run moves from one to the other in a fixed order —
checkpoint completed first, Session second — so it is never in both, and a
crash in between heals on replay.

### Compaction changes the view, never the record

A context policy decides what one model call sees. It never edits the
transcript or the Session. Its decisions are *sticky*: once a tool result is
cleared or a span summarized, it stays that way, so the prompt prefix stays
byte-identical from call to call and provider caches stay warm.

### Plugins are the one extension point

A plugin's `setup(ctx)` runs once per run and returns what it contributes:
tools, instructions, view injectors (transient entries added to one call's
view), hooks, guardrails, and a cleanup. MCP, Skills, Todo, Memory,
Subagents and the Workspace are all built this way. A plugin holds no control
flow of its own; the loop does.

Plugins are set up in list order, with no dependency resolution. The
workspace's `setup` opens the run's session and puts it in `ctx.workspace`,
so it is listed first: a plugin that reads `ctx.workspace` in its own `setup`
must come after it.

### Guardrails decide, hooks observe

| | Guardrails | Hooks |
| --- | --- | --- |
| Can stop something | yes | no |
| If it raises | the thing is refused | logged, the run goes on |
| Asked | before the fact | as events happen |

Three checkpoints: each new user message, each tool call, the final answer.
A guardrail decides and never rewrites.

### Tools: gated in order, run in parallel

Each call is *preflighted* serially, in the order the model asked — lookup,
arguments, permission, guardrails, approval. Calls that pass run concurrently.
A tool marked `parallel=False` waits for the others and runs alone. Every call
ends with exactly one result entry; one interrupted mid-run (a cancel cuts
running calls at once) has none, and a resume settles it by `Tool.idempotent`:
reruns it, or answers that its outcome is unknown.

A run has one agent from start to end. Another agent works through a tool
(agent-as-tool, Subagents) and reports back; choosing which agent answers a
message is application code, on the same Session.

### Workspace: one policy, two places it bites

A workspace is a plugin (`Agent(plugins=[Workspace.local(...)])`); the loop
knows nothing of it. One allow / ask / deny policy covers file paths and
shell commands.

- **`deny` is enforced in the session**, so a custom tool calling the session
  directly gets the same refusal.
- **`ask` is raised at the tool layer**, where it becomes an approval request.
- A path is judged by where it resolves, symlinks followed.
- The shell guard reads a command for the paths it names. It is advisory — it
  cannot see inside `python -c` — and only ever tightens.

A remote workspace (SSH, container) ships the same engine to the other
machine and runs it there. That is why the engine imports nothing but the
standard library.

### Web: a supervisor around the same loop

`web/` adds no second loop. `RunSupervisor` starts a `Runner.stream()` per
chat, mirrors its events for pages that connect late, and turns them into SSE
frames. Stopping, suspending on an unanswered approval and resuming are the
core's own mechanisms, driven from HTTP.

## Rules that keep it working

| Rule | Why |
| --- | --- |
| Core never imports `workspace/` or `web/` | The core stays three dependencies |
| `Agent` is cloned, never mutated | One agent serves many runs at once |
| A compaction stage never undoes a decision | Prompt caches depend on a stable prefix |
| The Session is append-only: no `replace` | A resume reloads history and must find it unchanged |
| Checkpoint completed before Session append | A run is never both finished and resumable |
| A view is cut only where `pair_safe_cuts()` allows | A tool call without its result breaks the provider |
| The workspace engine imports only the stdlib | It runs on hosts where lovia is not installed |
| Nothing of a run is saved before its input is admitted | A snapshot is resumed without re-checking |
| Guardrails decide, never rewrite | What was approved is what runs |

## Going deeper

| Topic | Read |
| --- | --- |
| Context compaction | [`design/context-compaction.md`](https://github.com/cymoo/lovia/blob/main/docs/design/context-compaction.md) |
| Guardrails and input origin | [`design/guardrails.md`](https://github.com/cymoo/lovia/blob/main/docs/design/guardrails.md) |
| Workspace permissions | [`design/permissions.md`](https://github.com/cymoo/lovia/blob/main/docs/design/permissions.md) |
| Remote workspaces | [`design/remote-workspace.md`](https://github.com/cymoo/lovia/blob/main/docs/design/remote-workspace.md) |
| Suspended runs | [`design/suspended-runs.md`](https://github.com/cymoo/lovia/blob/main/docs/design/suspended-runs.md) |
| The web layer | the `web-*.md` files beside them |

Tests run offline against `ScriptedProvider` (`lovia/testing.py`), a provider
that replays scripted turns. `AGENTS.md` has the commands.
