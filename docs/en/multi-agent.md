# Multi-agent

lovia provides agent-as-tool and Subagents without an orchestration DSL.
Choosing which agent answers a message is plain application code.

## Choose by task

| Your task | Use | Target context | How the result returns |
| --- | --- | --- | --- |
| Get a subtask result before the parent continues | Agent-as-tool | Delegated prompt only | As a Tool result |
| Run independent work in the background | Subagents | Delegated prompt, or the conversation (a fork) | Delivered later, or returned by an explicit wait |
| Send each message to the right specialist | [Routing in application code](#routing-in-application-code) | The whole conversation, from the Session | The specialist's run answers the message |

## Agent-as-tool

The sub-agent runs in its own loop, sees only the prompt it was handed
(never the parent's history), and its final output comes back as the tool
result:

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
                                         # agent (minus Subagents)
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
  returned directly, so nothing arrives twice. It also returns early when a
  child's message is queued for the run (below), leaving the message to be
  read as usual.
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
  child's `Agent.name` in the asking agent's catalog: give agents that take
  turns on one session children of distinct names.
- `cancel_subagent(id)` — cooperative stop, no report.

Children get one tool of their own: `send_to_parent(message)`. A running
child sends its parent a message before its report — when the parent must
know now (it is stuck and needs a decision, the plan changes, a finding the
parent needs now), or to answer the parent's progress check once. The tool's
description says to use it rarely; there is no rate cap. The message is
delivered the way a report is — pushed into the parent run's mailbox as
`[subagent t1: message] agent=… spawn=…` and the text, or handed to
`deliver` as a `SubagentMessage` — but it is no outcome: the task keeps
running and its final message is still its report. A fresh child has the
tool added; with `allow_fork=True` the plugin lists it for the parent too
(a fork's tool list must be its parent's), where a call answers that the run
has no parent agent. Without forks the parent has no extra tool.

`Subagents(agents=(), deliver=None, max_concurrent=4, max_turns=None,
budget=None, max_result_chars=16_000, instructions=None, allow_fork=False,
models=(), current_model=None)`:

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
  approval, a follow-up from its parent). A `run_child` override gets them as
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
  ([web delivery](web-ui.md)). The callback is called with a
  `SubagentReport` for each finished child and a `SubagentMessage` (`id`,
  `agent`, `session_id`, `text`) for each `send_to_parent`; route both to the
  parent's conversation by their `.text`, and raise when a message cannot be
  delivered: the child is told so, and can say it in its report. Its built-in instructions tell the model it
  may end its reply while children run — with nothing else to do, end it and
  say what it started — and to `wait_subagents` only when a later step of the
  same reply needs a result; to check on a running child, `send_to_subagent`
  it and end the reply, the answer arriving as a message. A later run of the same session (`session_id`)
  through the same `Subagents` instance sees the children an earlier one
  spawned that are still running: the status
  reminder lists them, `send_to_subagent`, `cancel_subagent` and
  `wait_subagents` reach them, and `max_concurrent` counts them, per session;
  `running(session_id)` says how many are still executing.
  Detached children on the built-in runner keep
  using the parent's very `deps` object after the parent run has ended, so
  keep anything closed at run end (a database session, a request-scoped
  client) out of it, or build the child's deps in a `run_child` override.
- Children run headless: an approval request nobody resolves is **denied by
  default**, so give children approval-free toolsets for unattended work.
  (Under the web UI, children become observable task sessions where a human
  *can* answer approvals — see [web delivery](web-ui.md#background-subagents).)
- `Subagents()` with no catalog spawns a clone of the current agent without
  the `Subagents` plugin — no recursive spawning; model, instructions,
  tools, and its other plugins (workspace, MCP, skills, todos, ...) carry
  over. Each child run sets those plugins up for itself: an MCP server is
  connected once per child, and a workspace opens the child a session of
  its own — unless the agent holds a bound one (`.session()`), which parent
  and children share.
- `allow_fork=True` lets the model pick a second kind per spawn:
  `context="fork"` starts the current agent itself on the conversation as it
  stood before the spawning turn, then the prompt — for work that builds on
  what the conversation has established, or several branches from one
  point; `"fresh"` (the default) stays the blank child. A fork keeps the
  parent's tools, plugins, `extra_instructions` and context policy, so its
  first request can usually reuse the provider's prompt cache; a tool
  guardrail refuses it this plugin's four tools, so a fork goes one level
  deep. It cannot be combined with `agent`. A fork still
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
  in a note fold to spaces; an empty note lists nothing). `current_model`, a
  callable given the run's `RunContext`, names the one of them the run is on:
  its line is marked "(yours)", added for a model with no note. It is the only
  source — nothing is read from `Agent.model`; `lambda ctx: ctx.agent.model`
  fits an agent whose model is one of the names — and a call that raises or a
  name not on offer marks none. With a context policy that fixes
  `context_window`, list no model with a smaller window: a fork keeps the
  parent's policy.
- `run_child` (advanced; experimental: may change in any release) swaps *how*
  a child executes: an override receives a
  `ChildSpec` (in `lovia.plugins.subagents`) and returns the child's `RunResult` — this is the seam the web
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

## Routing in application code

To let a specialist take the conversation, pick it in your own code and run
it on the conversation's Session. A small classifier with a
[structured output](structured-output.md) makes the choice:

```python
from typing import Literal

from pydantic import BaseModel

from lovia import Agent, Runner


class Route(BaseModel):
    specialist: Literal["billing", "support"]


classifier = Agent(name="classifier", instructions="Pick the specialist for the message.",
                   model="<model>", output_type=Route)
specialists = {"billing": billing, "support": support}

choice = (await Runner.run(classifier, message)).output.specialist
result = await Runner.run(specialists[choice], message, session=session, session_id=chat_id)
```

The classifier sees only the message; the specialist sees the whole
conversation, because the [Session](sessions-and-checkpoints.md) holds it —
whichever agent answered the turns before. Each message is an ordinary run
of one agent, with that agent's instructions, tools, checkpoint and budget.
Instructions that are only needed some of the time belong in
[Skills](skills.md), which load them on demand.

## Compose larger patterns

Larger patterns — chaining, routing, parallelization,
orchestrator-workers, evaluator loops — need no framework support: they are
plain Python around `Runner.run`. The
[`examples/workflows/`](../../examples/workflows/) directory implements each
of Anthropic's *Building effective agents* patterns in a page of code.

## Handoffs were removed

Handoffs — a tool call that swapped the active agent mid-run — were removed
in 0.9.348: `Agent.handoffs`, `Handoff`, the `HandoffOccurred` event,
`RunResult.final_agent` and the `lovia.handoff` module are gone
(`agent_as_tool` now lives in `lovia.agent_tool`; `Agent.as_tool` is
unchanged). Use [routing in application code](#routing-in-application-code)
when a specialist should take the conversation, agent-as-tool or Subagents
when it should do a piece of work and report back, and [Skills](skills.md)
when only the instructions differ.

## Sharp edges

- **Delegated agents need discoverable descriptions.** Two `as_tool`
  specialists with default descriptions look nearly identical to the parent;
  set `description=` to each one's specialty.
- **Non-ASCII agent names produce digest tool names.** `ask_agent_a1b2c3d4`
  works fine but reads poorly in logs; set `as_tool(name=...)` for a
  readable override.
- **Deep as-tool trees multiply cost quietly.** Usage folds upward, so read
  `result.usage` as the *tree total* — budget the root run accordingly.

## See also

- [Tools](tools.md) — agent-as-tool and the Subagents tools are ordinary tools underneath
- [Sessions & checkpoints](sessions-and-checkpoints.md) — the conversation routed runs share
- Examples: [`07_routing.py`](../../examples/07_routing.py),
  [`08_agent_as_tool.py`](../../examples/08_agent_as_tool.py),
  [`30_subagents.py`](../../examples/30_subagents.py),
  [`workflows/`](../../examples/workflows/)
