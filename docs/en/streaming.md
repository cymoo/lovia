# Streaming

Use `Runner.stream()` when an interface must update during a run. Text deltas,
Tool calls, approvals, and terminal state all arrive as typed events;
[hooks](observability.md) use the same event types.

| Need | Entry point |
| --- | --- |
| Final result only | `await Runner.run(...)` |
| Show text, Tools, and approvals live | `Runner.stream(...)` |
| React to events without consuming a stream | `AgentHooks` |

```python
from lovia import Runner, events

handle = Runner.stream(agent, "Explain context windows in one paragraph.")

async for ev in handle:
    match ev:
        case events.TextDelta(delta=d):
            print(d, end="", flush=True)
        case events.ToolCallStarted(call=c):
            print(f"\n[{c.name}...]", end="")
        case events.RunFailed(error=e):
            print(f"\nrun failed: {e}")

result = await handle.result()
```

Events are plain dataclasses in `lovia.events`. Filter with `isinstance` or
`match` — every event derives from one of six base classes when you want a
whole category: `RunEvent`, `TurnEvent` (`agent`, `turn`), `DeltaEvent`
(`delta`), `InputEvent`, `ToolEvent` (`call`) and `ContextEvent`. Each
carries the fields named with it, so `ev.call` is there on any `ToolEvent`.
The base says what the event is about, not how it went: `ToolCallFailed` is
a `ToolEvent`, `ModelCallRetrying` a `TurnEvent`, `RunFailed` a `RunEvent`.

## The contract

Three guarantees shape every consumer:

1. **Iteration never raises for run failures.** Every stream ends with
   exactly one terminal event — `RunCompleted` or `RunFailed` — and then
   stops. Errors become exceptions only at `await handle.result()`. (Task
   cancellation and other `BaseException`s still propagate.)
2. **Deltas are provisional until `ModelCallCompleted`.** A transient
   mid-stream provider failure can discard partial output and restart the
   turn — see `OutputDiscarded` below. A run stopped mid-reply goes straight
   to `RunFailed`: what was streamed is not in the transcript, and whether to
   keep showing it is up to you.
3. **Tool events of one turn interleave.** Calls execute concurrently by
   default, so correlate events by `ev.call.id`, never by adjacency.

## Event catalog

### Run and turn lifecycle

| Event | Fields | When |
| --- | --- | --- |
| `RunStarted` | `agent` | once, before the first turn; not when the run fails while it is set up |
| `TurnStarted` | `agent`, `turn` | each turn, before the model call. A run resumed mid-turn starts that turn again, without a new model call |
| `TurnEnded` | `agent`, `turn` | each turn that ran to its end, after tools finish; a turn cut short goes straight to `RunFailed` |
| `RunCompleted` | `result` | terminal: the run succeeded |
| `RunFailed` | `error` | terminal: the run ended without a result |

`RunFailed` is not always an error; its `error` says which:

```python
from lovia.exceptions import RunCancelled, RunSuspended

match ev:
    case events.RunFailed(error=RunCancelled()):
        print("stopped")
    case events.RunFailed(error=RunSuspended() as e):
        print("waiting for an answer to", e.call)  # resume once there is one
    case events.RunFailed(error=e):
        print("failed:", e)
```

### Model output

