# Sessions & checkpoints

A **session** preserves conversation across runs. A **checkpoint** preserves
progress within one run for crash recovery and idempotency. They solve
different problems and do not replace each other.

| If you need to… | Use | Key |
| --- | --- | --- |
| Let the next Run remember earlier conversation | Session | `session_id` |
| Resume the same Run after a crash | Checkpoint | `run_id` |
| Preserve conversation and recover in-flight work | Both | Both keys |

## Sessions

```python
from lovia import Runner, SQLiteSession

session = SQLiteSession("chat.db")

await Runner.run(agent, "My project is called Atlas.", session=session, session_id="u1")
result = await Runner.run(agent, "What is my project called?", session=session, session_id="u1")
# "Atlas" — the second run loaded the first run's transcript as history
```

You control `session_id` — key it by user, thread, ticket, whatever your
product calls a conversation. The runner loads prior history at run start
and, when the run **completes**, appends the run's own entries as one
`Segment` (run id + entries + opaque per-run `meta`). Two implementations
ship: `SQLiteSession(path, *, wal=False)` and `InMemorySession()` (in
`lovia.stores`).

### The contract

The `Session` protocol is four methods — `segments(session_id)`,
`load(session_id)` (flat concatenation), `append(session_id, entries, *,
run_id=None, meta=None)`, `clear(session_id)` — with two properties doing
the heavy lifting:

- **Append-only.** There is deliberately no `replace`: a stored run is
  immutable. That's what lets a resumed run safely reload history, and what
  keeps run boundaries and per-run `meta` (e.g. carried
  [compaction state](context.md)) consistent.
- **Idempotent by `run_id`.** Appending again under an already-stored
  `run_id` is a no-op, so a replayed run never duplicates its entries.

The runner times each segment it appends: `meta["timing"]` is
`{"started_at", "finished_at"}` in epoch seconds, from the run's first start (a
resumed run keeps it, through the checkpoint's `RunHead.started_at`) to the
append. A session is thus also a timed run log; segments written before lovia
recorded timing have none.

Interrupted runs are *not* auto-appended — they live in their checkpoint.
Whether to record an abandoned partial as a finished segment is a **caller**
decision (the bundled web UI does this when a user stops a run); a finalized
partial must stay tool-consistent — `lovia.transcript.drop_dangling_tool_calls`
exists for exactly that.

### Maintenance

The bundled stores (not the protocol) provide two sanctioned carve-outs from
append-only.

Long-lived sessions accumulate huge old tool outputs — `trim_tool_results`
reclaims the space:

```python
trimmed = await session.trim_tool_results("u1", keep_chars=400, keep_runs=1)
```

It truncates *stored* tool outputs older than the last `keep_runs` runs
(structure, order, and `call_id` pairing preserved; idempotent). Pair it
with a [`FileResultStore`](context.md#result-stores) on the compaction
policy *before* relying on it — archived outputs stay recoverable via
`recall_tool_result`; un-archived ones are truncated for good.

`rewind` drops the transcript's tail — the primitive behind "edit that
message and resend" / "regenerate" (a linear, destructive undo; there is no
branching):

```python
removed = await session.rewind("u1", keep_entries=12)
```

`keep_entries` counts over the flat `load()` view. Whole later runs are
deleted; a run the cut lands inside is truncated, kept tool-consistent (a
dangling tool call at the cut is dropped too), and loses its per-run `meta` —
carried context state computed after content that no longer exists must not
leak back into the next run. `keep_entries=0` empties the session; a count at
or past the end is a no-op. If the rewound run has a live checkpoint, delete
it too — a later resume would replay the undone tail.

`search_text` finds the sessions whose user or assistant text contains a
query, ignoring case — read-only, the [web UI](web-ui.md)'s chat search:

```python
matches = await session.search_text("port 5432", limit=50)
# [TextMatch(session_id="u1", snippet="…listens on port 5432",
#            run_id="9f2c…", index=3), …]
```

Each match names the entry it was found in: its run (`run_id`) and its place
in that run's entries (`index`), the latest such entry of the latest such run.
That place never comes to name another entry — runs are only appended, and a
rewind cuts a run's tail rather than renumbering it.

In `SQLiteSession` the session with the latest matching run comes first
(`InMemorySession` lists the most recently started first); `session_ids`
limits the search to those. System prompts, reasoning, tool calls and results are
not searched. There is no index: runs are scanned newest first until `limit`
sessions match. It is optional for a custom `Session` too — without it the
web UI searches chat titles only.

`rewind` is optional for a custom `Session`. Implement
`async rewind(session_id, *, keep_entries) -> int` with the semantics above
and the [web UI](web-ui.md) offers edit-and-resend and regenerate on it; the
web layer checks for the method and hides both without it.

## Checkpoints

For runs that must survive crashes — or be safely re-issued — add a
checkpoint:

```python
from uuid import uuid4

from lovia import CheckpointOptions, Runner, SQLiteCheckpointer

cp = SQLiteCheckpointer("runs.db")

result = await Runner.run(
    agent,
    "Migrate the report format.",
    checkpoint=CheckpointOptions(cp, f"report-migration-{uuid4().hex}"),
)
```

