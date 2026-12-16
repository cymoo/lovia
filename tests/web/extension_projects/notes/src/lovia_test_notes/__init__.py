"""A test extension: a tool that takes notes into ``ctx.data``, a route that
lists them, a page script, and a lifespan that follows the server's events.

``ctx.data / "fail"``, written by a test's ``prepare``, names the stage to
fail at: ``factory``, ``customize``, ``mount`` or ``lifespan``.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI

from lovia import Agent, Runner, tool
from lovia.web.extensions import Extension, ExtensionContext


def extension(ctx: ExtensionContext) -> Extension:
    fail = ctx.data / "fail"
    stage = fail.read_text("utf-8").strip() if fail.exists() else ""
    if stage == "factory":
        raise RuntimeError("the factory broke")
    notes = ctx.data / "notes.json"
    # What the lifespan saw of the server's events, this start.
    seen: list[str] = []

    def read() -> list[str]:
        return json.loads(notes.read_text("utf-8")) if notes.exists() else []

    @tool
    def notes_add_note(text: str) -> str:
        """Note ``text`` down."""
        notes.write_text(json.dumps([*read(), text]), "utf-8")
        return "noted"

    def customize(agent: Agent[Any]) -> Agent[Any]:
        if stage == "customize":
            raise ValueError("customize broke")
        return agent.clone(tools=[*agent.tools, notes_add_note])

    router = APIRouter()

    @router.get("/notes")
    async def list_notes() -> list[str]:
        return read()

    @router.get("/seen")
    async def list_seen() -> list[str]:
        return seen

    @router.post("/summary")
    async def summary() -> dict[str, str]:
        agent: Agent[None] = Agent(
            name="summary", instructions="Summarize the notes.", model=ctx.model()
        )
        result = await Runner.run(agent, "\n".join(read()))
        return {"summary": str(result.output)}

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if stage == "lifespan":
            raise RuntimeError("the lifespan broke")
        starts = ctx.data / "starts"
        count = int(starts.read_text("utf-8")) if starts.exists() else 0
        starts.write_text(str(count + 1), "utf-8")
        # Whether the server's port takes a connection yet, this start.
        url = ctx.api.base_url
        try:
            socket.create_connection((url.host, url.port), timeout=1).close()
            accepting = "yes"
        except OSError:
            accepting = "no"
        (ctx.data / "accepting").write_text(accepting, "utf-8")

        async def follow() -> None:
            async for name, _data in ctx.events(retry=0.1):
                seen.append(name)

        task = asyncio.create_task(follow())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    return Extension(
        static=Path(__file__).parent / "static",
        scripts=["notes.js"],
        router=router if stage != "mount" else "not a router",
        lifespan=lifespan,
        customize=customize,
    )
