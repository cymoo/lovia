"""What a served run's tools see as ``RunContext.deps``.

``create_app(run_deps=fn)`` calls ``fn(trigger)`` once per run the server
starts — a chat turn, a resumed run, a scheduled run, a subagent task — and
passes what it returns to the runner as ``deps=``. ``trigger`` says why the
run started and carries two inputs:

* ``client_context`` — the JSON object the page sent with the message
  (extensions add to it with ``window.lovia.provideContext``): UI state, such
  as the knowledge base picked in the composer. The browser controls it, so
  never trust it for who the user is.
* ``request`` — the HTTP request that started the run, after your ``auth=``
  dependency ran: the place for identity (``request.state.user``). ``None``
  for runs nobody requested (schedules, subagents, their reports).

A resumed run (reconnecting after a restart) gets the ``client_context`` of the
run it continues, persisted with the run, and the reconnecting request.
"""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..types import JsonObject, JsonValue

if TYPE_CHECKING:
    from fastapi import Request

    from ..agent import Agent
    from ..run_context import RunContext
    from .api.deps import RouterDeps

log = logging.getLogger(__name__)

#: Ceiling on the client context a request may carry, JSON-encoded.
MAX_CLIENT_CONTEXT_BYTES = 64 * 1024

#: The client context of the run on this task — set where runs run
#: (RunSupervisor._run) and read by the schedule_run tool
#: (scheduling.py), so a schedule the agent makes fires in the same context.
RUN_CLIENT: ContextVar[JsonObject | None] = ContextVar("lovia_run_client", default=None)

#: The app serving the run on this task, set beside RUN_CLIENT: what the
#: start_session tool (scheduling.py) opens a new chat through.
RUN_SERVER: ContextVar[RouterDeps | None] = ContextVar("lovia_run_server", default=None)

#: The project the run on this task works in — set beside RUN_CLIENT from
#: RouterDeps.project_of, the rule the memory routes use too, so a run and
#: the Memory editor always name the same layer.
RUN_PROJECT: ContextVar[str | None] = ContextVar("lovia_run_project", default=None)

#: Whether the run on this task is in a subagent's task chat, set beside
#: RUN_CLIENT from the chat's ``parent_id``.
RUN_IN_TASK: ContextVar[bool] = ContextVar("lovia_run_in_task", default=False)


def chat_project(ctx: RunContext[Any]) -> str | None:
    """``Memory(scope=chat_project)``: split memory by the chat's project.

    The key is the chat's workspace (``WorkspaceRef.key``: a resolved path,
    or ``ssh://…`` / ``docker://…``); ``None`` — the user's layer only — for
    a chat in the "General" catch-all, an agent without a workspace, or a run
    the web server didn't start. The Memory page's project scope shows
    only for a Memory scoped by this function: it is the key it looks up.
    """
    return RUN_PROJECT.get()


def is_task_run() -> bool:
    """Whether the current run is in a background task chat: a subagent's
    task, fresh or fork — its first run, a message to it while it runs, a
    follow-up continuing it, a resume. An agent such a run calls as a tool
    is doing the task's work, so it is in the task run too.

    ``False`` in the person's own chats — their messages, schedules, a task's
    report arriving in the chat that started it, a chat another chat's agent
    started — and in a run the web server didn't start. Call it in a
    plugin's ``setup`` to leave a task run out of what is the person's::

        async def setup(self, ctx):
            if is_task_run():
                return PluginInstance()
            ...
    """
    return RUN_IN_TASK.get()


@dataclass(frozen=True)
class RunTrigger:
    """Why a served run started, handed to ``create_app(run_deps=...)``."""

    session_id: str
    agent: Agent[Any]
    source: str
    """``"user"`` (a chat message, or a reconnect resuming a run),
    ``"schedule:<id>"``, ``"subagent:<session>"`` (``"subagent:<session>:fork"``
    for a fork's), ``"subagent-report:<id>"``, ``"subagent-message:<id>"`` (a
    running task's message) or ``"spawn:<session>"`` (a chat another chat's
    agent started)."""
    request: Request | None = None
    """The request that started the run; ``None`` when nobody requested it."""
    client_context: Mapping[str, JsonValue] = field(default_factory=dict)
    """The page's context for this run — UI state, not identity. (Not
    ``request.client``, which is Starlette's client address.)"""
    resumed: bool = False
    """A reconnect is resuming this run from its checkpoint."""


#: ``create_app(run_deps=...)``: sync or async, returns the run's deps.
RunDepsFn = Callable[[RunTrigger], "Any | Awaitable[Any]"]

_warned_unused = False


async def build_run_deps(fn: RunDepsFn | None, trigger: RunTrigger) -> Any:
    """``fn(trigger)``, awaited if it returns an awaitable; ``None`` without ``fn``."""
    if fn is None:
        global _warned_unused
        if trigger.client_context and not _warned_unused:
            _warned_unused = True
            log.warning(
                "a request carried a client context but create_app has no "
                "run_deps=; it is ignored (set run_deps to use it)"
            )
        return None
    out = fn(trigger)
    if inspect.isawaitable(out):
        out = await out
    return out


def client_context_size(value: Mapping[str, JsonValue]) -> int:
    """Encoded size of a client context, as the size cap measures it."""
    return len(json.dumps(value, ensure_ascii=False).encode())
