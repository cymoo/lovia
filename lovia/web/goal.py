"""Goal: keep a chat working until what the user asked for is true.

The user states a goal; the model records it with ``update_goal``. From then
on an answer given while the goal is ``active`` is sent back
(:class:`~lovia.Continue`) until the model settles it — ``complete``,
``blocked`` or ``cancelled`` — or the run has no round left. ``waiting``
lets an answer stand while background work that wakes the chat runs.

The goal is kept nowhere but the transcript: it is the newest ``update_goal``
call that succeeded. So it lasts as long as the chat does — the next message,
a continued run, a restart, a branch — with no state of its own to save.

The model judges completion itself. For a judge of your own, or a check that
runs something, write an output guardrail (docs: guardrails, "Work until a
goal is met").
"""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel

from ..exceptions import ToolError
from ..guardrails import Continue
from ..plugins.base import PluginInstance
from ..plugins.subagents import Subagents
from ..run_context import RunContext
from ..tools import tool
from ..transcript import InputEntry, ToolCallEntry, ToolResultEntry, TranscriptEntry

GoalStatus = Literal["active", "waiting", "complete", "blocked", "cancelled"]

GOAL_ROUNDS = 15
"""The ``Agent.output_continue_limit`` ``lovia web`` gives its assistant: how
often one run's answer is sent back. The work between two answers is not
counted; ``max_turns`` and the budget bound that."""


class GoalState(BaseModel):
    """A chat's goal, as its newest ``update_goal`` call left it."""

    objective: str
    status: GoalStatus = "active"


_INSTRUCTIONS = (
    "## Goal\n"
    "When the user sets a goal — asks you to keep working until something is "
    "true — record it with `update_goal` (status `active`) before you start. "
    "Set one only when the user asks. While a goal is active, an answer of "
    "yours is sent back to you until you settle it: `complete` only on "
    "evidence you have seen in this conversation (the passing run, the "
    "output), and say what it is; `blocked` when only the user can get you "
    "further, and say what you need; `cancelled` when the user withdraws it. "
    "A blocked goal the user unblocks is `active` again. To stop and wait "
    "for a background command or task that wakes this chat when it ends, "
    "mark the goal `waiting`: your answer then stands while that work runs, "
    "and the next message or notice makes the goal active again. "
    "`get_goal` reads "
    "the goal back when you no longer have it in view. The goal goes with "
    "the user's own messages: on a task another agent or a schedule gave "
    "you, a goal in the conversation is background — do the task, and "
    "leave the goal as it is."
)

_TOOL_DESCRIPTION = (
    "Record the user's goal, or settle it. Pass the objective every time, in "
    "full: the call replaces the goal."
)

# Origins that report on work under way. Any other input is an instruction —
# the user's, another agent's, a schedule's, a plugin's own. The web layer's
# one list of them (originals.py starts no turn at one either).
REPORT_ORIGINS = frozenset({"subagent", "process", "runtime"})


# The name is fixed: the instructions above and the page's ``/goal`` prompts
# (static/js/chat/composer/builtin-commands.js) call the tool by it.
@tool(description=_TOOL_DESCRIPTION, idempotent=True)
async def update_goal(
    ctx: RunContext[Any],
    objective: Annotated[str, "What must be true for the goal to be met, checkable."],
    status: Annotated[
        GoalStatus,
        "active while working; waiting to stop until background work that "
        "wakes this chat ends; complete, blocked or cancelled to settle it.",
    ] = "active",
) -> str:
    if not objective.strip():
        raise ToolError("a goal needs an objective")
    if not _user_directed(ctx.entries):
        # A fork or a scheduled run works on the chat's transcript: a write
        # of its own would replace the goal the user set.
        raise ToolError("the goal is the user's: only a run they started changes it")
    if status == "active":
        return f"Goal set: {objective}"
    return f"Goal {status}: {objective}"


@tool(idempotent=True)
async def get_goal(ctx: RunContext[Any]) -> str:
    """Read this chat's goal and its status, as last recorded."""
    # From the transcript, not from what the model still sees: compaction
    # may have taken the write out of its view.
    goal = goal_from_entries(ctx.entries)
    if goal is None:
        return "No goal has been set in this chat."
    return f"Goal ({goal.status}): {goal.objective}"


def goal_from_entries(entries: list[TranscriptEntry]) -> GoalState | None:
    """The goal a transcript holds: its newest ``update_goal`` call whose
    arguments parse and whose result came back without an error. ``None``
    when there is none.

    A call with no result yet does not count — the goal is what the tool
    accepted, not what the model asked for.
    """
    found = _newest_goal(entries)
    return None if found is None else found[0]


