"""uvicorn's ``Server`` and ``run``, with what lovia's servers need of them.

A module of its own, imported where a server starts: uvicorn stays an import
on demand, and a ``--reload`` worker unpickles :class:`Server` from here.
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
from collections.abc import Callable
from contextlib import suppress

import uvicorn

# uvicorn's exit code when the app's own startup failed.
_STARTUP_FAILURE = 3


class Server(uvicorn.Server):
    """``on_start`` runs once the port is bound and the app started."""

    def __init__(
        self, config: uvicorn.Config, on_start: Callable[[], None] | None = None
    ) -> None:
        super().__init__(config)
        self.on_start = on_start

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        if self.started and self.on_start is not None:
            self.on_start()

    async def _wait_tasks_to_complete(self) -> None:
        # uvicorn ends this with asyncio's Server.wait_closed(), which on
        # Windows never returns once a reset connection has leaked its
        # transport (python/cpython#160429; no fix on 3.13). Its own
        # connections and tasks are done by then: allow a second, move on.
        servers, self.servers = self.servers, []
        try:
            await super()._wait_tasks_to_complete()
        finally:
            self.servers = servers
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(
                asyncio.gather(*(s.wait_closed() for s in servers)), 1
            )


def run(config: uvicorn.Config, on_start: Callable[[], None] | None = None) -> None:
    """``uvicorn.run`` on :class:`Server`, for a built config: one process,
    or a reloader restarting worker processes on code changes."""
    server = Server(config, on_start)
    try:
        with suppress(KeyboardInterrupt):
            if config.should_reload:
                from uvicorn.supervisors import ChangeReload

                sockets = [config.bind_socket()]
                ChangeReload(config, target=server.run, sockets=sockets).run()
            else:
                server.run()
    finally:
        if config.uds and os.path.exists(config.uds):
            os.remove(config.uds)
    if not server.started and not config.should_reload:
        sys.exit(_STARTUP_FAILURE)
