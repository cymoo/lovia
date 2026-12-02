"""Goal: keep a chat working until what the user asked for is true.

The user states a goal; the model records it with ``update_goal``. From then
on an answer given while the goal is ``active`` is sent back
(:class:`~lovia.Continue`) until the model settles it — ``complete``,
``blocked`` or ``cancelled`` — or the run has no round left.

The goal is kept nowhere but the transcript: it is the newest ``update_goal``
call that succeeded. So it lasts as long as the chat does — the next message,
a continued run, a restart, a branch — with no state of its own to save.

The model judges completion itself. For a judge of your own, or a check that
runs something, write an output guardrail (docs: guardrails, "Work until a
goal is met").
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel

from ..exceptions import ToolError
from ..guardrails import Continue, OutputGuardrail
from ..plugins.base import PluginInstance
from ..run_context import RunContext
from ..tools import Tool, tool
from ..transcript import InputEntry, ToolCallEntry, ToolResultEntry, TranscriptEntry

GoalStatus = Literal["active", "complete", "blocked", "cancelled"]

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
    "A blocked goal the user unblocks is `active` again."
)

_TOOL_DESCRIPTION = (
    "Record the user's goal, or settle it. Pass the objective every time, in "
    "full: the call replaces the goal."
)

# Who gives a run its instructions; every other origin reports on work
# (a subagent, a process, the runner itself).
_INSTRUCTS = frozenset({"user", "agent", "scheduler", None})


def _make_tool(tool_name: str) -> Tool:
    @tool(name=tool_name, description=_TOOL_DESCRIPTION, idempotent=True)
    async def update_goal(
        ctx: RunContext[Any],
        objective: Annotated[
            str, "What must be true for the goal to be met, checkable."
        ],
        status: Annotated[
            GoalStatus,
            "active while working; complete, blocked or cancelled to settle it.",
        ] = "active",
    ) -> str:
        if not objective.strip():
            raise ToolError("a goal needs an objective")
        if status == "active":
            return f"Goal set: {objective}"
        return f"Goal {status}: {objective}"

    return update_goal


def goal_from_entries(
    entries: list[TranscriptEntry], *, tool_name: str = "update_goal"
) -> GoalState | None:
    """The goal a transcript holds: its newest ``tool_name`` call whose
    arguments parse and whose result came back without an error. ``None``
    when there is none.

    A call with no result yet does not count — the goal is what the tool
    accepted, not what the model asked for.
    """
    # Scanning backward, each id's nearest result after the current position
    # (a provider may reuse call ids).
    failed: dict[str, bool] = {}
    for entry in reversed(entries):
        if isinstance(entry, ToolResultEntry):
            failed[entry.call_id] = entry.is_error
        elif isinstance(entry, ToolCallEntry) and entry.name == tool_name:
            if failed.pop(entry.call_id, True):
                continue
            try:
                goal = GoalState.model_validate(json.loads(entry.arguments))
            except ValueError:  # bad JSON, or not a goal
                continue
            if goal.objective.strip():
                return goal
    return None


def _user_directed(entries: list[TranscriptEntry]) -> bool:
    """Whether the newest instruction in ``entries`` is the user's own.

    A goal is the user's, pursued on the user's word: a run a schedule
    started, or a fork handed one piece of the work, carries the chat's
    transcript and with it the goal, and must not take that as its task.
    """
    for entry in reversed(entries):
        if (
            isinstance(entry, InputEntry)
            and entry.role == "user"
            and entry.origin in _INSTRUCTS
        ):
            return entry.origin in ("user", None)
    return False


def _make_guardrail(tool_name: str) -> OutputGuardrail:
    def goal_settled(_: object, ctx: RunContext[Any]) -> Continue | None:
        goal = goal_from_entries(ctx.entries, tool_name=tool_name)
        if goal is None or goal.status != "active":
            return None
        if not _user_directed(ctx.entries):
            return None
        return Continue(
            f"The goal is still active: {goal.objective}\n"
            "Keep working toward it. To stop, settle it with "
            f"{tool_name}: complete (say what shows it is met), blocked (say "
            "what you need from the user), or cancelled if the user has "
            "withdrawn it.",
            # Never what fails a run: out of rounds, the answer stands and
            # the goal waits for the next message.
            required=False,
        )

    return goal_settled


@dataclass
class Goal:
    """Plugin: an ``update_goal`` tool, and answers sent back while the goal
    it records is active.

    ``lovia web`` serves its assistant with it; an app of your own adds it
    with ``plugins=[Goal()]`` — and raises the agent's
    ``output_continue_limit`` (:data:`GOAL_ROUNDS` is what ``lovia web``
    uses), since the default allows three rounds a run.
    """

    tool_name: str = "update_goal"
    instructions: str | None = _INSTRUCTIONS
    name: str = "goal"

    async def setup(self, ctx: RunContext[Any]) -> PluginInstance:
        return PluginInstance(
            tools=[_make_tool(self.tool_name)],
            instructions=self.instructions,
            output_guardrails=[_make_guardrail(self.tool_name)],
        )


__all__ = ["GOAL_ROUNDS", "Goal", "GoalState", "GoalStatus", "goal_from_entries"]