def _newest_goal(entries: list[TranscriptEntry]) -> tuple[GoalState, int] | None:
    """:func:`goal_from_entries`, and the index of the call that wrote it."""
    # Scanning backward, the results not yet matched to a call, by id. A
    # provider may reuse an id, even within one turn (calls, then results, in
    # the same order): a call takes the latest unmatched result of its id.
    unmatched: dict[str, list[bool]] = {}
    for at in range(len(entries) - 1, -1, -1):
        entry = entries[at]
        if isinstance(entry, ToolResultEntry):
            unmatched.setdefault(entry.call_id, []).append(entry.is_error)
            continue
        if not isinstance(entry, ToolCallEntry):
            continue
        results = unmatched.get(entry.call_id)
        failed = results.pop(0) if results else True
        if entry.name == update_goal.name and not failed:
            try:
                goal = GoalState.model_validate(json.loads(entry.arguments))
            except ValueError:  # bad JSON, or not a goal
                continue
            if goal.objective.strip():
                return goal, at
    return None


async def _goal_settled(_: object, ctx: RunContext[Any]) -> Continue | None:
    """The output guardrail: send the answer back while the goal is active
    — or waiting with nothing left to wait for."""
    found = _newest_goal(ctx.entries)
    if found is None:
        return None
    goal, at = found
    if goal.status not in ("active", "waiting"):
        return None
    if not _user_directed(ctx.entries):
        return None
    if goal.status == "waiting":
        if not _arrived(ctx.entries[at + 1 :]) and await _work_running(ctx):
            return None
        # Said apart, or a model that marked it waiting would mark it again.
        wait = (
            "The wait is over: a message or notice has come since you marked "
            "the goal waiting, or nothing that wakes this chat is running."
        )
    else:
        wait = (
            "To wait for a background command or task that wakes this chat, "
            "mark it waiting."
        )
    return Continue(
        f"The goal is still active: {goal.objective}\n"
        "Keep working toward it. To stop, settle it with update_goal: "
        "complete (say what shows it is met), blocked (say what you need "
        "from the user), or cancelled if the user has withdrawn it. " + wait,
        # Never what fails a run: out of rounds, the answer stands and the
        # goal waits for the next message.
        required=False,
    )


def _arrived(entries: list[TranscriptEntry]) -> bool:
    """Whether a message or notice is among ``entries``: one ends a wait,
    so a ``waiting`` goal written before it is active again. The runtime's
    own (this guardrail's sending back among them) are not news."""
    return any(
        isinstance(e, InputEntry) and e.role == "user" and e.origin != "runtime"
        for e in entries
    )


async def _work_running(ctx: RunContext[Any]) -> bool:
    """Whether the chat has a background command or a detached subagent
    still running: each wakes the chat when it ends."""
    if ctx.session_id is not None and any(
        isinstance(p, Subagents) and p.running(ctx.session_id)
        for p in ctx.agent.plugins
    ):
        return True
    lister = getattr(ctx.workspace, "background_processes", None)
    if lister is None:  # no workspace, or one without background commands
        return False
    try:
        listed = lister()
        if inspect.isawaitable(listed):  # a remote session asks its host
            listed = await listed
    except Exception:  # noqa: BLE001 — a guardrail that raises fails the run; send back instead
        return False
    return any(p.status == "running" for p in listed)


def _user_directed(entries: list[TranscriptEntry]) -> bool:
    """Whether the newest instruction in ``entries`` is the user's own.

    A goal is the user's, pursued on the user's word: a run a schedule
    started, or a fork handed one piece of the work, carries the chat's
    transcript and with it the goal, and must not take that as its task.
    An instruction of unknown origin (history from before origins) is not
    taken for the user's: the next message they send is.
    """
    for entry in reversed(entries):
        if (
            isinstance(entry, InputEntry)
            and entry.role == "user"
            and entry.origin not in REPORT_ORIGINS
        ):
            return entry.origin == "user"
    return False


@dataclass
class Goal:
    """Plugin: an ``update_goal`` tool, and answers sent back while the goal
    it records is active.

    ``lovia web`` serves its assistant with it; an app of your own adds it
    with ``plugins=[Goal()]`` — and raises the agent's
    ``output_continue_limit`` (:data:`GOAL_ROUNDS` is what ``lovia web``
    uses), since the default allows three rounds a run.
    """

    instructions: str | None = _INSTRUCTIONS
    name: str = "goal"

    async def setup(self, ctx: RunContext[Any]) -> PluginInstance:
        return PluginInstance(
            tools=[update_goal, get_goal],
            instructions=self.instructions,
            output_guardrails=[_goal_settled],
        )


__all__ = ["GOAL_ROUNDS", "Goal", "GoalState", "GoalStatus", "goal_from_entries"]
