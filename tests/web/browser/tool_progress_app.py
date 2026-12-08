"""The app ``test_tool_progress.py`` drives: a ``build`` tool that reports
progress, then keeps reporting the same until the test creates
``ROOT/release``.

    python tool_progress_app.py PORT DB ROOT
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from lovia import Agent, tool
from lovia.testing import ScriptedProvider, call, text
from lovia.tools import progress_reporter
from lovia.web import create_app, serve


def main(port: str, db: str, root: str) -> None:
    release = Path(root) / "release"

    @tool
    async def build() -> str:
        """Build the project."""
        report = progress_reporter()
        report("resolving", 1, 4)
        await asyncio.sleep(0.6)
        while not release.exists():
            # The same report again and again: each one redraws the card.
            report("compiling 12 files\nlinking app", 3, 4)
            await asyncio.sleep(0.1)
        return "built"

    provider = ScriptedProvider([call("build", {}), text("Built.")])
    agent = Agent(name="builder", model=provider, tools=[build])
    serve(create_app(agent, db_path=db, titles=False), host="127.0.0.1", port=int(port))


if __name__ == "__main__":
    main(*sys.argv[1:])
