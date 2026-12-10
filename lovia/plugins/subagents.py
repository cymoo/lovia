"""Subagents plugin: background sub-agents that run while the parent keeps working.

The second piece of the multi-agent toolkit — **agent-as-tool** delegates and
*waits*, ``Subagents`` delegates *without* waiting: ``spawn_subagent`` returns immediately and the child runs
concurrently on the event loop while the parent continues its own turns.

Results re-enter the conversation through existing seams only — never as a
late tool result (which would break call/result pairing):

* completion pushes a rendered report into ``ctx.mailbox``, so it arrives as
  a normal user-side message at the next turn boundary;
* ``wait_subagents`` lets the model block for pending results — a report whose
  mailbox push has not been drained yet is *withdrawn* (:meth:`Mailbox.remove`)
  and returned as the tool result instead, so nothing is delivered twice;
* ``cancel_subagent`` stops one child cooperatively;
* a running child's ``send_to_parent`` reaches the parent the way its
  report will, as a message, before it: the task is not over for it.

Two lifecycle modes, keyed on :attr:`Subagents.deliver`:

* **bounded** (``deliver=None``, the default) — children never outlive the
  run: whatever is still running when the run ends (success, cancel, failure)
  is cancelled in ``aclose``. Delivery is the run's own mailbox. This is the
  standalone-library mode; the instructions tell the model to wait or cancel
  before finishing.
* **detached** (``deliver=fn``) — children may outlive the run; every report
  goes through the callback instead of the mailbox (a serving layer routes it
  to the conversation, e.g. the web app's inject-or-start). Task references
  are held on the plugin *object* so detached work survives run teardown,
  and so are the children still running, per session: a later run of the
  conversation lists, steers, cancels and counts them like its own.

Children run headless: an approval request nobody resolves is denied by the
runner's default, so the run cannot hang — give children approval-free
toolsets for unattended work. (A ``run_child`` may put the request before a
person instead: the web app shows a task's in the chat that spawned it.) Child spans join the parent's trace and child
token usage folds into the parent's :class:`~lovia.messages.Usage`, exactly
like ``agent_as_tool`` sub-runs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Awaitable,
    Callable,
    Literal,
    Mapping,
    Sequence,
)

from .. import events
from ..approvals import Verdict
from ..exceptions import RunCancelled, UserError
from ..guardrails import Continue
from ..hooks import AgentHooks
from ..messages import ToolCall, user
from ..reliability import DEFAULT_MAX_TURNS, CancelToken, RunBudget
from ..run_context import ForkSeed, RunContext
from ..session import STATE_META_KEY
from ..steering import Mailbox
from ..tools import Tool, tool
from ..tools.fence import disarm
from ..transcript import (
    InputEntry,
    ToolCallEntry,
    ToolResultEntry,
    TranscriptEntry,
)
from ..types import JsonObject
from .base import PluginInstance, ViewInjector

if TYPE_CHECKING:
    from ..agent import Agent
    from ..runtime.result import RunResult
    from ..stores.session import InMemorySession

log = logging.getLogger(__name__)

_MAX_WAIT_SECONDS = 600
# How often blocked waits re-check the parent's cancel token (a plain flag,
# not awaitable), so a user cancel is honoured promptly mid-wait.
_POLL_SECONDS = 0.5


@dataclass
class SubagentReport:
    """One finished subagent, as delivered to a :data:`DeliverFn`."""

    id: str
    """Task id (``t1``, ``t2``, …): what the model names the task by.
    Numbered on through a session's runs, so one id is one task there."""

    agent: str
    """The child's ``Agent.name``."""

    prompt: str
    """The prompt the child was spawned with."""

    session_id: str | None
    """The parent run's session, captured at spawn — where the report belongs."""

    result: "RunResult | None"
    """The child's result, or ``None`` when it failed."""

    error: BaseException | None
    """The failure, or ``None`` on success."""

    text: str
    """The rendered report message (the same form the mailbox path pushes)."""


@dataclass
class SubagentMessage:
    """What a running subagent sent with ``send_to_parent``, as delivered to
    a :data:`DeliverFn`. Not its report: the task is still running."""

    id: str
    """Task id (``t1``, ``t2``, …), as in :class:`SubagentReport`."""

    agent: str
    """The child's ``Agent.name``."""

    session_id: str | None
    """The parent run's session, captured at spawn — where the message belongs."""

    text: str
    """The rendered message (the same form the mailbox path pushes): a
    ``[subagent t1: message]`` head, then what the child wrote."""


DeliverFn = Callable[[SubagentReport | SubagentMessage], Awaitable[None]]
"""Detached delivery: called with each finished subagent's
:class:`SubagentReport`, and with each :class:`SubagentMessage` a running one
sends its parent. Route both to the parent's conversation; ``.text`` is the
message to put there. Raise when a message cannot be delivered: the child
is told so, and can say it in its report instead."""


@dataclass
class ChildSpec:
    """One spawn request, as handed to a :data:`RunChildFn` override.

    It carries no deps on purpose. A child that may outlive its parent run, or
    run in another process, needs deps of its own, so the override builds them.
    ``lovia.web`` does so with its ``run_deps`` hook.
    """

    id: str
    """Task id (``t1``, ``t2``, …): what the model names the task by.
    Numbered on through a session's runs, so one id is one task there."""

    spawn_id: str
    """Unique id of this spawn, across runs: what the ``spawn_subagent``
    result names it by, so whoever keeps the child can be found from there."""

    agent: "Agent[Any]"
    """The child agent to run."""

    prompt: str
    """The self-contained prompt the child was spawned with (a fork's, under
    a fixed head saying what the child is). The parent model wrote it: hand
    it on as ``user(spec.prompt, origin="agent")``, since a bare string is
    recorded as the user's input."""

    token: CancelToken
    """The child's cancel signal — ``cancel_subagent`` trips it, and (in
    bounded mode) so does run teardown. An override must honor it: stop the
    child it started when the token cancels, and raise
    :class:`~lovia.exceptions.RunCancelled` for a cancelled outcome so no
    report is delivered."""

    parent_session_id: str | None
    """The spawning run's session, when it has one."""

    max_turns: int | None
    """The plugin's ``max_turns``: the child run's turn bound, or ``None``
    for the override's own default (``lovia.web``: the server's limit)."""

    budget: RunBudget | None
    """A fresh per-spawn copy of the plugin's budget, or ``None`` for the
    override's own default (``lovia.web``: the server's budget)."""

    mailbox: Mailbox
    """The child's inbound steering channel — ``send_to_subagent`` pushes
    into it and the child drains it at each turn start. An override must
    hand it to however it runs the child (``Runner.run(mailbox=...)`` or its
    serving-layer equivalent), or sends silently never arrive. What the child
    ends without reading must stay in it: the report names it."""

    continues: bool = False
    """``True``: not a new child, but the finished task ``spawn_id`` names,
    given a follow-up by ``send_to_subagent``. ``prompt`` is the parent's new
    message: run it with the context that task already has (``lovia.web``:
    another run in its task chat). An override that cannot should raise; the
    parent is told the follow-up failed."""

    context: Literal["fresh", "fork"] = "fresh"
    """What the task was spawned as, on every leg of it: ``"fresh"``, a child
    that sees only its prompt, or ``"fork"`` (:attr:`Subagents.allow_fork`), the
    spawning agent itself going on from the parent's conversation."""

    seed: ForkSeed | None = None
    """A fork's first leg only: the conversation it goes on from. Run the
    child on a session holding ``seed.entries`` as one segment, with
    ``seed.context_state`` in that segment's ``meta`` under
    :data:`lovia.session.STATE_META_KEY`, and pass the run
    ``seed.extra_instructions`` and ``seed.context_policy``: an override has
    no other way to them. ``prompt`` then already says what the child is."""

    model: str | None = None
    """The model the task was spawned on, one of :attr:`Subagents.models`,
    on every leg of it; ``None`` when none was chosen. ``agent`` already
    carries it (``clone(model=...)``). An override applies it its own way
    (``lovia.web``: as the task chat's model, by profile id, which every
    leg and resume of the task reads)."""


