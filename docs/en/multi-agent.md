# Multi-agent

lovia provides Handoff, agent-as-tool, and Subagents without an orchestration
DSL.

## Choose by task

| Your task | Use | Target context | How the result returns |
| --- | --- | --- | --- |
| Let a specialist take over the conversation | Handoff | Full conversation history | The specialist continues in the same Run |
| Get a subtask result before the parent continues | Agent-as-tool | Delegated prompt only | As a Tool result |
| Run independent work in the background | Subagents | Delegated prompt only | Delivered later, or returned by an explicit wait |

## Handoff

```python
from lovia import Agent, Runner

billing = Agent(name="billing", instructions="Handle billing issues.", model="<model>")
support = Agent(name="support", instructions="Handle technical issues.", model="<model>")

triage = Agent(
    name="triage",
    instructions="Route the user to the right specialist.",
    model="<model>",
    handoffs=[billing, support],
)

result = await Runner.run(triage, "I was charged twice.")
print(result.final_agent.name)   # "billing"
```

Each entry in `handoffs` becomes a `transfer_to_<name>` tool (names are
slugified to fit provider grammars — ASCII, 64 chars, with a stable digest
suffix when needed). When the model calls one, the loop swaps the active
agent and continues.

**What the target sees.** The conversation follows the handoff: the new
agent gets the full prior context — history, tool calls and results
included — with exactly one change: the leading system prompt is re-rendered
as the target's own (its instructions, workspace, plugins,
structured-output contract). A run-level `extra_instructions` addendum is
re-applied to every agent a handoff reaches.

