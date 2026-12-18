"""What MCP servers ask the user in the middle of a tool call, as cards in
the chat: the web side of ``MCPServer(elicitation=...)``.

:meth:`Elicitations.ask` is the handler. It shows the request in the chat of
the run it comes from (an ``elicitation`` frame) and waits for
``POST /api/chat/elicit``; however the wait ends, an ``elicitation_resolved``
frame says so. A stop needs no word from the supervisor: the MCP plugin
cancels the handler when the call ends, and the same ``finally`` closes the
card.

Nothing is suspended and nothing is stored. A request nobody answers within
``timeout`` seconds is answered ``cancel``: the server's tool returns what it
makes of that, and the model goes on. What the user filled in goes to the
server only — into no frame, log or transcript.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from ..plugins.mcp import Elicitation, ElicitationAnswer
from ..run_context import RunContext
from .sse import ElicitationAsked, ElicitationResolved

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingElicitation:
    """A request waiting for the user, in the chat ``session_id``."""

    id: str
    session_id: str
    request: Elicitation


class Elicitations:
    """The requests waiting for an answer, for every chat of one app.

    Hand :meth:`ask` to the MCP servers and the object itself to
    :func:`~lovia.web.create_app`::

        desk = Elicitations()
        agent = Agent(..., plugins=[MCP(MCPServerStdio(..., elicitation=desk.ask))])
        app = create_app(agent, elicitations=desk)

    ``timeout`` is how many seconds a request waits before it is answered
    ``cancel``; ``None`` waits as long as its tool call does.
    """

    def __init__(self, *, timeout: float | None = None) -> None:
        self.timeout = timeout
        # Set by the app that serves the cards: sends a frame to a chat.
        self.publish: (
            Callable[[str, ElicitationAsked | ElicitationResolved], None] | None
        ) = None
        self._waiting: dict[
            str, tuple[PendingElicitation, asyncio.Future[ElicitationAnswer]]
        ] = {}

    async def ask(
        self, request: Elicitation, ctx: RunContext[Any] | None
    ) -> ElicitationAnswer:
        """The handler: show ``request`` in its run's chat, wait for the answer."""
        session_id = ctx.session_id if ctx is not None else None
        if self.publish is None or not session_id:
            log.warning(
                "elicitation from MCP server %r has no chat to be shown in; "
                "answered 'cancel'. Pass elicitations= to create_app, and use "
                "its ask for runs the app serves.",
                request.server,
            )
            return "cancel"
        if request.url and urlsplit(request.url).scheme not in ("http", "https"):
            log.warning(
                "MCP server %r asked to open a link that is not http(s); "
                "answered 'cancel'",
                request.server,
            )
            return "cancel"
        pending = PendingElicitation(uuid.uuid4().hex, session_id, request)
        answered: asyncio.Future[ElicitationAnswer] = (
            asyncio.get_running_loop().create_future()
        )
        self._waiting[pending.id] = (pending, answered)
        self.publish(
            session_id,
            ElicitationAsked(
                id=pending.id,
                server=request.server,
                message=request.message,
                schema=request.schema,
                url=request.url,
                timeout=self.timeout,
                expires_at=None if self.timeout is None else time.time() + self.timeout,
            ),
        )
        answer: ElicitationAnswer = "cancel"
        # Unless told otherwise the call ended first: a stop.
        cause: Literal["user", "timeout", "cancel"] = "cancel"
        try:
            answer = await asyncio.wait_for(answered, self.timeout)
            cause = "user"
        except asyncio.TimeoutError:
            cause = "timeout"
        finally:
            del self._waiting[pending.id]
            self.publish(
                session_id,
                ElicitationResolved(
                    id=pending.id,
                    action="accept" if isinstance(answer, Mapping) else answer,
                    cause=cause,
                ),
            )
        return answer

    def pending(self, session_id: str) -> list[PendingElicitation]:
        """The chat's requests still waiting, oldest first."""
        return [p for p, _ in self._waiting.values() if p.session_id == session_id]

    def resolve(self, session_id: str, id: str, answer: ElicitationAnswer) -> bool:
        """Answer the chat's request ``id``. ``False`` when none waits."""
        found = self._waiting.get(id)
        if found is None or found[0].session_id != session_id or found[1].done():
            return False
        found[1].set_result(answer)
        return True


__all__ = ["Elicitations", "PendingElicitation"]