RunChildFn = Callable[[ChildSpec], Awaitable["RunResult"]]


# --------------------------------------------------------------------------- #
# run-scoped state
# --------------------------------------------------------------------------- #


@dataclass
class _Record:
    id: str
    spawn_id: str
    agent_name: str
    prompt: str
    token: CancelToken
    mailbox: Mailbox
    started: float  # time.monotonic() at spawn
    task: asyncio.Task[None] | None = None
    result: "RunResult | None" = None
    error: BaseException | None = None
    text: str = ""
    mailbox_token: str | None = None
    # Stopped executing. Its report may still be on the way (``done``: the
    # task, delivery included, is over).
    ended: bool = False
    collected: bool = False  # returned (or announced) via wait_subagents
    refused: bool = False  # an input guardrail dropped the report
    child: "Agent[Any] | None" = None  # what runs it; a follow-up runs it again
    follow_up: str | None = None  # the parent's message this leg answers
    # What the parent sent that it ended before reading: its report says so.
    unread: list[str] = field(default_factory=list)
    # Its conversation so far, run in-process: a follow-up goes on from it.
    session: "InMemorySession | None" = None
    fork: bool = False  # spawned with context="fork"
    seed: ForkSeed | None = None  # a fork's, from its spawn
    model: str | None = None  # spawned with model=

    @property
    def done(self) -> bool:
        return self.task is not None and self.task.done()

    @property
    def cancelled(self) -> bool:
        return isinstance(self.error, RunCancelled) or (
            self.task is not None and self.task.cancelled()
        )

    def elapsed(self) -> int:
        return int(time.monotonic() - self.started)


# How often a bounded run's answer is sent back while children are unfinished.
# Below an agent's default ``output_continue_limit``, which it shares.
_SEND_BACKS = 2
_SPAWN = "spawn_subagent"


def leg_started(raw: object) -> dict[str, str] | None:
    """What a tool result's ``raw`` says of the task leg its call started:
    ``{"id", "agent", "spawn", "kind"}``, ``kind`` being ``"started"``
    (spawn_subagent) or ``"continued"`` (send_to_subagent to a finished
    task). ``None`` for any other result.

    A task's identity lives here, in :attr:`ToolResultEntry.raw`, never in
    the sentence the model reads: a later run finds the ids this conversation
    issued by it, and ``lovia.web`` the task behind a card. A session trim
    that cuts the result itself (``keep_chars`` below its ~130 characters)
    drops ``raw`` and the task's identity with it.
    """
    leg = raw.get("subagent") if isinstance(raw, dict) else None
    if not isinstance(leg, dict):
        return None
    if not all(isinstance(leg.get(k), str) for k in ("id", "agent", "spawn", "kind")):
        return None
    return leg


def _leg(rec: "_Record", kind: Literal["started", "continued"]) -> JsonObject:
    """The structured result of a call that started a leg of ``rec``."""
    return {
        "subagent": {
            "id": rec.id,
            "agent": rec.agent_name,
            "spawn": rec.spawn_id,
            "kind": kind,
        }
    }


def _render_leg(value: object, ctx: RunContext[Any]) -> str:
    """What the model reads for a spawn or send result: the sentence for a
    leg that started, the text itself for everything else."""
    leg = leg_started(value)
    if leg is None:
        return str(value)
    if leg["kind"] == "continued":
        return (
            f"Subagent {leg['id']} continues with your message, in the "
            "context of its earlier work; its new report will arrive as a "
            "message when it finishes."
        )
    return (
        f"Subagent {leg['id']} ({leg['agent']}) started in the background; "
        "its report will arrive as a message when it finishes."
    )


def _spawn_results(
    entries: Sequence[TranscriptEntry],
) -> list[tuple[ToolCallEntry, dict[str, str]]]:
    """Each spawn_subagent call that started a task, with what its result
    records of it. Results pair with calls of their id in order: some
    providers reuse call ids, across turns and even within one."""
    called: dict[str, list[ToolCallEntry]] = {}
    results: list[tuple[ToolCallEntry, dict[str, str]]] = []
    for e in entries:
        if isinstance(e, ToolCallEntry):
            called.setdefault(e.call_id, []).append(e)
        elif isinstance(e, ToolResultEntry) and called.get(e.call_id):
            call = called[e.call_id].pop(0)
            leg = leg_started(e.raw)
            if call.name == _SPAWN and leg is not None and leg["kind"] == "started":
                results.append((call, leg))
    return results


def _number(id: str) -> int:
    return int(id[1:]) if id[1:].isdigit() else 0


def _last_issued(entries: Sequence[TranscriptEntry]) -> int:
    """The highest task number a spawn in ``entries`` was given; 0 for none."""
    return max((_number(leg["id"]) for _, leg in _spawn_results(entries)), default=0)


def _issued(entries: Sequence[TranscriptEntry]) -> list[str]:
    """The ids of the tasks spawns in ``entries`` started, in order."""
    return [leg["id"] for _, leg in _spawn_results(entries)]


def _known(seen: Sequence[_Record], entries: Sequence[TranscriptEntry]) -> str:
    """Every task id a run can name: those it holds and those the
    conversation spawned."""
    ids = {r.id for r in seen} | set(_issued(entries))
    return ", ".join(sorted(ids, key=_number)) or "none"


def _spawned(
    entries: Sequence[TranscriptEntry], id: str
) -> tuple[str, str, str] | None:
    """The agent name, spawn id and prompt task ``id`` was started with,
    going by its spawn call and result in ``entries``."""
    for call, leg in _spawn_results(entries):
        if leg["id"] == id:
            try:
                prompt = str(json.loads(call.arguments or "{}").get("prompt") or "")
            except (ValueError, AttributeError):
                prompt = ""
            return leg["agent"], leg["spawn"], prompt
    return None


def _spawn_args(entries: Sequence[TranscriptEntry], spawn_id: str) -> dict[str, Any]:
    """What spawn ``spawn_id`` in ``entries`` was called with: the only
    record of what a task an earlier run spawned was (a fork, its model)."""
    for call, leg in _spawn_results(entries):
        if leg["spawn"] == spawn_id:
            try:
                args = json.loads(call.arguments or "{}")
            except ValueError:
                return {}
            return args if isinstance(args, dict) else {}
    return {}


_OWN_TOOLS = frozenset(
    {_SPAWN, "wait_subagents", "send_to_subagent", "cancel_subagent"}
)