The loop snapshots after the model turn and after **every tool result**, so
a crash loses at most the work in flight. A `RunSnapshot` holds the run's
own entries plus a small mutable head (`RunHead`): agent name, usage, turn
count, status (`running` / `interrupted` / `completed` / `failed`), and the
context policy's carried state. Your `deps` object is *not* snapshotted —
you re-supply it when resuming.

!!! note "Experimental"

    A checkpointer of your own — the `Checkpointer` protocol, `RunSnapshot`
    and `RunHead` in `lovia.checkpointer` — may change in any release.

### `run_id` is an idempotency key

`run_id` is the checkpoint's **sole, global** key — unlike a session it is
not scoped, so keep it unique per checkpointer (a UUID, a job id). What
happens when the id already exists is the `if_run_exists` policy:

| Policy | Existing run... | No stored run... |
| --- | --- | --- |
| `"resume"` (default) | continues it (replays it verbatim if already completed) | starts fresh |
| `"restart"` | discards it and starts fresh | starts fresh |
| `"fail"` | raises `UserError` | starts fresh |
| `"resume_only"` | continues it | raises `UserError` |

So a crashed worker just re-issues the same call: an interrupted run
resumes, a completed run replays its stored result without touching the
model, and either way the answer comes back. Two subtleties:

- **On resume, the new `input` is ignored** — the transcript already
  carries the original. `run_id` is a per-run idempotency key, not a
  conversation key; for conversational continuity use a session. To
  continue a known run *by id* with no new input:

  ```python
  Runner.run(agent, [], checkpoint=CheckpointOptions(cp, rid, if_run_exists="resume_only"))
  ```

- **A replay re-emits terminal events only.** Hooks and output guardrails
  ran on the original completion and are not re-run; usage folds into the
  caller; `finish_reason` is the original one (`None` from a checkpoint
  saved before 0.9.323). Session persistence
  *is* re-applied — idempotently — which heals a crash that landed between
  checkpoint finalization and the session append.

`CheckpointOptions` also takes `delete_on_success=True` (drop the snapshot
once the run is in the session — for runs whose durable record is the
session; the delete comes *after* the session append, so a store error in
between still leaves a replayable snapshot) and `resume_from=` (rehydrate a
`RunSnapshot` you obtained yourself).

### What resume actually does

Resuming rebuilds the run — system prompt re-rendered, session history
reloaded, the snapshot's entries appended — and then **drains pending tool
calls** (same turn number) before the loop continues. Completed results are
never re-run. A call left without a result:

- runs as usual if it never started — queued behind a barrier, or waiting
  on an approval that is answered now;
- runs again if it may have started and its tool is
  [`idempotent=True`](tools.md#interrupted-calls-and-idempotent);
- otherwise is not run: its result says its outcome is unknown, and the
  model decides what to do.

The snapshot records which calls may have started when the run stops
cleanly (cancel, suspension, a limit, an error, its stream closed by the
consumer). After a hard crash it can't, so every pending call counts as
possibly started. Resume the latest
snapshot of a run, one owner at a time: an older one passed as
`resume_from=` knows nothing of what ran since. A snapshot written before
lovia 0.9.331 records none of this, and resumes as it used to: every pending
call runs again.

A run resumes on the agent you pass in, so pass the one it started with: the
snapshot records its name (`agent_name`), and an unfinished run refuses to go
on as an agent of another name. A completed one only replays its stored
output, whoever asks.

## How the two stores relate

```
full transcript = session.load(session_id)   +   snapshot.entries
                  (all completed runs)            (the one in-flight run)
```

On success the order is fixed: checkpoint finalized **first**, then the
session append. A run can therefore never be both "persisted as done" and
"still resumable" — the crash window between the two heals on the next
replay, because the session append is idempotent.

Both SQLite stores accept `wal=True` (off by default): WAL journal mode
plus a busy timeout, for a database file shared with other writers —
several stores in one file, or a multi-process deployment.

Across lovia versions, each SQLite store records its schema version in a
`lovia_schema` table in its file and migrates an older database the first
time it opens it. A database that a newer lovia has migrated past what this
version knows is refused with an "upgrade lovia" error, never read with the
wrong schema. Stored entries are read leniently instead: fields this version
doesn't know are ignored, so what a newer lovia wrote still loads. Only an
unknown entry `type` is an error.

## Sharp edges

- **Reusing a completed `run_id` silently drops your new input** — by
  design (replay). If you meant "next turn of the conversation", that's a
  session, not a checkpoint.
- **Mark reads `idempotent=True`.** Without it, a read cut off by a crash
  isn't rerun on resume; the model is told its outcome is unknown and has
  to ask again. With it on a tool that charges or sends, a crash can repeat
  the charge.
- **`run_id` collisions across sessions corrupt nothing but confuse
  everything** — the checkpointer is global; two "runs" sharing an id are
  one run to it. Generate ids, don't compose them from user input.
- **`InMemory*` stores don't survive the process** — they exist for tests
  and ephemeral chat; pairing `lovia.stores.InMemoryCheckpointer` with "crash recovery"
  is a category error.

## See also

- [Core concepts](concepts.md#session-vs-checkpoint) — the mental model
- [Context management](context.md) — carried state and result stores
- [Web server](web-server.md) — how the bundled server wires Sessions
- Examples: [`05_sessions.py`](../../examples/05_sessions.py),
  [`15_resume.py`](../../examples/15_resume.py)
