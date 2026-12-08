"""The app ``test_shell_output.py`` drives: a ``shell`` tool that writes a
line every tenth of a second, as the workspace's shell reports its output,
until the test creates ``ROOT/release``.

    python shell_output_app.py PORT DB ROOT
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
    async def shell(command: str, description: str = "") -> str:
        """Run a shell command."""
        report = progress_reporter()
        out = "\x1b[32mcollecting\x1b[0m\n"
        n = 0
        while not release.exists():
            n += 1
            out += f"tests/test_{n}.py PASSED\n"
            report(out)
            await asyncio.sleep(0.1)
        return out + f"=== {n} passed ==="

    provider = ScriptedProvider(
        [
            call("shell", {"command": "pytest -v", "description": "Run the tests"}),
            text("Done."),
        ]
    )
    agent = Agent(name="tester", model=provider, tools=[shell])
    serve(create_app(agent, db_path=db, titles=False), host="127.0.0.1", port=int(port))


if __name__ == "__main__":
    main(*sys.argv[1:])
