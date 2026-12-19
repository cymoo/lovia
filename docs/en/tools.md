# Tools

`@tool` wraps a typed callable as a `Tool` and derives its JSON Schema. The
Runner handles validation, concurrency, retries, timeouts, and truncation.

```python
from typing import Annotated

from pydantic import Field

from lovia import tool


@tool
async def lookup_order(order_id: str) -> str:
    """Look up an order by id."""
    return f"{order_id}: shipped"


@tool(strict=True)
def search_docs(
    query: Annotated[str, "Search terms"],
    limit: Annotated[int, Field(ge=1, le=10)] = 5,
) -> list[str]:
    """Search internal documentation."""
    return []
```

Attach tools with `Agent(tools=[...])`. Sync functions run on a worker
thread so they never block the event loop; `async def` functions are awaited
directly.

Choose safeguards from the Tool's behavior:

| Tool characteristic | Recommended setting |
| --- | --- |
| Read-only and independent | Keep default concurrency |
| Writes or other non-reentrant side effects | `parallel=False` |
| Temporary failures are safe to retry | `retries=` and `timeout=` |
| Safe to call again after a crash (reads, lookups) | `idempotent=True` |
| Its result is the finished answer (a clause, a report) | `return_direct=True` |
| Charges, sends, deletes, or other sensitive effects | `permission="ask"` |
| Reads or writes a workspace `path` | [`permission=path_permission("read")`](workspace.md#as-a-library-and-from-custom-tools) |
| May return a large payload | `max_output_chars=` |

## Schema derivation

The model sees `name`, `description`, and a JSON Schema for the parameters:

- **name** — the function name, unless `@tool(name=...)` overrides it.
- **description** — the docstring (or `@tool(description=...)`). This is
  the model's only guidance on *when* to call the tool — write it for the
  model, not for colleagues.
- **parameters** — from type hints. Defaults make arguments optional;
  `Annotated[T, "text"]` adds a plain-string description;
  `Annotated[T, Field(...)]` carries full Pydantic constraints (bounds,
  patterns, descriptions). Pydantic models, dataclasses, `TypedDict`s,
  literals, and unions all work as argument types.
- **`strict=True`** — asks the provider to enforce the schema while the
  model writes the call (OpenAI `function.strict`, Anthropic `strict`). See
  [Strict tools](#strict-tools).

Arguments are validated (and coerced) against the signature before your
function runs. Invalid arguments never reach your code: they become an
`InvalidToolArguments` error result carrying a compact validation message
(naming any argument the signature lacks, next to the real parameter names),
which the model uses to correct the call — deterministic failures are not
retried.

### Strict tools

Without `strict`, the schema is advice: the model usually follows it, and
validation catches the call that does not. `@tool(strict=True)` has the
provider enforce it instead, so arguments always parse and always fit.

A strict tool goes out with `"strict": true` (`function.strict` for OpenAI,
`strict` on the tool for Anthropic) and its schema in the form strict mode
accepts:

- every argument is required, at every depth. One with a default is still
  sent by the model; the default moves into its description.
- no extra keys anywhere (`additionalProperties: false`).
- limits strict mode lacks (`ge=`, `le=`, `min_length=`, `max_length=`, …)
  move into the description too. Validation against the signature still
  applies them.

Some signatures have no strict form, and `@tool(strict=True)` raises
`UserError` for them when the module loads:

| Not expressible | Use instead |
| --- | --- |
| `dict[str, X]` — keys not known in advance | a list of key/value models |
| `Any`, a bare `list` or `dict` | a spelled-out type |
| a recursive model | a flat one |
| a tuple, a discriminated union | a model, a plain `A \| B` union |

`tool.parameters` holds the strict form, so that is where to look at what the
model is sent. `lovia.schema.strictify(schema)` is the function behind it: it
returns the strict copy, or `None`.

The flag is sent to every endpoint. One that does not know it either ignores
it or rejects the request; for the latter, leave `strict` off. Anthropic
limits a request to 20 strict tools and 16 union-typed (`X | None`)
parameters across them, so mark the tools where a malformed call costs
something, not all of them.

## Receiving the run context

Annotate one parameter as `RunContext` (any name) and the runner injects the
live per-run handle — dependencies, transcript, usage, mailbox, cancel
token:

```python
from lovia import RunContext, tool


@tool
async def save_note(ctx: RunContext, text: str) -> str:
    """Save a note for this conversation."""
    await db.save(ctx.session_id, text)
    return "saved"
```

The context parameter is excluded from the schema the model sees. At most
one parameter may carry the annotation (`UserError` otherwise). The full
related fields are covered in [Core concepts](concepts.md#runcontext-the-one-handle).

## Error semantics

A tool raising an exception does **not** end the run. The runner catches it,
renders a `"Tool error: ..."` string as the call's result, and lets the model
adapt — retry differently, pick another tool, or explain. Raise `ToolError`
(optionally with `hint=`) when you want to shape that message deliberately.

Three exceptions are special:

- `InvalidToolArguments` — deterministic; becomes an error result without
  retries (see above).
- `RunCancelled` — a run-global signal; re-raised, ending the run.
- `BudgetExceeded` — scoped: raised *by* the run's own budget it ends the
  run at the next safe point, but raised inside a delegated
  [agent-as-tool](multi-agent.md#agent-as-tool) sub-run it is a recoverable
  delegation failure and becomes an error result.

## Parallel execution and barriers

When the model requests several calls in one turn, they **execute
concurrently by default**. Order-sensitive tools opt out:

```python
@tool(parallel=False)
async def apply_migration(name: str) -> str:
    """Apply a database migration (never concurrently with other tools)."""
    return "applied"
```

`parallel=False` makes the call an **execution barrier**: every in-flight
call of the turn finishes first, the tool runs alone, then the remaining
calls proceed. A turn consisting only of barrier tools reproduces the
serial loop exactly.

The details that matter in practice:

- The built-in workspace mutators (`write_file`, `edit_file`, `shell`)
  default to `parallel=False`; read-only tools stay parallel.
- Preflight — budget checks, approval, argument validation — always runs
  serially in request order, so approval prompts and budget accounting are
  deterministic even while execution is concurrent.
- Results are checkpointed as they complete and appended to the transcript
  in **completion order**; everything downstream pairs calls to results by
  `call_id`, so ordering is cosmetic. A turn whose calls reuse an id (a
  provider quirk) runs serially, so its results pair as requested.
- Stream events of different calls interleave — correlate by `ev.call.id`
  ([Streaming](streaming.md#tools-and-approval)).
- `parallel=` controls *execution*. The request-side twin — whether the
  model may *emit* several calls per turn — is
  `ModelSettings.parallel_tool_calls` ([Providers](providers.md#modelsettings)).
- Every call, barrier or not, runs in a task of its own: a `ContextVar` a
  tool sets stays with that call, and `asyncio.current_task()` inside a tool
  is not the run's task.

## Reporting progress

A long call can say how far it has got while it runs.
`lovia.tools.progress_reporter()`, called in the tool's body, returns a
function bound to that call:

```python
from lovia.tools import progress_reporter

@tool
async def crawl(urls: list[str]) -> str:
    """Fetch every page."""
    report = progress_reporter()
    for i, url in enumerate(urls):
        report(f"fetching {url}", i, len(urls))
        ...
    return "done"
```

Each report becomes a [`ToolCallProgress`](streaming.md#tools-and-approval)
event that **replaces** the call's previous one: `message` is what to show
now (free text, several lines if need be — a whole tail of output, not a
delta), `progress` and `total` are optional counts. The web UI shows the last
line on the call's card — for a `shell` call, whose progress is its output,
the last five lines — and a [custom card](web-customizing.md) gets all of it.
Past two seconds, a running call's card also shows how long it has run.

- The function can go wherever the work is: another task, a thread (a sync
  tool runs in one), a library's callback. It never raises.
- Reports closer than a quarter second apart merge into the latest; delivery
  is best effort — one made just before the call returns may never be sent.
- `message` is held to 16,384 characters, keeping its tail.
- After the call has ended, and outside a call the run loop executes (a tool
  function called directly, a test), the function does nothing.
- Progress is never written to the transcript, the checkpoint or the session.

MCP tools report what their server sends as progress notifications
([MCP](mcp.md)).

## Retries and timeouts

```python
@tool(retries=2, timeout=10.0)
async def flaky_lookup(key: str) -> str:
    """Fetch from a service that sometimes blips."""
    ...
```

- `retries` — attempts after the first (default `0`); exponential backoff
  capped at 5s between attempts. `None` inherits the agent's
  `default_tool_retries`.
- `timeout` — per-attempt seconds; `None` inherits the agent's
  `default_tool_timeout` (default: no timeout).
- Cancellation, budget exhaustion, and invalid arguments are never retried —
  none of them can clear on their own.
- The workspace's mutating tools (`write_file`, `edit_file`, `shell`,
  `kill_process`) set `retries=0`, so `default_tool_retries` never re-runs
  them: a failed mutation may already have happened. Do the same for your own
  tools with side effects.

## Interrupted calls and `idempotent=`

A run can stop while a tool is running — a cancel, a server restart, a
crash. When the run is [resumed](sessions-and-checkpoints.md#what-resume-actually-does),
a call with no result is one of two kinds:

- **Never started** (queued behind a barrier, waiting on an approval): it
  runs as usual.
- **May have started**: it runs again only if its tool says that is safe.
  Otherwise its result says the run stopped before the tool returned and its
  outcome is unknown, and the model decides what to do — check, or call
  again.

```python
@tool(idempotent=True)
async def get_order(order_id: str) -> dict:
    """Look up an order."""
    ...
```

`idempotent=True` declares that calling the tool again with the same
arguments changes nothing more and returns something as useful — reads and
lookups. The default is `False`, so a tool that charges, sends, or posts is
never repeated behind your back. Built-in tools set it where it holds: the
readers (`read_file`, `list_files`, `grep_files`, `web_fetch`, `web_search`,
`now`, memory's `recall`, …), `ask_human`, `todo_write` and
`cancel_subagent` are idempotent; `shell`, `write_file`, `edit_file`,
`read_process_output`, `kill_process`, memory's `remember` / `forget` and
the other subagent tools are not. MCP tools take it from their `readOnlyHint` /
`idempotentHint` annotations ([MCP](mcp.md#how-mcp-tools-behave)).

A tool that raises `RunSuspended` asks to be called again: it is rerun on
resume whatever its flag, from the start.

## The result as the answer: `return_direct=`

Some results are the finished product: a contract clause, a query's table, a
specialist agent's answer. `return_direct=True` ends the run with the result
as is, instead of asking the model to restate it:

```python
@tool(return_direct=True)
def lookup_clause(n: int) -> str:
    """Return a contract clause verbatim. Its result is shown to the user as
    is; call this tool alone."""
    ...
```

The run ends this way only when the turn made **exactly one** call, to such a
tool, and its result is not an error. Two calls in one turn, a tool that
raises, invalid arguments or a denied approval all go back to the model as
usual. Then:

- `RunResult.output` is the result's text, verbatim (the empty string
  included), and `RunResult.direct` is `True`. `finish_reason` is that turn's
  (e.g. `"tool_calls"`).
- Output guardrails still judge it; a `Continue` hands the result and the
  feedback to the model for one more turn.
- The result stays in the history as a tool result, so the model sees it on
  the next run, once. `max_output_chars` caps it, and a session's
  `trim_tool_results()` may shorten it later.
- Text the model wrote beside the call stays in the transcript, not in the
  answer.
- It cannot be combined with structured output: a run with an `output_type`
  other than `str` and such a tool raises `UserError` at start.

`Agent.as_tool(return_direct=True)` makes a specialist's answer the run's
answer. Say in the docstring that the result is shown to the user as is and
should be called alone: the model then rarely pairs it with another call.

In `lovia web` the result reads as the reply: rendered as Markdown under the
folded steps, copied with the reply, and exported and summarized as the
assistant's answer. A result that is a [UI component](web-extensions.md#ui-components) or carries images
is shown by its open card instead.

## Output truncation

Rendered tool output is capped before it enters the transcript:
per-tool `@tool(max_output_chars=...)`, else the agent's
`max_tool_output_chars` (default **200,000 chars** — a tripwire for runaway
payloads, not a policy). Longer output is truncated head + tail with a
marker stating how much was cut, and the raw return value is dropped.

This is deliberately lossy — it bounds memory, checkpoint, and session cost
at the source. `recall_tool_result` sees the truncated version too; a tool
whose full output must survive should write it to the
[workspace](workspace.md) and return the path. (Distinct from
[context compaction](context.md), which is lossless and view-only.)

A tool that returns structured text (JSON, say) would be cut mid-structure.
`lovia.tools.output_limit()` gives the cap on the call now running (`None`
outside a tool call, or with no cap), so such a tool can check its room and
fail with an error the model can act on:

```python
from lovia import ToolError
from lovia.tools import output_limit

out = json.dumps(rows)
if (limit := output_limit()) is not None and len(out) > limit:
    raise ToolError(f"{len(out):,} chars; the cap is {limit:,}", hint="filter the rows")
```

The web UI's `ui_result` does this for its envelopes.

## Result renderers

The model receives a string. By default: strings pass through, everything
else is JSON-serialized (Pydantic models, dataclasses, enums, dates, paths
all handled). Override per tool or per agent:

```python
@tool(result_renderer=lambda rows, ctx: format_as_markdown_table(rows))
async def top_customers(n: int = 10) -> list[dict]: ...
```

Resolution order: the tool's `result_renderer`, else the agent's
`tool_result_renderer`, else the default. Renderers see **successful**
results only — the runner's `"Tool error: ..."` strings bypass them. The
raw, un-rendered value still reaches observers via
`ToolCallCompleted.result`.

### Returning images

A tool that returns content parts — one `ImagePart`, or a list mixing strings
and parts — hands them to the model as they are, with no renderer:

```python
from lovia import ImagePart, tool

@tool
async def screenshot(url: str) -> list:
    """Capture a page."""
    return ["The page as rendered:", ImagePart.from_path(await capture(url))]
```

Nothing more is needed: a model that takes no images
([`supports_vision`](providers.md#the-openai-provider)) gets a line of text
saying so in place of each one. `@tool(returns_images=True)` is an optional
extra for a tool a workspace or Plugin contributes: it is then not offered
to such a model at all, sparing it a call that can show it nothing. Tools in
`Agent(tools=...)` are always offered.

## Tool approval

Every Tool carries a `permission`: `"allow"` (the default) runs the call,
`"ask"` routes it through a human decision, `"deny"` refuses it. It can be a
constant, a `Verdict` (a decision plus the *reason*), or a predicate over the
parsed arguments and live Run Context. (For a rule over Tools you did not
write — a plugin's, an MCP server's — give the Agent a
[tool guardrail](guardrails.md#tool-guardrails): it is asked about every call,
and the stricter of it and the Tool's own `permission` stands.)

```python
from lovia import Agent, Runner, Verdict, events, tool


def refund_policy(args, ctx):
    cents = args["amount_cents"]
    if cents > 1_000_000:
        return Verdict("deny", "Refunds above 10,000 USD go through finance.")
    if cents > 5_000:
        return Verdict("ask", f"Refund of {cents / 100:.0f} USD exceeds the 50 USD limit.")
    return "allow"


@tool(permission=refund_policy)
async def refund(order_id: str, amount_cents: int) -> str:
    """Issue a refund."""
    return "refunded"


agent = Agent(name="support", model="<model>", tools=[refund])
handle = Runner.stream(agent, "Refund 60 USD for order A123.")

async for event in handle:
    if isinstance(event, events.ApprovalRequired):
        print(event.reason)  # "Refund of 60 USD exceeds the 50 USD limit."
        event.approve()  # or event.reject("use store credit instead")

result = await handle.result()
```

`@tool(permission="ask")` is the whole configuration for a tool that should
always ask. A predicate may be `async def` when its answer needs I/O (a
lookup, a remote check); the call waits for it. A predicate returns a
decision or a `Verdict` — never a `bool`
(its meaning is too easy to invert; a `bool` is treated as an invalid verdict
and the call is denied with a `ToolCallFailed` event).

A `deny` verdict never reaches a human: the model gets `Tool refund was
denied by policy: <reason>` and nothing runs. An `ask` verdict makes the
runner emit `ApprovalRequired` — carrying the verdict's `reason` (empty when
nothing stands out beyond "not pre-approved") and `scopes` (what an "always
allow" grant would cover — a chained shell command can need several, granted
together; empty when none should be offered) — and a decision is resolved in
this order:

1. The streaming consumer calls `event.approve()` or
   `event.reject(reason)`. The reason reaches the model as
   `Tool refund was not approved: <reason>`, so it can change course instead
   of retrying.
2. The Agent's `approval_handler(request, ctx)` — called with the pending
   `ApprovalRequired` — returns `True` / `"allow"`, `False` / `"deny"`,
   `Approval(False, reason)`, or `"ask"`: this handler makes no decision.
   It is called once per request — here, or earlier by a consumer that
   reviews with it (below).
3. If nobody decides, the call is denied. Approval always fails closed.

For a web endpoint, bot, or another task, use the Run Handle's out-of-band
channel:

```python
handle.approvals.approve(call_id)
handle.approvals.reject(call_id, reason="not today")
handle.approvals.suspend(call_id)  # answer later (below)
handle.approvals.release(decision=False)  # deny everything still pending
```

The bundled server exposes the same flow over SSE and
`POST /api/chat/approve`. Workspace `ask` verdicts and MCP tools configured
with `permission` also use this one channel.

A consumer that changes the permissions while a request waits (a serving
layer switching a conversation's mode) can ask for it to be judged again:
`await request.recheck()` runs the tool's own check with the call's
arguments and returns a fresh `Verdict` — `allow` or `deny` to settle with
`approve()` / `reject()`, `ask` if a person still has to decide.

A consumer with an approval flow of its own (a chat page, a bot, a command
line) can ask the Agent's `approval_handler` first, before it shows a person
anything: `await request.review()` returns `"allow"` (approve this one call)
or `"ask"` (go on with your own flow). It is advice only — it settles nothing,
so call `approve()` or ask as usual:

```python
async for event in handle:
    if isinstance(event, events.ApprovalRequired):
        if await event.review() == "allow":
            event.approve()
        else:
            await show_my_card(event)  # approve() / reject() / suspend()
```

The handler gets the run's own context and a copy of the request that has
no channel: calling `approve()`, `reject()` or `suspend()` on it raises.
Only an explicit yes is `"allow"` — `True`, `"allow"`, or an `Approval` that
approves; a denial, `"ask"`, an invalid answer, an error, or no handler at
all is `"ask"`. A reviewed request is not handed to the handler again: left
unresolved, it is denied. A reviewer should only judge — no side effects —
and set its own timeouts on anything it calls; `lovia web` waits 10 seconds
for an `async def` one before it shows the card anyway
([Approvals](web-ui.md#approvals)).

Remembering approvals ("always allow `git push` in this chat") is the
consumer's job, keyed by `request.scopes`; a programmatic version is a
five-line `approval_handler`:

```python
granted: set[str] = set()


def remember(request: events.ApprovalRequired, ctx) -> str:
    covered = request.scopes and set(request.scopes) <= granted
    return "allow" if covered else "ask"


agent = Agent(..., approval_handler=remember)
# when the user approves and ticks "always": granted.update(request.scopes)
```

Permission is judged in preflight, once per model request (never per retry),
and preserves request order. A predicate or handler that raises denies the
call. Non-streaming `Runner.run()` callers must configure an
`approval_handler`; otherwise `ask` calls are denied because no consumer can
answer the event. Decisions are not persisted, so a resumed pending call asks
again.

### Answering later

When nobody can answer now — a scheduled run, a bot waiting for a reply —
suspend the request instead of holding the run open: `event.suspend(reason)`,
`handle.approvals.suspend(call_id)`, or `request.suspend()` inside an
`approval_handler`. Calls already running finish and are saved, then the run
raises `RunSuspended` (its stream ends with `RunFailed`, as for a budget stop).
The suspended call keeps no result, so with a checkpointer the run is
`interrupted` and resuming the same `run_id` judges the call again. If it still
asks, answer it then (`ApprovalRequired` comes a second time for that call id:
a hook that records approvals counts it once):

```python
from lovia import Approval, CheckpointOptions, Runner, RunSuspended

answers: dict[str, Approval] = {}  # your store


def handler(request, ctx):
    if (answer := answers.pop(request.call.id, None)) is not None:
        return answer
    request.suspend("waiting for the user")


agent = agent.clone(approval_handler=handler)
checkpoint = CheckpointOptions(checkpointer, run_id)
try:
    result = await Runner.run(agent, text, checkpoint=checkpoint)
except RunSuspended as suspended:
    await ask_the_user(suspended.call)  # and end this turn of work

# later, when the user answers:
answers[call_id] = Approval(True)
result = await Runner.run(agent, text, checkpoint=checkpoint)  # resumes
```

The judgement is fresh on resume: a call whose permission has since become
`allow` runs without asking, one that became `deny` is refused.

A tool can put its own answer off the same way: `raise RunSuspended("waiting
for the CI")` stops the run at its call (not retried, no result written), and
a resume runs the tool again. `ask_human` does this through
`HumanChannel.suspend`. A sub-run's suspension (an agent-as-tool's approval)
stays that tool's error.

## Tool policies

!!! note "Experimental"

    `policies=` may change in any release.

For cross-cutting behavior around a *single attempt* — caching, redaction,
rate limiting, custom auth — compose policy callables instead of
wrapping functions by hand:

```python
async def cache_policy(invoke, args, ctx):
    key = ("search_docs", tuple(sorted(args.items())))
    if key in cache:
        return cache[key]
    result = await invoke(args, ctx)
    cache[key] = result
    return result


@tool(policies=[cache_policy])
async def search_docs(query: str) -> list[str]: ...
```

A policy receives `(invoke, args, ctx)` — the next callable in the chain,
the **raw** (not yet validated) arguments, and the run context. It may
mutate arguments, short-circuit, loop internally, or transform the result.
Policies compose in list order (first = outermost); framework retries and
the timeout wrap the *whole* chain, so each policy sees one attempt at a
time. Argument validation happens innermost, at the function boundary — a
policy that needs coerced values validates for itself.

For gating that needs a *human decision* rather than code, use the
[`permission` flow](#tool-approval).

## Building tools programmatically

`@tool` is a convenience over the `Tool` dataclass (`name`, `description`,
`parameters`, `invoke`, plus the policy fields above). Factories that close
over configuration return `Tool` values — the built-in
`web_search(impl)`, `web_fetch(impl)` and `ask_human(channel)` are
examples; a
[plugin](plugins.md) is the packaging for tools that come with prompt text
or lifecycle.

## Sharp edges

- **Tool names must be unique per agent** across every source — agent
  tools, plugins, workspace. A conflict raises `UserError` at run
  start (MCP servers prefix their tools for exactly this reason).
- **A cancelled sync tool finishes anyway.** Cancellation cannot interrupt
  a worker thread; the call's effects may still happen after the run ends.
  Prefer `async def` for anything long or side-effecting.
- **Policies see raw arguments.** Defaults are not applied and types are
  not coerced yet — treat `args` as untrusted model output at that layer.
- **The truncation cap is per rendered result, in characters.** 200k chars
  ≈ 50k tokens; if your tool can legitimately return more, raise the cap or
  persist the payload elsewhere — silent middle-loss is worse than either.

## See also

- [Built-in tools](built-in-tools.md) — HTTP, search, time
- [Streaming](streaming.md#tools-and-approval) — approval events
- [Plugins](plugins.md) — packaging tools with instructions and lifecycle
- Example: [`02_tools.py`](../../examples/02_tools.py)
