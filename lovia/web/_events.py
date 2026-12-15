"""Following ``GET /api/events`` as a client: reconnecting, read as pairs.

A client of the public HTTP API only, like :mod:`lovia.web.bridge`, which
uses it too: any ``httpx.AsyncClient`` signed in to a lovia server will do.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx

log = logging.getLogger(__name__)

#: The follower's own signals, never the server's: a stream (re)connected,
#: and a connected one ended.
OPEN, CLOSE = "open", "close"


async def _sse(response: httpx.Response) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    event = ""
    async for line in response.aiter_lines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:") and event:
            try:
                data = json.loads(line[5:])
            except ValueError:
                continue
            if isinstance(data, dict):
                yield event, data


async def follow(
    api: httpx.AsyncClient, retry: float = 2.0
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """``(name, data)`` of each lifecycle event, between an ``open`` at each
    (re)connection and a ``close`` when that stream ends. A refused
    connection or an error status is tried again ``retry`` seconds later,
    for as long as ``api`` is open."""
    while not api.is_closed:
        connected = False
        try:
            async with api.stream("GET", "/api/events") as res:
                if res.is_success:
                    connected = True
                    yield OPEN, {}
                    async for event, data in _sse(res):
                        yield event, data
        except httpx.HTTPError as exc:
            log.debug("lost the server's events: %s", type(exc).__name__)
        if connected:
            yield CLOSE, {}
        await asyncio.sleep(retry)