# What a fork is told it is, above its task: facts, and when to message.
_FORK_HEAD = (
    "The conversation above is context you share with the agent that started "
    "you. It carries on separately: it sees none of your work, only your "
    "final message, which is your report, and what you send it with "
    "send_to_parent. Send rarely: only when it must know before your report "
    "(you are stuck and need its decision, the plan changes, or it needs a "
    "finding now), or once to answer its progress check; if you are about to "
    "finish, say it in your report instead. You cannot start or "
    "manage subagents.\n\nYour task:\n"
)


def _message(rec: _Record) -> str:
    """What this leg of ``rec`` is given: the parent's follow-up, else its task."""
    if rec.follow_up:
        return rec.follow_up
    return _FORK_HEAD + rec.prompt if rec.fork else rec.prompt


def _forked(agent: "Agent[Any]") -> "Agent[Any]":
    """``agent`` as its fork runs: the same agent, tools and all, with a tool
    guardrail refusing this plugin's tools. Refused, not removed: a fork's
    tool list must stay the parent's (prompt cache)."""

    def fork_limits(
        call: ToolCall, args: dict[str, Any], ctx: RunContext[Any]
    ) -> Verdict | None:
        if call.name in _OWN_TOOLS:
            return Verdict("deny", "a fork cannot start or manage subagents")
        return None

    return agent.clone(tool_guardrails=[*agent.tool_guardrails, fork_limits])


# Where each running child's send_to_parent goes, by the id of its mailbox:
# the one thing a task leg's run carries wherever it runs (in-process, or a
# serving layer's run, the agent swapped and resumed after a suspension), and
# only that leg's. Set while the leg runs (``_drive``), which keeps the
# mailbox, and so its id, alive.
_PARENTS: dict[int, Callable[[str], Awaitable[str]]] = {}
_TO_PARENT = "send_to_parent"
# How a message opens (``_sender``): wait_subagents finds one queued by it,
# and the web chat draws it as a card (web/static/js/chat/subagent-report.js).
_MESSAGE = re.compile(r"\[subagent (t\d+): message\] ")


@tool(
    name=_TO_PARENT,
    description=(
        "Send a message to your parent agent, the one that started you, while "
        "you keep working; it is delivered to it as a message. Use it rarely: "
        "only when your parent must know before your report — you are stuck "
        "and need its decision, the plan changes, or it needs a finding now — "
        "and once to answer a progress check from your parent. Do not send "
        "routine progress, and don't send what you are about to finish with: "
        "put it in your final message, which is still your report. A run no "
        "agent started has no parent to send to."
    ),
)
async def _send_to_parent(
    ctx: RunContext[Any],
    message: Annotated[str, "The message, standalone: what your parent needs."],
) -> str:
    body = message.strip()
    if not body:
        return "Nothing sent: the message was empty."
    send = _PARENTS.get(id(ctx.mailbox))
    if send is None:
        return "This run has no parent agent: nothing sent."
    return await send(body)


def _with_parent_tool(agent: "Agent[Any]") -> "Agent[Any]":
    """``agent`` as a fresh child runs: with ``send_to_parent``, unless it
    has one already (its own, or from a Subagents plugin that forks)."""
    if any(t.name == _TO_PARENT for t in agent.tools) or any(
        isinstance(p, Subagents) and p.allow_fork for p in agent.plugins
    ):
        return agent
    return agent.clone(tools=[*agent.tools, _send_to_parent])


def _messages_from(mailbox: Mailbox) -> list[str]:
    """The tasks whose messages are queued unread in ``mailbox``, in order."""
    ids: list[str] = []
    for item in mailbox.pending():
        if item.origin != "subagent" or not isinstance(item.content, str):
            continue
        if (m := _MESSAGE.match(item.content)) and m[1] not in ids:
            ids.append(m[1])
    return ids


class _Registry:
    """Per-run spawn table, built fresh in ``setup``.

    ``records`` holds what this run has seen: its outcomes stay here for
    ``wait_subagents``. ``running`` holds the children still executing. In
    detached mode it is the plugin's dict for the session, shared by every
    run of that conversation, so a later run sees, steers, cancels and counts children an earlier one spawned.
    """

    def __init__(
        self,
        shared: dict[str, dict[str, _Record]] | None = None,
        key: str | None = None,
    ) -> None:
        self.records: dict[str, _Record] = {}
        # Looked up by key on every use, never held: an entry exists only
        # while the conversation has a child running.
        self._shared = shared if shared is not None and key is not None else None
        self._key = key or ""
        self._own: dict[str, _Record] = {}
        self._seq = 0

    @property
    def running(self) -> dict[str, _Record]:
        if self._shared is None:
            return self._own
        return self._shared.get(self._key, {})

    def remover(self, id: str) -> Callable[[], None]:
        """What takes child ``id`` off the running table once it stops
        executing. It holds the table, not this registry: a detached child
        outliving the run must not keep the run's outcomes alive."""
        shared, key, own = self._shared, self._key, self._own

        def remove() -> None:
            if shared is None:
                own.pop(id, None)
                return
            running = shared.get(key)
            if running is not None:
                running.pop(id, None)
                if not running:
                    del shared[key]

        return remove

    def next_id(self, entries: Sequence[TranscriptEntry]) -> str:
        """The next task id. Numbering goes on from the transcript's last
        one, so an id names one task for as long as the conversation lasts:
        a session's later runs and a resumed run's fresh registry never give
        out a ``t1`` the transcript already has.
        The count kept here covers spawns whose results are not in it yet
        (several in one turn), and so do the ones this run knows of that
        another run of the conversation spawned (running, or since ended)."""
        known = [*self.running, *self.records]
        shared = max((int(i[1:]) for i in known if i[1:].isdigit()), default=0)
        self._seq = max(self._seq, _last_issued(entries), shared) + 1
        return f"t{self._seq}"

    def add(self, rec: _Record) -> None:
        self.records[rec.id] = rec
        if self._shared is None:
            self._own[rec.id] = rec
        else:
            self._shared.setdefault(self._key, {})[rec.id] = rec

    def find(self, id: str) -> _Record | None:
        """The task named ``id``: one this run has seen, or one still running
        that another run spawned (from here on, this run's too)."""
        # The running one first: a record this run kept may be an earlier leg
        # of a task another agent of the conversation has since continued.
        if (rec := self.running.get(id)) is not None:
            self.records[id] = rec
            return rec
        return self.records.get(id)

    def seen(self) -> list[_Record]:
        """Every task this run can name: its own and the running ones."""
        self.live()
        return list(self.records.values())

    def live(self) -> list[_Record]:
        """The children running now. Each becomes one this run has seen: a
        model told of it (the status reminder) can still ask for its
        outcome once it has finished."""
        live = list(self.running.values())
        for rec in live:
            self.records[rec.id] = rec  # over a kept earlier leg, as in find
        return live


# --------------------------------------------------------------------------- #
# rendering
# --------------------------------------------------------------------------- #


def _stringify(output: Any) -> str:
    if output is None:
        return ""
    return output if isinstance(output, str) else repr(output)