**What else changes.** The target agent's providers, tools, plugins, and
workspace are resolved fresh (plugins run their own `setup()`); a
`HandoffOccurred` event fires (dispatched to both agents' hooks). What does
*not* change: the run's spine — `max_turns`, budget, cancel token, mailbox,
session, checkpoint, and the *initial* agent's retry/context posture all
carry through.

### Customizing a handoff

Wrap the target in a `Handoff` for control over the tool:

```python
from lovia import Agent, Handoff

triage = Agent(
    name="triage",
    model="<model>",
    handoffs=[
        Handoff(
            target=billing,
            description="Billing: refunds, double charges, invoices, payment methods.",
            on_handoff=lambda args, ctx: audit_log(ctx.session_id, args.get("reason")),
        ),
        support,   # plain agents still work alongside
    ],
)
```

| Field | Default | Purpose |
| --- | --- | --- |
| `target` | required | the agent to transfer to |
| `name` | `transfer_to_<slug>` | override the tool name |
| `description` | generic transfer text | **the routing signal** — set it to the target's specialty whenever the parent must choose between similar agents |
| `on_handoff` | `None` | sync or async callback `(args, ctx)` fired when the handoff triggers; `args` carries the model's optional `reason` |

The default description is deliberately thin (just the agent name), so
`description` is the knob that makes routing reliable.

### Handoff semantics worth knowing

- **First handoff wins.** Handoff tools always execute as
  [barriers](tools.md#parallel-execution-and-barriers) — never concurrently
  with other calls — and a second handoff in the same turn is rejected
  *before* its `on_handoff` side effects fire.
- **The swap happens at turn end.** Remaining tool results of the turn are
  processed first; the next model call is the target's.
- **Resume survives handoffs.** A [checkpoint](sessions-and-checkpoints.md)
  records the *active* agent by name; resuming resolves it from the entry
  agent's handoff graph and continues as that agent.
- **Handoffs don't nest runs.** However deep a chain of transfers goes, it
  is still one run, one transcript, one budget.

## Agent-as-tool

Delegation instead of transfer — the sub-agent runs in its own loop, sees
only the prompt it was handed (never the parent's history), and its final
output comes back as the tool result:

```python
summarizer = Agent(
    name="summarizer",
    instructions="Summarize text in five bullets.",
    model="<model>",
)

manager = Agent(
    name="manager",
    instructions="Delegate summarization when useful.",
    model="<model>",
    tools=[summarizer.as_tool(description="Summarize a passage.")],
)
```

`agent.as_tool(*, name=None, description=None, max_turns=200, budget=None,
retry=None, context_policy=None)`:

- The tool is named `ask_<slug>` by default and takes one model-controlled
  argument: `input`, the delegated prompt. The execution-policy keywords are
  fixed by *you* and never exposed to the model — bound `max_turns`
  especially, since a delegated agent loops on its own.
- `budget` is copied per invocation, so its limits apply to each sub-run
  individually rather than accumulating across calls.
- The sub-run **inherits** the parent's `deps`, `cancel_token`
  (one cancel stops the whole tree), and tracer (spans join one trace); its
  token usage folds into the parent's `usage`.
- The sub-run gets its **own mailbox** — deliberately not the parent's,
  since mailbox drains are destructive and an injected message is addressed
  to one conversation.
- A sub-run that exhausts its own budget surfaces as a tool-error result the
  parent can react to — a recoverable delegation failure, not a run-ending
  one ([error semantics](tools.md#error-semantics)).

## Background subagents

The `Subagents` plugin is the asynchronous sibling of agent-as-tool:
`spawn_subagent` returns immediately with a task id, the child runs
concurrently on the event loop while the parent keeps working, and the
child's report re-enters the conversation later — as a user-side message at
a turn boundary, never as a late tool result:

```python
from lovia import Agent, Runner, Subagents

researcher = Agent(name="researcher", instructions="Research and report.",
                   model="<model>", tools=[...])

agent = Agent(
    name="assistant",
    model="<model>",
    plugins=[Subagents([researcher])],   # or Subagents(): clone the current
                                         # agent (minus plugins/handoffs)
)
result = await Runner.run(agent, "Research X and Y, then compare them.")
```

The model gets four tools and a per-turn status reminder:

- `spawn_subagent(prompt, agent=..., context=..., model=...)` — start a child on a
  self-contained prompt (the child sees nothing else). Declines beyond
  `max_concurrent`. With `allow_fork=True` the model can pass `context="fork"`
  instead, and with `models` set it can pick the child's model (below).
- `wait_subagents(ids=None, timeout_seconds=60)` — block until a targeted
  child finishes (or the timeout passes) and collect its report. A report
  whose automatic mailbox push has not been seen yet is *withdrawn* and
  returned directly, so nothing arrives twice.
- `send_to_subagent(id, message)` — steer a running child: the message is
  injected as a user message at its next turn start (a forgotten constraint,
  a scope change) without restarting it. A child that finishes or fails
  before reading it says so in its report, quoting the message. Each spawn gets its own
  [steering mailbox](cancellation.md#steering-a-live-run); a `run_child` override receives it as
  `ChildSpec.mailbox` and must hand it to however it runs the child, leaving
  what the child never read in it.
  Sent to a **finished** child, the message continues it: the same task id
  runs again with everything it did and read before, and a new report
  arrives as the first did (it counts toward `max_concurrent`). In-process,
  a child's conversation is kept for as long as the run that holds it; a
  `run_child` override gets the follow-up as `ChildSpec(continues=True)`
  with the task's `spawn_id` and the message as `prompt` — the web app
  goes on in the task's chat. A task an earlier run spawned is found by its
  child's `Agent.name` in the asking agent's catalog: give agents that hand
  off to each other children of distinct names.
- `cancel_subagent(id)` — cooperative stop, no report.

`Subagents(agents=(), deliver=None, max_concurrent=4, max_turns=None,
budget=None, max_result_chars=16_000, instructions=None, allow_fork=False,
models=())`:

- `instructions=None` adds built-in text for the lifecycle mode (below): it
  tells the model to delegate independent, substantial work, strands that
  can run side by side, and checks that need an independent view, and to do
  the work itself when a few tool calls or a known lookup will do, when the
  work is bound up with what it is editing, or when it needs the user — when
  in doubt, itself. What a brief holds (goal, what done looks like, what to
  leave alone, what the report must contain) is in the `prompt` parameter's
  description. `""` omits the text; any other string replaces it.
- With the built-in runner, children inherit the parent's `deps` and tracer,
  and their token usage folds into the parent's `usage` — like `as_tool`
  sub-runs. Each child gets its **own** cancel token (that is what
  `cancel_subagent` trips) and a fresh copy of `budget` per spawn. A
  `run_child` override decides the child's deps itself (below).
- `max_turns` and `budget` set the child's limits. Left `None`, they inherit:
  in-process that is the runner's default turn limit (`200`) and no budget;
  under the web server it is the server's `max_turns` and `budget`. A value
  you set wins in both, on every leg of a web task (a resume after an
  approval, a message in its chat). A `run_child` override gets them as
  `ChildSpec.max_turns` / `ChildSpec.budget`, `None` meaning its own default.
- **Lifecycle is keyed on `deliver`.** With the default (`deliver=None`,
  *bounded*), reports push into the run's mailbox and anything still running
  when the run ends is cancelled — children never outlive the run. The
  built-in instructions tell the model to `wait_subagents` or cancel before
  finishing, and an [output guardrail](guardrails.md#send-the-run-back) of the
  plugin's holds it to that: an answer given while a child still runs, or
  while a report it has not read is queued, is sent back (twice at most, and
  only while the run has a turn to spare; then it stands — a model that
  insists loses that work, as before). This covers a
  run that would complete; one that is suspended or interrupted still tears
  its children down. With a callback (*detached*), every report goes through it
  instead and children may outlive the run — that is the serving-layer mode
  ([web delivery](web-ui.md)). Its built-in instructions tell the model it
  may end its reply while children run — with nothing else to do, end it and
  say what it started — and to `wait_subagents` only when a later step of the
  same reply needs a result. A later run of the same session (`session_id`)
  through the same `Subagents` instance sees the children an earlier one
  spawned that are still running: the status
  reminder lists them, `send_to_subagent`, `cancel_subagent` and
  `wait_subagents` reach them, and `max_concurrent` counts them, per session.
  Detached children on the built-in runner keep
  using the parent's very `deps` object after the parent run has ended, so
  keep anything closed at run end (a database session, a request-scoped
  client) out of it, or build the child's deps in a `run_child` override.
- Children run headless: an approval request nobody resolves is **denied by
  default**, so give children approval-free toolsets for unattended work.
  (Under the web UI, children become observable task sessions where a human
  *can* answer approvals — see [web delivery](web-ui.md#background-subagents).)
- `Subagents()` with no catalog spawns a clone of the current agent with
  `plugins` and `handoffs` stripped — no recursive spawning, no shared
  plugin state; model, instructions, tools, and workspace carry over.
- `allow_fork=True` lets the model pick a second kind per spawn:
  `context="fork"` starts the current agent itself on the conversation as it
  stood before the spawning turn, then the prompt — for work that builds on
  what the conversation has established, or several branches from one
  point; `"fresh"` (the default) stays the blank child. A fork keeps the
  parent's tools, plugins, `extra_instructions` and context policy, so its
  first request can usually reuse the provider's prompt cache; a tool
  guardrail refuses it this plugin's four tools and every handoff, so a fork
  goes one level deep. It cannot be combined with `agent`. A fork still
  reads the whole conversation, so the `context` description tells the model
  to go fresh, with the background in its prompt, when a few paragraphs are
  enough.
- `models=["vendor:model", ...]` lets the model put a child on one of these
  models, per spawn: `spawn_subagent` takes `model`, an enum of the list
  (a value outside it spawns nothing and names the list). It goes with
  every kind — a fresh self-clone, a catalog `agent`, a fork — and the
  child is a clone on that model; a fork on another model is still the same
  agent under the same guardrail, but its first request reads the whole
  conversation at full price, which the parameter's description tells the
  model. Follow-ups stay on it, a task an earlier run spawned too (read back
  from its spawn call, while the model is still in the list). Left empty,
  there is no `model` parameter. A mapping of name → note
  (`models={"vendor:big": "slow, for hard reasoning", "vendor:small": "fast
  and cheap"}`) offers the same names, in its order, and lists each model
  with a note under the parameter's description, one line each (line breaks
  in a note fold to spaces; an empty note lists nothing). With a context policy that fixes
  `context_window`, list no model with a smaller window: a fork keeps the
  parent's policy.
- `run_child` (advanced) swaps *how* a child executes: an override receives a
  `ChildSpec` and returns the child's `RunResult` — this is the seam the web
  layer uses to route children through its run supervisor. Start the child on
  `user(spec.prompt, origin="agent")`: the parent model wrote the prompt, and
  a bare string is recorded as [the user's input](cancellation.md#who-produced-an-input). Pair it with
  `deliver`; on its own, bounded-mode teardown would orphan the children it
  cannot cancel. `ChildSpec.spawn_id` is unique everywhere (`id`, `t1`, is
  unique within one session: its numbering goes on through the session's
  runs) and stands in the `spawn_subagent` result, so a UI can lead from that
  call to the child it keeps. `ChildSpec` carries no deps on purpose: a child that may
  outlive its parent, or run in another process, needs its own. The override
  builds them, as the web layer does through
  [`create_app(run_deps=...)`](web-server.md#run-deps), whose trigger then
  has `source="subagent:<session>"` (`"subagent:<session>:fork"` for a fork,
  whose task chat opens on `ChildSpec.seed`). `ChildSpec.context` says whether the
  task is a fork, on every leg; a fork's first leg also carries
  `ChildSpec.seed` — the conversation (`entries`, to write as one session
  segment with `context_state` in its `meta`), `extra_instructions` and
  `context_policy` — which the override must hand to the child run. Setting
  `allow_fork=True` with an override is the promise that it does.
  `ChildSpec.model` is the model the spawn chose, on every leg (`None` for
  none); `spec.agent` already runs on it, and an override that keeps tasks
  of its own applies it its own way (the web app: as the task chat's model).

## Compose larger patterns

Larger patterns — chaining, routing, parallelization,
orchestrator-workers, evaluator loops — need no framework support: they are
plain Python around `Runner.run`. The
[`examples/workflows/`](../../examples/workflows/) directory implements each
of Anthropic's *Building effective agents* patterns in a page of code.

## Sharp edges

- **Handoff targets need discoverable descriptions.** Two specialists with
  default descriptions look nearly identical to the router; mis-routing is a
  prompt problem before it is a framework problem.
- **`output_type` follows the run, not the agent, when overridden.** A
  `Runner.run(..., output_type=...)` override binds every agent a handoff
  reaches; without it, each agent's own `output_type` applies — a triage →
  specialist chain with different output types changes contract mid-run.
- **Non-ASCII agent names produce digest tool names.** `transfer_to_agent_a1b2c3d4`
  routes fine but reads poorly in logs; set `Handoff(name=...)` /
  `as_tool(name=...)` for readable overrides.
- **Deep as-tool trees multiply cost quietly.** Usage folds upward, so read
  `result.usage` as the *tree total* — budget the root run accordingly.

## See also

- [Tools](tools.md) — both primitives are ordinary tools underneath
- [Sessions & checkpoints](sessions-and-checkpoints.md) — resume across handoffs
- Examples: [`07_handoff.py`](../../examples/07_handoff.py),
  [`08_agent_as_tool.py`](../../examples/08_agent_as_tool.py),
  [`30_subagents.py`](../../examples/30_subagents.py),
  [`workflows/`](../../examples/workflows/)
