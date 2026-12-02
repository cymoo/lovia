# Guardrails

Prompts are not a substitute for programmatic validation. Guardrails have a
veto: **input guardrails** check each user message before it enters the run,
**output guardrails** check the final result before it returns, and
[**tool guardrails**](#tool-guardrails) check every tool call before it runs.

```python
from lovia import Agent


async def no_email_addresses(message, ctx):
    if "@" in message.text:
        return "Email addresses are not allowed."


async def must_cite(output, ctx):
    if "source:" not in str(output).lower():
        return "Missing source citation."


agent = Agent(
    name="researcher",
    model="<model>",
    input_guardrails=[no_email_addresses],
    output_guardrails=[must_cite],
)
```

| The rule checks… | Put it in… |
| --- | --- |
| What a user (or anything else) sends the agent | Input guardrail |
| The final answer | Output guardrail |
| A call to a Tool you wrote | That Tool's own [`permission`](tools.md#tool-approval) |
| A call to any Tool — a plugin's, an MCP server's | [Tool guardrail](#tool-guardrails) |

## The contract

A guardrail is any callable, sync or async:

- **Input**: called as `fn(message, ctx)`, once for each user message about
  to enter the transcript — the run's opening input, and every message a
  [mailbox](cancellation.md#steering-a-live-run) delivers later. `message` is
  that one message: `message.text` is its text, `message.content` holds its
  parts (attachments), and `message.origin` says
  [who produced it](cancellation.md#who-produced-an-input). What was accepted
  before it is in `ctx.entries` / `ctx.messages`.
- **Output**: called as `fn(output, ctx)` with the run's final output —
  after parsing/validation, so with a typed
  [`output_type`](structured-output.md) you check the validated object, not
  raw text.

Reject either way:

- **return a reason** — a non-empty string, or `True` for a generic one.
  `None`, `False`, and `""` mean "pass";
- **raise `GuardrailTripped("reason")`**.

An output guardrail has a third answer: **return `Continue("feedback")`** —
not acceptable yet, and here is why. The run goes back to the model with
that feedback instead of ending ([below](#send-the-run-back)).

What a rejection does depends on what was rejected:

| Rejected | Outcome |
| --- | --- |
| A message of the opening input | The run ends before any model call: `Runner.run` raises `GuardrailTripped`, a stream closes with `RunFailed` carrying it. No checkpoint is written |
| A message from the mailbox | That message is dropped and the run goes on. The stream carries [`InputRejected`](streaming.md#model-output) with the message's token, origin and your reason — not its content. The model is not told |
| The final output | The run ends: `GuardrailTripped`, as for the opening input |

**A rejected input never reaches the model**, and is never written where a
later run would read it back: not the transcript, a Checkpoint or the Session.
That is the promise. Two things it does not cover: your reason is public (it
is in the error, the event and the log — quote the input in it only if you
mean to), and a sender's own UI may still show them what they sent.

A rejection is a boundary: nothing is retried. When the answer should be
worked on rather than refused, an output guardrail says `Continue` instead.

### Send the run back

```python
from lovia import Agent, Continue


async def tests_pass(output, ctx):
    failed = await run_tests(ctx.workspace)
    if failed:
        return Continue(f"{len(failed)} tests still fail:\n{failed.summary}")


agent = Agent(name="coder", model="<model>", output_guardrails=[tests_pass])
```

The model declared itself done; the check says it is not. `Continue` puts the
feedback into the transcript as a message of the runner's own
(`origin="runtime"` — your UI can tell it from what the user said), and the
run takes another turn. It is a real entry: a resume and the Session keep it.

- **A limit.** `Agent.output_continue_limit` (default `3`) rounds a run. An
  answer still sent back after that many aborts with `GuardrailTripped`;
  `0` allows none. The rounds also spend the run's `max_turns` and budget.
- **Only if it can.** `Continue("…", required=False)` asks while the run can
  go on, and lets the answer stand when it has no round or no turn left. For
  a check that would rather let an answer through than be what ends the run.
- **Several guardrails.** They run in order. A rejection ends the run at
  once, even after an earlier `Continue`; otherwise every `Continue` is
  folded into one message.
- **It gates completion, not display.** The answer's text has streamed to
  the consumer before any output guardrail sees it.
- **Use it where the caller cannot.** A loop around `Runner.run` does the
  same for a script. `Continue` is for an agent lovia runs for you — a
  subagent, an Agent-as-tool, a scheduled or web run — where there is no
  such loop to write. Built in: a [`Subagents`](multi-agent.md) agent is sent
  back when it tries to finish with children still running.

Both kinds receive the live `ctx`
([`RunContext`](concepts.md#runcontext-the-one-handle)), so checks can be
tenant-aware (`ctx.deps`), usage-aware (`ctx.usage`), or transcript-aware
(`ctx.entries`). Guardrails run in list order; the first violation wins.
[Plugins](plugins.md) may contribute guardrails too — they are asked along
with the agent's own, and the loop (never the plugin) owns the abort.

## Tool guardrails

A Tool's [`permission`](tools.md#tool-approval) says whether *that* Tool may
run. It is the right place for a Tool you wrote. It cannot say anything about
a Tool someone else wrote — a plugin's, or the sixty an MCP server brings. A
tool guardrail can: it is asked about every tool call of the run.

```python
from lovia import Agent, Verdict

WRITES = {"create_issue", "merge_pull_request", "delete_branch"}


def read_only(call, args, ctx):
    if call.name in WRITES:
        return Verdict("deny", "This chat is read-only.")


agent = Agent(name="triage", model="<model>", plugins=[github],
              tool_guardrails=[read_only])
```

- **Called as `fn(call, args, ctx)`**, sync or async: `call.name` and
  `call.id` name the call, `args` are its parsed arguments. Both are copies
  of the guardrail's own — changing them changes nothing.
- **It answers as a `permission` does**: `"deny"`, `"ask"`, or a
  [`Verdict`](tools.md#tool-approval) carrying a reason (and, for `ask`, the
  scopes a grant would cover). `None` is no opinion. Here a returned string
  is a decision, not a reason — `Verdict("deny", "why")` gives the reason.
- **It can only tighten.** The strictest answer stands, among the guardrails
  and the Tool's own `permission`. `"allow"` is no opinion: it does not let
  through a call the Tool itself asks about.
- **What follows is the Tool's usual path**: a `deny` is told to the model as
  an error result, with your reason, and the run goes on; an `ask` goes
  through the [approval](tools.md#tool-approval) flow.
- **Before approval, and before the Tool runs.** A call is judged once when
  the model asks for it — not again on a retry of the Tool.
- **A tool reached through another is judged as itself.** An MCP server
  loaded on demand is called through `call_mcp_tool`; the guardrail is asked
  about the tool that call names, with its arguments, once. Write the rule
  for the tool's name, however it is reached.

Three things to keep in mind:

- **A guardrail that breaks, denies** — one that raises, or returns
  something that is not a decision (a `bool` is not: `True` reads as
  "allowed" to some and "ask" to others).
- **It may be asked about one call more than once.** A resumed run judges a
  call it was suspended on again, and so does a serving layer that
  [rechecks](tools.md#tool-approval) a waiting approval after the user
  changes a setting. Calls made earlier in the same turn may still be
  running. Answer from the call and the state of the world; do not count
  calls or spend a quota inside one.
- **It decides, it does not rewrite** — not the arguments, and not the
  result. To change what a Tool you own receives or returns, use a
  [tool policy](tools.md#tool-policies).

## Recipes

**Check only what a person typed** — an input guardrail is asked about every
user-role message, whoever produced it: a subagent's report and a scheduled
instruction arrive the same way. Decide by origin:

```python
async def no_card_numbers(message, ctx):
    if message.origin == "user" and looks_like_a_card(message.text):
        return "Card numbers are not accepted here."
```

**Screen with a separate model** — a guardrail is async, so it can run its own
classifier:

```python
screen = Agent(name="screen", model="<model>", output_type=bool,
               instructions="Answer true if the request asks for legal advice.")

async def no_legal_advice(message, ctx):
    result = await screen.run(message.text)
    if result.output:
        return "We can't provide legal advice."
```

**Enforce output invariants** the schema can't express — citation presence,
banned phrases, max length:

```python
async def short_enough(output, ctx):
    if len(str(output)) > 2_000:
        return "Answer exceeds the 2,000-character limit."
```

**Work until a goal is met** — what a coding CLI calls `/goal`: each time the
model tries to finish, a small model judges the answer against a condition,
and sends the run back with what is missing:

```python
from pydantic import BaseModel

from lovia import Agent, Continue
from lovia.workspace import Workspace

GOAL = "Every test under tests/ passes, and the answer quotes the test output."


class Judged(BaseModel):
    met: bool
    missing: str


judge = Agent(name="judge", model="<small model>", output_type=Judged,
              instructions="Decide whether the answer shows the goal is met. "
                           "Count only evidence the answer itself quotes.")

async def goal_met(output, ctx):
    judged = (await judge.run(f"Goal: {GOAL}\n\nAnswer:\n{output}")).output
    if not judged.met:
        return Continue(f"The goal is not met yet: {judged.missing}",
                        required=False)


agent = Agent(name="coder", model="<model>", workspace=Workspace.local("."),
              output_guardrails=[goal_met], output_continue_limit=10)
```

The judge reads the answer and nothing else, so put the evidence you want in
the condition ("quotes the test output"). Where the condition can be checked
by running something, run it instead, as `tests_pass` does
[above](#send-the-run-back): a check beats a judgment. `required=False` lets
the last answer stand when the rounds run out, rather than failing the run;
raise `output_continue_limit` for a longer leash — `max_turns` and the budget
still bound it. The judge's calls are runs of their own: they spend outside
the coder's budget.

**Redact instead of reject?** Guardrails are pass/fail — they cannot rewrite
values. Redaction belongs where the data flows:
[tool policies](tools.md#tool-policies) for tool arguments/results, your own
pre-processing for input.

## Sharp edges

- **A guardrail that breaks, rejects.** If an input guardrail raises anything
  but `GuardrailTripped`, or returns something that is neither a reason nor
  `None`, the message is refused with a generic reason; the exception's own
  text is logged at debug level only, since it may quote the input. (A stop —
  `RunCancelled` — is not a rejection, and wins over a verdict that arrives
  after it.)
- **A guardrail may be asked twice.** A run started over under the same
  `run_id` checks its input again. Answer "is this acceptable now"; keep no
  count and spend no quota inside one.
- **History is not re-checked.** An input guardrail sees new messages only:
  not the system prompt, Session history, or assistant/tool messages you
  pass in yourself. Nor a resumed run's input — a snapshot exists only once
  its opening input has passed.
- **A queued message cannot veto work already waiting.** A resume first
  finishes the tool calls it was suspended on, then takes the mailbox. A
  message that came with the answer to an approval card is checked after
  that card's tool has run.
- **A subagent's report has other ways in.** `wait_subagents` hands a
  still-queued report back as a tool result, which no input guardrail sees.
- **Output guardrails don't run on
  [checkpoint replays](sessions-and-checkpoints.md#run_id-is-an-idempotency-key)**
  — they ran on the original completion; a replay returns the stored result
  as-is. A run *interrupted* while they were deciding is another matter: its
  answer was saved, and the resume puts that same answer to them again
  rather than asking the model for a new one. So an output guardrail, too,
  may see one answer twice.
- **An output guardrail that breaks, rejects** — anything it raises other
  than `GuardrailTripped`, and anything it returns outside its contract,
  ends the run with `GuardrailTripped`.
- **A guardrail that runs its own agent** (an LLM judge) is not counted in
  this run's usage, budget or timeout. Prefer a real signal — a test's exit
  code — and keep a judge for what only a model can tell.
- **Guardrail latency is run latency.** Input guardrails sit before the
  model call; an LLM-screening guardrail adds a full round-trip. Keep the
  fast checks first in the list.
- **Tool results and streamed text are out of scope.** No guardrail sees
  what a Tool returned, or the answer's text as it streams: wrap a Tool you
  own in a [tool policy](tools.md#tool-policies), and filter streamed text
  in your consumer.

## See also

- [Tool approval](tools.md#tool-approval) — per-call gating
- [Eval](eval.md) — the development-time twin of output guardrails
- Example: [`13_guardrails.py`](../../examples/13_guardrails.py)