def _truncate(s: str, limit: int | None) -> str:
    if limit is None or len(s) <= limit:
        return s
    head = max(limit * 2 // 3, 1)
    tail = max(limit - head, 1)
    dropped = len(s) - head - tail
    return f"{s[:head]}\n… [{dropped} chars truncated] …\n{s[-tail:]}"


_UNREAD_CHARS = 300  # each unread message, as the report quotes it


def _render(rec: _Record, *, max_chars: int | None) -> str:
    # The web chat recognises this exact head to draw the report as a card
    # (web/static/js/chat/subagent-report.js); tests/web pins the two together.
    # The body is the child's words, arriving as a message of their own:
    # disarmed of what could pass for the framework's framing.
    tag = f"agent={rec.agent_name} elapsed={rec.elapsed()}s"
    if rec.error is None:
        body = _truncate(
            _stringify(rec.result.output if rec.result is not None else None),
            max_chars,
        )
        text = f"[subagent {rec.id}: done] {tag}\n{disarm(body)}"
    else:
        reason = f"{rec.error.__class__.__name__}: {rec.error}"
        text = f"[subagent {rec.id}: failed] {tag}\n{disarm(reason)}"
    if rec.unread:
        quoted = "\n".join(
            f"- {json.dumps(_truncate(m, _UNREAD_CHARS), ensure_ascii=False)}"
            for m in rec.unread
        )
        text += (
            f"\n\nIt ended before reading {len(rec.unread)} message(s) you "
            f"sent it:\n{quoted}\nsend_to_subagent again for an answer."
        )
    return text


def _running_summary(records: Sequence[_Record]) -> str:
    parts = []
    for r in records:
        state = " (stopping)" if r.token.is_cancelled else ""
        parts.append(f"{r.id} {r.agent_name} ({r.elapsed()}s){state}")
    return ", ".join(parts)


# --------------------------------------------------------------------------- #
# instructions
# --------------------------------------------------------------------------- #

# When to delegate, and the run's facts. How to write a brief lives in the
# spawn tool's ``prompt`` description; what a fork costs, in ``context``'s.
_INSTRUCTIONS_COMMON = (
    "## Background subagents\n"
    "`spawn_subagent` starts a subagent in the background; its report "
    "arrives as a `[subagent …]` message. Delegate work that is independent "
    "and substantial, strands that can run side by side, a check that needs "
    "an independent view, or work for another agent or model on offer. Do "
    "it yourself for what a few tool calls finish, a lookup whose place you "
    "know, a check you can run, work bound up with your edits, or anything "
    "that needs back-and-forth with the user. When in doubt, do it yourself. "
    "A subagent's tool calls that need approval may be refused or left "
    "waiting, so prefer work it can do without approval."
)

_INSTRUCTIONS_BOUNDED = (
    _INSTRUCTIONS_COMMON
    + "\nIMPORTANT: never finish your reply while subagents are still "
    "running — `wait_subagents` for them or cancel them first; work you "
    "have not collected is lost when you finish."
)

_INSTRUCTIONS_DETACHED = (
    _INSTRUCTIONS_COMMON
    + "\nEach report is delivered to you as a message on its own, so you may "
    "end your reply while subagents run. With nothing else to do, end it, "
    "say what you started, and take each report up when it arrives. Call "
    "`wait_subagents` only when a later step of this reply needs a result. "
    "To check on a running subagent, `send_to_subagent` it and end your "
    "reply; its answer arrives as a message. Answer a subagent's message only "
    "when it asks for something."
)

# Detached mode: the report comes without a wait, so the tool results that
# would otherwise invite one say so instead.
_COMES_ON_ITS_OWN = (
    "Each report is delivered to you as a message on its own: go on with "
    "other work or end your reply"
)


def _at_capacity(live: list[_Record], then: str, *, detached: bool) -> str:
    """The refusal at ``max_concurrent``; ``then`` is what to do again."""
    if detached and all(r.token.is_cancelled for r in live):
        # A cancelled child sends no report, so none would come to retry on.
        return (
            f"At the limit of {len(live)} running subagents "
            f"({_running_summary(live)}). A slot frees as soon as a stopping "
            f"one ends, with no report: {then} again shortly, or "
            "wait_subagents for it first."
        )
    if detached:
        return (
            f"At the limit of {len(live)} running subagents "
            f"({_running_summary(live)}). {_COMES_ON_ITS_OWN}, and {then} "
            "after one finishes, or cancel one now."
        )
    return (
        f"At capacity ({len(live)} subagents running: "
        f"{_running_summary(live)}). wait_subagents for one to "
        f"finish, or cancel one, then {then} again."
    )


# --------------------------------------------------------------------------- #
# plugin
# --------------------------------------------------------------------------- #


@dataclass
class Subagents:
    """Plugin: spawn background subagents that run while the parent keeps working.

    ``Subagents([researcher, coder])`` offers a catalog the model picks from
    by ``Agent.name``; bare ``Subagents()`` spawns a clone of the *current*
    agent without this plugin (no recursive spawning) — everything else
    (model, instructions, tools, hooks, guardrails, and its other plugins:
    workspace, MCP, skills, ...) carries over. Each child run sets those
    plugins up for itself, so a workspace opens the child a session of its
    own unless the agent holds a bound one (``LocalWorkspace.session()``),
    which parent and children then share.

    See the module docstring for the bounded/detached lifecycle split.
    """

    agents: "Agent[Any] | Sequence[Agent[Any]]" = ()
    """Spawnable children, keyed by ``Agent.name``. Empty = self-clone mode."""

    deliver: DeliverFn | None = None
    """``None`` (bounded): reports and children's messages push into
    ``ctx.mailbox`` and leftover children are cancelled when the run ends. A
    callback (detached): every report and message goes through it and
    children may outlive the run."""

    run_child: RunChildFn | None = None
    """Replaces *how* a child executes. ``None`` runs it in-process
    (``Runner.run`` inheriting the parent's deps, tracer, and usage
    accumulator). An override receives a :class:`ChildSpec` and returns the
    child's :class:`~lovia.RunResult` — ``lovia.web`` uses this to route
    children through its run supervisor so they stream in the UI, setting it
    together with ``deliver``. Advanced: an override with bounded-mode
    teardown would orphan, not cancel, its children."""

    max_concurrent: int = 4
    """Spawn cap; at capacity ``spawn_subagent`` declines (no queueing)."""

    max_turns: int | None = None
    """Turn bound for every child run. ``None`` inherits: the runner's
    default in-process, the server's limit under ``lovia.web``."""

    budget: RunBudget | None = None
    """Per-child budget; copied per spawn so counters never accumulate.
    ``None``: none in-process, the server's budget under ``lovia.web``."""

    max_result_chars: int | None = 16_000
    """Report-body cap (head + tail kept). A child's final answer is injected
    into the parent's context verbatim — this is the tripwire for runaway
    payloads, in the spirit of ``Agent.max_tool_output_chars``. ``None``
    disables."""

    instructions: str | None = None
    """``None`` picks the built-in text for the active mode; ``""`` omits;
    anything else replaces."""

    name: str = "subagents"

    allow_fork: bool = False
    """Let the model choose ``spawn_subagent(context="fork")`` as well as a
    fresh child: the current agent itself, going on from the conversation as
    it stood before the spawning turn, then its task. It has the parent's
    tools, but may not use this plugin's. With a ``run_child``
    override, setting it promises the override runs a fork from
    :attr:`ChildSpec.seed`."""

    models: Sequence[str] | Mapping[str, str] = ()
    """The models a spawn may run its child on: ``spawn_subagent`` then takes
    ``model``, one of these, with either ``context``. Each is what
    ``Agent.model`` accepts (``"vendor:model"``): the child, and each
    follow-up of it, is a clone on that model. Empty: no ``model`` parameter.
    A mapping gives each a short note on what it is or is good for, listed
    in the parameter's description (an empty note lists nothing; whitespace,
    line breaks included, folds to single spaces)."""

    current_model: Callable[[RunContext[Any]], str | None] | None = None
    """Which of :attr:`models` the run is on: called with its context when
    the run sets the plugin up, and that model is marked "(yours)" in the
    ``model`` parameter's description. ``None``, a name not on offer, or a
    call that raises marks none. The only source: nothing is read from
    ``Agent.model`` (pass ``lambda ctx: ctx.agent.model`` where that is one
    of the names). ``lovia.web``'s ``default_app`` sets it to the chat's
    model."""

    # Strong refs to detached children so they survive run teardown: the event
    # loop holds tasks only weakly. Object-level on purpose:
    # the per-run registry dies with the run, detached work must not.
    _detached: set[asyncio.Task[None]] = field(
        default_factory=set, init=False, repr=False
    )
    _catalog: "dict[str, Agent[Any]]" = field(
        default_factory=dict, init=False, repr=False
    )
    # Detached children still executing, per session: shared by the runs of
    # a conversation (see _Registry). A session has an entry only while one
    # of its children runs.
    _running: dict[str, dict[str, _Record]] = field(
        default_factory=dict, init=False, repr=False
    )

    def __post_init__(self) -> None:
        from ..agent import Agent

        if isinstance(self.models, str):  # one name, not its characters
            self.models = (self.models,)
        elif isinstance(self.models, Mapping):  # one line per model
            self.models = {k: " ".join(v.split()) for k, v in self.models.items()}
        agents = (self.agents,) if isinstance(self.agents, Agent) else self.agents
        catalog: dict[str, Agent[Any]] = {}
        for agent in agents:
            if not agent.name:
                raise UserError(
                    "Subagents requires every child agent to have a name",
                    hint="The model picks children by Agent.name.",
                )
            if agent.name in catalog:
                raise UserError(
                    f"Subagents got two child agents named {agent.name!r}",
                    hint="Agent.name is the spawn key; make them unique.",
                )
            catalog[agent.name] = agent
        self._catalog = catalog

    def running(self, session_id: str) -> int:
        """How many detached children of conversation ``session_id`` are
        still executing — each delivers its report when it ends. Always
        ``0`` in bounded mode: those children end with their run."""
        return len(self._running.get(session_id, ()))

    async def setup(self, ctx: RunContext[Any]) -> PluginInstance:
        bounded = self.deliver is None
        registry = (
            _Registry(self._running, ctx.session_id) if not bounded else _Registry()
        )
        instructions: str | None
        if self.instructions is None:
            instructions = _INSTRUCTIONS_BOUNDED if bounded else _INSTRUCTIONS_DETACHED
        else:
            instructions = self.instructions or None

        async def aclose() -> None:
            if not bounded:
                return
            live = [r for r in registry.records.values() if not r.done]
            for rec in live:
                rec.token.cancel("parent run ended")
                if rec.task is not None:
                    # Hard-cancel: a child mid-tool can take arbitrarily long
                    # to stop cooperatively, and run teardown must not wait on
                    # it. Children hold no durable state, so this is safe.
                    rec.task.cancel()
            tasks = [r.task for r in live if r.task is not None]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

        hooks = AgentHooks()

        @hooks.on(events.InputRejected)
        def report_refused(ev: events.InputRejected, _: RunContext[Any]) -> None:
            # Gone from the mailbox, but not into the transcript: without
            # this, wait_subagents would tell the model it had been delivered.
            for rec in registry.records.values():
                if rec.mailbox_token == ev.token:
                    rec.refused = True

        sent_back = 0

        def not_done_yet(_: object, ctx: RunContext[Any]) -> Continue | None:
            """Hold a bounded run's answer while its children are unfinished.

            Teardown cancels a child still running, and a report queued
            during the last model call would be read by nobody: the caller
            cannot make up for either once the run has returned. This must
            not be what fails a run: it asks at most ``_SEND_BACKS`` times,
            and only while the run can go on (``required=False``).
            """
            nonlocal sent_back
            queued = {item.token for item in ctx.mailbox.pending()}
            records = registry.records.values()
            running = [r for r in records if not r.done]
            unread = [r for r in records if r.mailbox_token in queued]
            if not (running or unread) or sent_back >= _SEND_BACKS:
                return None
            sent_back += 1
            if running:
                return Continue(
                    f"Still running: {_running_summary(running)}. Collect their "
                    "reports with wait_subagents, or cancel them with "
                    "cancel_subagent, before you finish — work you have not "
                    "collected is lost.",
                    required=False,
                )
            return Continue(
                "A subagent's report arrived as you were finishing; it follows. "
                "Take it into account, then finish.",
                required=False,
            )

        tools = [
            self._spawn_tool(registry, self._yours(ctx)),
            self._wait_tool(registry),
            self._send_tool(registry),
            self._cancel_tool(registry),
        ]
        if self.allow_fork and all(t.name != _TO_PARENT for t in ctx.agent.tools):
            # A fork's tool list is this run's (prompt cache), and a fork may
            # message its parent: so this run lists the tool too, unless its
            # agent has it already. Here it sends only when this run is
            # itself some agent's subagent.
            tools.append(_send_to_parent)
        return PluginInstance(
            tools=tools,
            view_injectors=[self._injector(registry, bounded=bounded)],
            instructions=instructions,
            hooks=hooks,
            output_guardrails=[not_done_yet] if bounded else [],
            aclose=aclose,
        )

    # -- spawn ----------------------------------------------------------- #

    def _resolve_child(self, name: str | None, ctx: RunContext[Any]) -> "Agent[Any]":
        if self._catalog:
            if name is None and len(self._catalog) == 1:
                return next(iter(self._catalog.values()))
            child = self._catalog.get(name or "")
            if child is None:
                known = ", ".join(sorted(self._catalog))
                raise UserError(
                    f"unknown subagent {name!r} (available: {known})",
                )
            return child
        # Self-clone mode: the current agent without this plugin (no
        # recursive spawning). The others stay — its workspace among them —
        # and are set up again for the child's run.
        kept = [p for p in ctx.agent.plugins if not isinstance(p, Subagents)]
        return ctx.agent.clone(name=f"{ctx.agent.name}-sub", plugins=kept)

    async def _drive(
        self,
        rec: _Record,
        child: "Agent[Any]",
        ctx: RunContext[Any],
        stop_running: Callable[[], None],
        *,
        continues: bool = False,
    ) -> None:
        # This leg's send_to_parent, for as long as it runs: set here, not at
        # spawn, so a task cancelled before it starts leaves none behind.
        parent_key = id(rec.mailbox)
        _PARENTS[parent_key] = self._sender(rec, ctx)
        try:
            await self._execute(rec, child, ctx, continues=continues)
        finally:
            _PARENTS.pop(parent_key, None)
            # Done executing: from here on it neither takes a slot nor reads
            # a message, though delivering its report may take a while. What
            # the parent sent and it never read is taken in the same step, as
            # a send now finds it ended: the report names it. (The run leaves
            # it queued: core, and lovia.web's ``RunController._unread``.)
            rec.ended = True
            rec.unread = [
                _stringify(item.content)
                for item in rec.mailbox.drain()
                if item.origin == "agent"
            ]
            stop_running()
        await self._finish(rec, ctx)

    async def _execute(
        self,
        rec: _Record,
        child: "Agent[Any]",
        ctx: RunContext[Any],
        *,
        continues: bool,
    ) -> None:
        try:
            if self.run_child is not None:
                rec.result = await self.run_child(
                    ChildSpec(
                        id=rec.id,
                        spawn_id=rec.spawn_id,
                        agent=child,
                        prompt=_message(rec),
                        token=rec.token,
                        parent_session_id=ctx.session_id,
                        max_turns=self.max_turns,
                        budget=replace(self.budget)
                        if self.budget is not None
                        else None,
                        mailbox=rec.mailbox,
                        continues=continues,
                        context="fork" if rec.fork else "fresh",
                        seed=None if continues else rec.seed,
                        model=rec.model,
                    )
                )
            else:
                rec.result = await self._run_inline(rec, child, ctx)
        except Exception as exc:
            rec.error = exc

    async def _run_inline(
        self, rec: _Record, child: "Agent[Any]", ctx: RunContext[Any]
    ) -> "RunResult":
        # Local import: plugins must stay importable without the runner
        # (mirrors agent_as_tool's circular-import guard).
        from ..runner import Runner
        from ..stores.session import InMemorySession

        # The child's own conversation: a completed leg is kept in it (the
        # runner saves only those), and a follow-up goes on from there. It is
        # the record's once a leg has completed: before, there is nothing to
        # go on from — not even the task. A fork's starts with what it forks.
        session = rec.session
        if session is None:
            session = InMemorySession()
            if rec.seed is not None:
                await session.append(
                    rec.spawn_id,
                    rec.seed.entries,
                    meta={STATE_META_KEY: rec.seed.context_state},
                )
        seed = rec.seed
        result = await Runner.run(
            child,
            [user(_message(rec), origin="agent")],
            session=session,
            session_id=rec.spawn_id,
            deps=ctx.deps,
            extra_instructions=seed.extra_instructions if seed else None,
            context_policy=seed.context_policy if seed else None,
            max_turns=DEFAULT_MAX_TURNS if self.max_turns is None else self.max_turns,
            budget=replace(self.budget) if self.budget is not None else None,
            cancel_token=rec.token,
            mailbox=rec.mailbox,
            # Join the parent's trace and fold usage into the parent's
            # accumulator (failed legs included) — as agent_as_tool does.
            tracer=ctx._tracer,
            _parent_usage=ctx.usage,
        )
        rec.session = session
        return result

    async def _finish(self, rec: _Record, ctx: RunContext[Any]) -> None:
        if rec.cancelled:
            return  # cancel_subagent already told the model; a report is noise
        rec.text = _render(rec, max_chars=self.max_result_chars)
        if self.deliver is not None:
            report = SubagentReport(
                id=rec.id,
                agent=rec.agent_name,
                prompt=rec.prompt,
                session_id=ctx.session_id,
                result=rec.result,
                error=rec.error,
                text=rec.text,
            )
            try:
                await self.deliver(report)
            except Exception:
                log.exception("subagent %s: deliver callback failed", rec.id)
        else:
            rec.mailbox_token = ctx.mailbox.push(rec.text, origin="subagent")

    def _sender(
        self, rec: _Record, ctx: RunContext[Any]
    ) -> Callable[[str], Awaitable[str]]:
        """Where ``rec``'s send_to_parent goes: the way its report will, but
        it marks nothing (``ended``, ``collected``, ``mailbox_token``) — the
        task is still running."""

        async def send(body: str) -> str:
            if rec.token.is_cancelled:
                return "You are being stopped: nothing sent."
            # The web chat recognises this head to draw the message as a card
            # (web/static/js/chat/subagent-report.js); tests/web pins the two.
            text = (
                f"[subagent {rec.id}: message] agent={rec.agent_name} "
                f"spawn={rec.spawn_id}\n"
                + disarm(_truncate(body, self.max_result_chars))
            )
            if self.deliver is None:
                ctx.mailbox.push(text, origin="subagent")
            else:
                message = SubagentMessage(
                    id=rec.id,
                    agent=rec.agent_name,
                    session_id=ctx.session_id,
                    text=text,
                )
                try:
                    await self.deliver(message)
                except Exception as exc:
                    log.warning("subagent %s: message not delivered: %s", rec.id, exc)
                    return (
                        "Not delivered: your parent could not be reached. Say "
                        "it in your report."
                    )
            return (
                "Delivered to your parent as a message. Keep working: your "
                "final message is still your report."
            )

        return send

    def _yours(self, ctx: RunContext[Any]) -> str | None:
        """The model on offer this run is on, by :attr:`current_model`."""
        if self.current_model is None or not self.models:
            return None
        try:
            name = self.current_model(ctx)
        except Exception:
            log.debug("subagents: current_model failed", exc_info=True)
            return None
        if name is None or (isinstance(name, str) and name in self.models):
            return name
        log.debug("subagents: current_model %r is not on offer", name)
        return None

    def _spawn_tool(self, registry: _Registry, yours: str | None) -> Tool:
        brief = (
            "the goal, what done looks like, what to leave alone, and what "
            "its final report must contain."
        )
        if self.allow_fork:
            prompt_help = (
                f"The task for the subagent: {brief} A fresh one sees nothing "
                "else — include every fact and constraint it needs; a fork "
                "already has this conversation."
            )
        else:
            prompt_help = (
                f"The full, self-contained task for the subagent: {brief} It "
                "sees nothing else — include every fact and constraint it needs."
            )
        properties: JsonObject = {
            "prompt": {"type": "string", "description": prompt_help}
        }
        required = ["prompt"]
        if self._catalog:
            properties["agent"] = {
                "type": "string",
                "enum": sorted(self._catalog),
                "description": "Which subagent to spawn."
                + (" Fresh only." if self.allow_fork else ""),
            }
            # A fork is always this agent: agent is required of fresh ones
            # only, which the schema cannot say.
            if len(self._catalog) > 1 and not self.allow_fork:
                required = ["agent", "prompt"]
        if self.allow_fork:
            properties["context"] = {
                "type": "string",
                "enum": ["fresh", "fork"],
                "description": (
                    '"fresh" (default): a new subagent that sees only your '
                    "prompt — for independent work, and for work that needs "
                    "an independent judgment (reviews, checks). "
                    '"fork": you yourself, going on from this conversation as '
                    "it stood before your current turn, then your prompt — "
                    "for work that builds on what is established here, or "
                    "several branches from the same point. Not for a second "
                    "opinion: a fork shares your assumptions. A fork reads "
                    "this whole conversation, so its cost grows with the "
                    "conversation: when a few paragraphs of background are "
                    'enough, use "fresh" and put them in your prompt.'
                ),
            }
        if self.models:
            model_help = "Which model the subagent runs on; omit it to keep its own"
            if self.allow_fork:
                model_help += (
                    " (a fork's is yours). Either context takes any model, but "
                    "a fork on a model other than yours cannot reuse your "
                    "prompt cache."
                )
            else:
                model_help += "."
            notes = self.models if isinstance(self.models, Mapping) else {}
            for name in self.models:
                note = notes.get(name, "")
                if note or name == yours:
                    mark = " (yours)" if name == yours else ""
                    model_help += f"\n- {name}{mark}" + (f": {note}" if note else "")
            properties["model"] = {
                "type": "string",
                "enum": list(self.models),
                "description": model_help,
            }

        async def invoke(
            args: dict[str, Any], ctx: RunContext[Any]
        ) -> str | JsonObject:
            prompt = str(args.get("prompt") or "").strip()
            if not prompt:
                return "Nothing spawned: the prompt was empty."
            kind = (args.get("context") or "fresh") if self.allow_fork else "fresh"
            if kind not in ("fresh", "fork"):
                return 'Nothing spawned: context must be "fresh" or "fork".'
            if kind == "fork" and args.get("agent") is not None:
                return (
                    "Nothing spawned: a fork is always you; name an agent "
                    'only with context "fresh".'
                )
            # Not checked against the schema before this call: checked here.
            model = args.get("model") if self.models else None
            if model is not None and not (
                isinstance(model, str) and model in self.models
            ):
                return (
                    f"Nothing spawned: unknown model {model!r} (available: "
                    f"{', '.join(self.models)})."
                )
            live = registry.live()
            if len(live) >= self.max_concurrent:
                return _at_capacity(live, "spawn", detached=self.deliver is not None)
            seed: ForkSeed | None = None
            if kind == "fork":
                seed = ctx._fork_seed() if ctx._fork_seed is not None else None
                if seed is None:
                    return (
                        "Nothing spawned: there is no conversation here to "
                        'fork. Use context "fresh".'
                    )
                child = _forked(ctx.agent)
            else:
                try:
                    child = self._resolve_child(args.get("agent"), ctx)
                except UserError as exc:
                    return str(exc)
            if model is not None:
                child = child.clone(model=model)
            rec = _Record(
                id=registry.next_id(ctx.entries),
                spawn_id=uuid.uuid4().hex[:12],
                agent_name=child.name,
                prompt=prompt,
                token=CancelToken(),
                mailbox=Mailbox(),
                started=time.monotonic(),
                child=child,
                fork=seed is not None,
                seed=seed,
                model=model,
            )
            self._start(rec, ctx, registry)
            return _leg(rec, "started")

        return Tool(
            name=_SPAWN,
            description=(
                "Start a background subagent on a task and return immediately "
                "with its id. It runs on its own; "
                + (
                    "its report is delivered to you as a message when it "
                    "finishes, with no wait needed."
                    if self.deliver is not None
                    else "its report arrives as a later message (or via "
                    "wait_subagents)."
                )
            ),
            parameters={
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
            invoke=invoke,
            result_renderer=_render_leg,
        )

    def _start(
        self,
        rec: _Record,
        ctx: RunContext[Any],
        registry: _Registry,
        *,
        continues: bool = False,
    ) -> None:
        """Run ``rec``'s child: a spawn, or a follow-up to a finished one."""
        assert rec.child is not None
        registry.add(rec)
        # A fork has send_to_parent from this plugin; a fresh child gets it.
        child = _with_parent_tool(rec.child)
        rec.task = asyncio.create_task(
            self._drive(rec, child, ctx, registry.remover(rec.id), continues=continues)
        )
        if self.deliver is not None:
            self._detached.add(rec.task)
            rec.task.add_done_callback(self._detached.discard)

    def _follow_up(
        self, rec: _Record, message: str, ctx: RunContext[Any], registry: _Registry
    ) -> str | JsonObject:
        """Continue finished ``rec`` with ``message``, in the context it has."""
        if self.run_child is None and rec.session is None:
            # In-process, a conversation is kept by the run that holds the
            # record, and only once a leg has completed.
            return (
                f"Subagent {rec.id} finished, and no conversation of its is "
                "kept here to go on from. Spawn a new subagent with everything "
                "it needs."
            )
        live = registry.live()
        if len(live) >= self.max_concurrent:
            return _at_capacity(
                live, f"send to {rec.id}", detached=self.deliver is not None
            )
        # Resolved anew, never ``rec.child``: a record can outlive a rebuild
        # of the agents (lovia.web's Settings save), and its old child's
        # tools and provider with it.
        if rec.fork:
            # A fork of whoever is asking, if that is the agent it forked.
            if rec.agent_name != ctx.agent.name:
                return (
                    f"Subagent {rec.id} was a fork of {rec.agent_name}, which "
                    "this agent cannot run again. Spawn a new subagent instead."
                )
            child = _forked(ctx.agent)
        elif not self._catalog and rec.agent_name != f"{ctx.agent.name}-sub":
            # A clone of whoever is asking: only the same agent's clone is the
            # child that task had.
            return (
                f"Subagent {rec.id} was {rec.agent_name}, which this agent "
                "cannot run again. Spawn a new subagent instead."
            )
        else:
            try:
                child = self._resolve_child(
                    rec.agent_name if self._catalog else None, ctx
                )
            except UserError as exc:
                return str(exc)
        if rec.model not in self.models:  # only while it is still on offer
            rec.model = None
        rec.child = child if rec.model is None else child.clone(model=rec.model)
        # A new leg of the same task: same id, same spawn, fresh outcome.
        rec.follow_up = message  # the spawn's prompt stays the task's
        rec.token = CancelToken()
        rec.mailbox = Mailbox()
        rec.started = time.monotonic()
        rec.result = rec.error = None
        rec.text = ""
        rec.mailbox_token = None
        rec.unread = []
        rec.ended = rec.collected = rec.refused = False
        self._start(rec, ctx, registry, continues=True)
        return _leg(rec, "continued")

    def _recall(self, id: str, ctx: RunContext[Any]) -> _Record | None:
        """A finished task an earlier run spawned, as its spawn result in the
        transcript names it. Only a ``run_child`` that keeps its children
        (the web app's task chats) can go on with one: in-process, its
        conversation went with that run."""
        found = _spawned(ctx.entries, id)
        if found is None:
            return None
        agent_name, spawn_id, prompt = found
        args = _spawn_args(ctx.entries, spawn_id)
        model = args.get("model")
        return _Record(
            id=id,
            spawn_id=spawn_id,
            agent_name=agent_name,
            prompt=prompt,
            token=CancelToken(),
            mailbox=Mailbox(),
            started=time.monotonic(),
            ended=True,
            collected=True,  # its report was delivered back then
            # With allow_fork off the argument was ignored: a fresh child ran.
            # Its model, likewise, only while it is still on offer.
            fork=self.allow_fork and args.get("context") == "fork",
            model=model if isinstance(model, str) and model in self.models else None,
        )

    # -- wait / cancel ---------------------------------------------------- #

    def _wait_tool(self, registry: _Registry) -> Tool:
        @tool(
            name="wait_subagents",
            description=(
                "Wait for background subagents and collect their reports. "
                "Returns as soon as one of the targeted subagents has a "
                "result you have not seen, a subagent's message arrives, or "
                "the timeout passes."
            ),
        )
        async def wait_subagents(
            ctx: RunContext[Any],
            ids: Annotated[
                list[str] | None,
                "Subagent ids to wait for; omit to wait on all of them.",
            ] = None,
            timeout_seconds: Annotated[
                int,
                "How long to wait before reporting back anyway (max 600).",
            ] = 60,
        ) -> str:
            seen = registry.seen()
            earlier = _issued(ctx.entries)
            gone: list[str] = []
            if ids:
                found = {i: registry.find(i) for i in ids}
                missing = [i for i, rec in found.items() if rec is None]
                if unknown := [i for i in missing if i not in earlier]:
                    return (
                        f"Unknown subagent id(s) {', '.join(unknown)} "
                        f"(known: {_known(seen, ctx.entries)})."
                    )
                gone = missing
                targets = [rec for rec in found.values() if rec is not None]
            else:
                targets = seen
            if not targets:
                if not (gone or earlier):
                    return "No subagents have been spawned."
                return self._gone(gone or earlier)
            outcome = await self._await(targets, timeout_seconds, ctx)
            return f"{self._gone(gone)}\n\n{outcome}" if gone else outcome

        return wait_subagents

    def _gone(self, ids: Sequence[str]) -> str:
        """What tasks this conversation spawned are, to a run that does not
        hold them: they ended out of its sight, a report delivered or not."""
        one = len(ids) == 1
        text = (
            f"{', '.join(ids)} {'is' if one else 'are'} no longer running here "
            f"(finished, stopped or lost); {'its report' if one else 'their reports'}"
            f", if any, {'is' if one else 'are'} above."
        )
        if self.run_child is not None:  # in-process, its conversation is gone
            text += (
                f" send_to_subagent continues {'it' if one else 'one'} if its "
                "work was kept."
            )
        return text

    async def _await(
        self, targets: list[_Record], timeout_seconds: int, ctx: RunContext[Any]
    ) -> str:
        """wait_subagents on ``targets``, records this run holds."""
        deadline = time.monotonic() + min(max(timeout_seconds, 0), _MAX_WAIT_SECONDS)
        while True:
            fresh = [r for r in targets if r.ended and not r.collected]
            if fresh:
                return self._collect(fresh, targets, ctx)
            if all(r.ended for r in targets):
                return "All targeted subagents already finished and were reported."
            if sent := _messages_from(ctx.mailbox):
                # Left queued: it is read as it would be without a wait.
                running = [r for r in targets if not r.ended]
                return (
                    f"{', '.join(sent)} sent you a message (it follows). "
                    f"Still running: {_running_summary(running)}."
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                running = [r for r in targets if not r.ended]
                summary = _running_summary(running)
                if self.deliver is not None:
                    return (
                        f"Timed out; still running: {summary}. "
                        f"{_COMES_ON_ITS_OWN} rather than wait again."
                    )
                return (
                    f"Timed out; still running: {summary}. "
                    "Keep working and check again, or cancel_subagent."
                )
            if ctx.cancel_token.is_cancelled:
                return "The run is being cancelled; stopped waiting."
            pending = [
                r.task for r in targets if r.task is not None and not r.task.done()
            ]
            await asyncio.wait(
                pending,
                timeout=min(_POLL_SECONDS, remaining),
                return_when=asyncio.FIRST_COMPLETED,
            )

    def _collect(
        self, fresh: list[_Record], targets: list[_Record], ctx: RunContext[Any]
    ) -> str:
        parts: list[str] = []
        for rec in fresh:
            rec.collected = True
            if rec.cancelled:
                parts.append(f"{rec.id} was cancelled; no report.")
            elif rec.mailbox_token is not None and ctx.mailbox.remove(
                rec.mailbox_token
            ):
                # Withdrew the still-queued push: return the report directly
                # instead — it must reach the context exactly once.
                parts.append(rec.text)
            elif rec.refused:
                # Not the guardrail's reason: it may quote the report, and a
                # tool result is the model's to read.
                parts.append(
                    f"{rec.id} finished, but its report was refused by an "
                    "input guardrail and is not available."
                )
            elif self.deliver is not None:
                # Handed to the delivery callback, which may still be on its
                # way to the conversation.
                parts.append(
                    f"{rec.id} finished; its report is delivered as a message."
                )
            else:
                parts.append(
                    f"{rec.id} finished; its report was already delivered as a message."
                )
        running = [r for r in targets if not r.ended]
        if running:
            parts.append(f"Still running: {_running_summary(running)}.")
        return "\n\n".join(parts)

    def _send_tool(self, registry: _Registry) -> Tool:
        @tool(
            name="send_to_subagent",
            description=(
                "Send a message to a background subagent.\n"
                "- Running: the message reaches it at its next turn start — "
                "add a forgotten constraint, narrow scope, or redirect work "
                "without restarting.\n"
                "- Finished: the message continues it, with everything it "
                "already did and read in its context — ask a follow-up "
                "question or for more work; a new report arrives as before.\n"
                "Write it standalone: the subagent sees nothing of this "
                "conversation but its own task."
            ),
            result_renderer=_render_leg,
        )
        async def send_to_subagent(
            ctx: RunContext[Any],
            id: Annotated[str, "The subagent id, as returned by spawn_subagent."],
            message: Annotated[str, "The message to deliver."],
            # Not JsonObject: @tool resolves these hints in this module, which
            # does not have the JsonValue that alias refers to by name.
        ) -> str | dict[str, Any]:
            body = message.strip()
            if not body:
                return "Nothing sent: the message was empty."
            # One an earlier run spawned joins this run's records only once a
            # follow-up starts it (``_start``).
            rec = registry.find(id.strip()) or self._recall(id.strip(), ctx)
            if rec is None:
                known = _known(registry.seen(), ctx.entries)
                return f"No subagent {id!r} (known: {known})."
            if rec.ended:
                return self._follow_up(rec, body, ctx, registry)
            if rec.token.is_cancelled:
                return f"Subagent {rec.id} is stopping; the message would be lost."
            rec.mailbox.push(body, origin="agent")
            return (
                f"Queued for {rec.id}: it reads the message at its next turn "
                "start. If it finishes first, its report says so."
            )

        return send_to_subagent

    def _cancel_tool(self, registry: _Registry) -> Tool:
        @tool(
            name="cancel_subagent",
            idempotent=True,
            description=(
                "Stop a background subagent. It halts at its next safe point "
                "and delivers no report."
            ),
        )
        async def cancel_subagent(
            ctx: RunContext[Any],
            id: Annotated[str, "The subagent id, as returned by spawn_subagent."],
        ) -> str:
            rec = registry.find(id.strip())
            if rec is None and id.strip() in _issued(ctx.entries):
                return (
                    f"{id.strip()} is no longer running here (finished, stopped "
                    "or lost): nothing to stop."
                )
            if rec is None:
                known = _known(registry.seen(), ctx.entries)
                return f"No subagent {id!r} (known: {known})."
            if rec.ended:
                return f"Subagent {rec.id} already finished."
            rec.token.cancel("cancelled by the parent agent")
            return (
                f"Subagent {rec.id} asked to stop; it halts at its next safe "
                "point and delivers no report."
            )

        return cancel_subagent

    # -- per-turn status -------------------------------------------------- #

    def _injector(self, registry: _Registry, *, bounded: bool) -> ViewInjector:
        def inject(ctx: RunContext[Any]) -> list[TranscriptEntry] | None:
            running = registry.live()
            if not running:
                return None
            lines = [f"Background subagents running: {_running_summary(running)}."]
            if bounded:
                lines.append(
                    "Do not finish your reply while they run — wait_subagents "
                    "or cancel_subagent first."
                )
            else:
                lines.append("Their reports are delivered to you as messages.")
            text = "<system-reminder>\n" + "\n".join(lines) + "\n</system-reminder>"
            return [InputEntry(role="user", content=text)]

        return inject


__all__ = [
    "ChildSpec",
    "DeliverFn",
    "ForkSeed",
    "RunChildFn",
    "SubagentMessage",
    "SubagentReport",
    "Subagents",
]