| Event | Fields | When |
| --- | --- | --- |
| `TextDelta` | `delta` | a fragment of assistant text |
| `ReasoningDelta` | `delta` | a fragment of chain-of-thought, for providers that expose it — render as collapsed/secondary text, never rely on it for behavior |
| `ModelCallStarted` | `agent`, `turn`, `provider`, `entries`, `tools`, `settings`, `response_format`, `injected` | a model call is about to go out — [what it sends](observability.md#what-the-model-was-sent) |
| `OutputDiscarded` | `agent`, `turn` | the turn's streamed deltas so far are void; clear what you rendered — a fresh stream follows |
| `ModelCallRetrying` | `agent`, `turn`, `error`, `attempt`, `max_attempts`, `delay` | the model call failed transiently; per the [retry policy](retries.md), attempt `attempt + 1` follows in `delay` seconds |
| `ModelCallCompleted` | `agent`, `turn`, `entries`, `usage`, `context_window`, `finish_reason` | the model call succeeded, its reply fully assembled: the new `TranscriptEntry` values it produced, that model call's `Usage` (`input_tokens` is the prompt it sent), the window the context policy budgeted it against (`None` when unknown), and why the provider ended the call (`"length"`: cut at `max_tokens`; `None` when it said nothing) |
| `InputInjected` | `content`, `turn`, `origin`, `token` | an input joined the run as a user turn: a [mailbox](cancellation.md#steering-a-live-run) message at a turn's start, or the run's own prompt sending an answer back (`origin="runtime"`, no `token`), before the turn ends. `origin` is [who produced it](cancellation.md#who-produced-an-input), `token` the one its `push` returned |
| `InputRejected` | `token`, `origin`, `reason`, `turn` | an [input guardrail](guardrails.md) refused a mailbox message: it was dropped, and the run goes on. No content — `token` says which message |

`OutputDiscarded` fires when the runner recovers from a mid-stream provider
error by retrying
([`RetryPolicy.restart_on_partial`](retries.md)). The
persistent transcript is unaffected — it is assembled only from completed
turns.

### Tools and approval

| Event | Fields | When |
| --- | --- | --- |
| `ToolCallStarted` | `call` | just before a tool actually executes |
| `ToolCallProgress` | `call`, `message`, `progress`, `total` | the running call [reported progress](tools.md#reporting-progress); replaces its previous one |
| `ToolCallCompleted` | `call`, `result`, `is_error`, `output`, `interrupted` | the call reached a terminal outcome |
| `ToolCallFailed` | `call`, `error` | a non-terminal error scoped to one call (the run continues) |
| `ApprovalRequired` | `call`, `reason`, `scopes`, `.approve()` / `.reject()` / `.suspend()`, `.review()` ([advice](tools.md#tool-approval) from the agent's `approval_handler`), `.recheck()` | a gated tool is waiting for a decision |

The fine print that UIs get wrong:

- A call rejected **before** execution — unknown tool, malformed arguments,
  denied approval — emits `ToolCallCompleted(is_error=True)` **without** a
  preceding `ToolCallStarted`. Don't assume the pair.
- `ToolCallCompleted.result` is the raw return value (for type-aware
  consumers); `.output` is the rendered string the model actually received.
- Completions arrive in **completion order**, not request order.
- `ToolCallCompleted(interrupted=True)` is an error result the run wrote
  itself when [`Mailbox.interrupt`](cancellation.md#steering-a-live-run) cut
  the batch short: the call was cut while running (its outcome unknown) or
  never started; `.output` says which.
- `ToolCallProgress` is a state, not a delta: show the newest one per call
  and drop it at that call's `ToolCallCompleted` (none follows it). At most
  four a second per call; never stored.
- `ToolCallFailed` carries the exception for observability; the model sees
  the paired `ToolCallCompleted(is_error=True)` string. Terminal run
  failures are `RunFailed`, never `ToolCallFailed`.
- Resolve `ApprovalRequired` by calling `ev.approve()` or `ev.reject()`
  before your loop yields control back to the runner — or later,
  out-of-band, via `handle.approvals`. Unresolved requests are **denied**
  when the turn needs the answer, so a forgetful UI can't hang a run. Other
  calls of the same turn keep executing while the stream sits at this
  event. Full decision flow in [Tool approval](tools.md#tool-approval).

### Context

| Event | Fields | When |
| --- | --- | --- |
| `ContextCompacting` | `active` | the [context policy](context.md) announced slow work (a summary call) and is still at it (`True`), then finished or failed (`False`) |
| `ContextCompacted` | `notice` | the [context policy](context.md) produced a compacted view for this turn; the next `ModelCallStarted.entries` is that view |

`ContextCompacting` always comes as a pair, closed before any
`ContextCompacted` or terminal event, so a UI can say "compacting" instead
of looking stalled. Quick compactions emit neither.

`ContextCompacted.notice` is a JSON-safe `CompactionNotice` (reason,
reactive flag, token before/after, policy-authored `detail` lines, optional
summary, `position`: how many of the run's own entries came before it, and
`usage`: what the policy's own model calls spent on it, already in the run's
total, or `None` when it made none) — the same object the web UI replays, in
that place, when a finished session is reloaded.

## Patterns

**Progressive text with tool status** — the quickstart loop above; keep a
per-`call.id` map for concurrent tool spinners.

**Approval UI** — suspend on `ApprovalRequired`, show `ev.call.name` and
`ev.call.arguments`, call `ev.approve()`/`ev.reject()`:

```python
async for ev in handle:
    if isinstance(ev, events.ApprovalRequired):
        ok = await confirm_dialog(ev.call.name, ev.call.arguments)
        ev.approve() if ok else ev.reject()
```

**Server-side fan-out** — feed events into your own bus/SSE encoder; the
bundled [HTTP API](http-api.md) does exactly this, and
`lovia/web/sse.py` is a working reference for the translation.

**Observability without a UI** — the same events reach
[hooks](observability.md) even when nobody consumes the stream; prefer hooks
for metrics so instrumentation doesn't depend on who is iterating.

## Sharp edges

- **One iteration per handle.** A second `async for` raises `RuntimeError`;
  fan out downstream if several consumers need the events.
- **An abandoned stream is not a completed run.** Breaking out of the loop
  stops driving the run; `handle.result()` then reports abandonment instead
  of a result. Iterate to the terminal event (or use `await handle`) when
  you need the outcome. To stop the run there and then, running tools
  included, close the iterator from the task that read it
  (`async with contextlib.aclosing(aiter(handle)) as stream:`); after a bare
  `break` the run stays open until the handle is collected. Closed this way
  once its first turn has begun, a checkpointed run is saved as interrupted,
  so re-issuing its `run_id` resumes it.
- **Render deltas as provisional** until `ModelCallCompleted` — one
  `OutputDiscarded` and a naive UI shows the same paragraph twice.

## See also

- [Running agents](running.md) — the handle and result surface
- [Tool approval](tools.md#tool-approval) — every way to resolve approvals
- [Observability](observability.md) — the same events, as hooks
- Example: [`03_streaming.py`](../../examples/03_streaming.py)
