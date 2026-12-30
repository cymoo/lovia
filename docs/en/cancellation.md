# Cancellation & steering

You can still control a live run: `CancelToken` requests a stop, while
`Mailbox` adds new user guidance at the start of the next turn.

| Goal | Channel | Takes effect |
| --- | --- | --- |
| Stop the current Run as soon as practical | `CancelToken` | At once in a model reply or a running tool; else at the next safe point |
| Add or correct guidance | `Mailbox` | At the next turn boundary |

## Cancellation

```python
from lovia import Agent, CancelToken, Runner

agent = Agent(name="analyst", model="<model>")
token = CancelToken()
handle = Runner.stream(agent, "Run a long analysis.", cancel_token=token)

# From an event handler, request handler, or another coroutine:
token.cancel("user clicked stop")
# Equivalent when you have the handle: handle.cancel("user clicked stop")
```

The run raises `RunCancelled` and its stream ends with `RunFailed`. Three things
are cut at once; everything else stops at the next safe point (below).

- **A model reply that is streaming**, or still awaited: the provider's
  request is closed and the turn leaves nothing in the run — no half-written
  answer, no half-built tool call. This holds for the final answer too. A
  resume asks that call again. What the cut call cost (its input, and the
  output generated so far) is not in the run's `usage`: providers report usage
  when a reply ends.
- **A [compaction](context.md)**: the summary being written is dropped, its
  tokens uncounted too, and those made before it are kept, so the next
  compaction goes on from there.
- **Asynchronous tool calls still running**: each receives `CancelledError` (a
  shell command's process group is killed), leaves no result, and a resume
  settles it by `Tool.idempotent` — an idempotent tool runs again, any other
  gets "Interrupted: … outcome is unknown". A tool with a step that must
  finish catches `CancelledError`, finishes the step, and raises it again.

The token is always available as `ctx.cancel_token`, even when the caller did
not supply one. Hooks and tools can therefore stop their own run. Agent-as-tool
sub-runs inherit the parent token, so one cancellation stops the whole tree.

Cancellation cannot interrupt a synchronous tool's worker thread: it may
finish, and its side effects may still occur after the run ends. Nor can it
decide what a provider does once its request is closed; most stop generating.
A custom provider is cut by a `CancelledError` where it awaits its next
chunk, as any task is; let it through.

The safe points are the start of a turn, the moment before each model call,
each tool call (before it runs and after its result lands), and the retry
backoffs. A cancel that lands once the *final* answer has been read in full
has no later safe point: that run completes.

## Steering a live run

Use a `Mailbox` when the user refines the task while the Agent is working:

```python
from lovia import Agent, Mailbox, Runner

agent = Agent(name="analyst", model="<model>")
mailbox = Mailbox()
handle = Runner.stream(agent, "Analyze these logs.", mailbox=mailbox)

mailbox.push("Focus on the 5xx spike around 14:00.")
result = await handle
```

At the start of each turn the runner takes the messages queued by then, one at
a time, and persists each as a normal user message — unless an
[input guardrail](guardrails.md) refuses it, in which case that message is
dropped and the run goes on. A push never interrupts the current model or tool
phase; `interrupt` (below) cuts the tool phase short.

| Operation | Effect |
| --- | --- |
| `token = mailbox.push(content)` | Queue content for the next turn; the token (a string) names it |
| `mailbox.push(content, origin="...")` | The same, naming who produced it (below) |
| `mailbox.push(content, token="...")` | The same, under a token of your own — unique, and known before the push |
| `mailbox.remove(token)` | Withdraw content that has not been taken |
| `mailbox.interrupt(token)` | Have the run read the queued messages now, without waiting for its tools |
| `mailbox.pending()` | What is queued, left in place: items with `content`, `origin`, `token` |
| `mailbox.drain()` | Take everything queued (the same items) |
| `ctx.mailbox.push(content)` | Steer from a Tool or Hook |

A `TurnStarted` Hook runs immediately before that turn takes the mailbox, so a
push from the Hook lands in the same turn. Other pushes land in the next turn.
Each message is settled by one event carrying its token:
[`InputInjected`](streaming.md#model-output) when it joined the run,
`InputRejected` when a guardrail refused it.

Messages left in a caller-supplied mailbox remain available for a later run.
Messages left in the runner-created default mailbox are unreachable. An
Agent-as-tool sub-run deliberately gets its own mailbox.

`interrupt(token)` names a message still queued and asks the run to read it
now. The run stops its tool phase the way a stop does — calls still running
are cut, calls not started are not run — but instead of ending, it gives each
of those calls an error result and goes on to its next turn, which takes every
queued message as usual. A call cut while running gets "Interrupted: a new
message arrived before this tool returned; its outcome is unknown…"; one that
never started gets "Not run: …". Those results arrive as
`ToolCallCompleted(interrupted=True)`. A model reply being written is finished
first, and its calls are not run. The same limits as a stop apply to what a
cut call may still be doing (a sync tool's thread, a remote process). Like a
stop, it does not cut a call's gates: a call waiting on a guardrail or an
approval waits until it is answered, then does not run — whoever holds the
approval should settle it (the web UI does).

It returns `False` when the message is no longer queued or no run is reading
the mailbox. `True` means the request stands until the message is taken or
withdrawn, or the run ends. A run that ends without another turn — a final
answer, a `return_direct` tool, `max_turns` — leaves the message queued, as any
leftover push.

### Who produced an input

Not every user-role message was typed by the user: a subagent's report, a
scheduled instruction and the runner's own output-repair request reach the
model the same way. Each input entry therefore carries an `origin`:

| `origin` | Produced by |
| --- | --- |
| `"user"` | the person using the agent |
| `"agent"` | another model: an Agent-as-tool prompt, a subagent's task, `send_to_subagent` |
| `"subagent"` | a subagent, as its report |
| `"scheduler"` | a schedule's fire (`lovia web`) |
| `"runtime"` | the runner, such as an output-repair request or the notice that a reply was cut |
| `None` | unknown: a record from before origins, or history a caller built without saying |

New input that names no origin is the user's: a string or a plain
`user(...)` message given to `Runner.run`, and a bare `mailbox.push(content)`.
Code that speaks for something else says so — `user(prompt, origin="agent")`,
`mailbox.push(note, origin="my-plugin")` (a plugin uses a name of its own;
the five above are lovia's). `Message.origin`, `InputEntry.origin` and
`InputInjected.origin` all carry it, through Sessions and Checkpoints.

An origin is a label for your checks, your UI and your audit trail, claimed
by the code that supplied the input. It does not change what the model is
sent, and it gives content no extra authority.

## See also

- [Budgets & limits](budgets.md) — stop automatically at resource limits
- [Streaming](streaming.md) — observe cancellation and injected messages
- Examples: [`14_reliability.py`](../../examples/14_reliability.py),
  [`16_steering.py`](../../examples/16_steering.py)
