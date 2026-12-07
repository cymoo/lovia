"""The app ``test_return_direct.py`` drives: ``return_direct`` tools on a
model that answers each prompt in :data:`TURNS` with its one call (anything
else: "Done.").

    python return_direct_app.py PORT DB
"""

from __future__ import annotations

import sys
from dataclasses import replace
from typing import Any

from lovia import Agent, tool
from lovia.parts import text_of
from lovia.testing import ScriptedProvider, call, text
from lovia.transcript import InputEntry
from lovia.web import create_app, serve, ui_result

ANSWER = (
    "## Clause 7\n\nQuokkas are **exempt**.\n\n"
    "```python\nprint('quokka')\n```\n\n[Which animals are not?](#ask)"
)


@tool(return_direct=True)
def clause(n: int) -> str:
    """A contract clause, verbatim."""
    return ANSWER


@tool(return_direct=True)
def exempt_table() -> str:
    """The exempt animals, as a table."""
    return ui_result("table", {"columns": ["animal"], "rows": [["quokka"]]})


TURNS = {
    "with filler": replace(call("clause", {"n": 7}), content="Let me look."),
    "bare": call("clause", {"n": 7}),
    "table": call("exempt_table", {}),
}


class ByPrompt(ScriptedProvider):
    """Answers the run's last user message from :data:`TURNS`."""

    def _pop(self, input: list[Any]) -> Any:
        asked = next(
            e for e in reversed(input) if isinstance(e, InputEntry) and e.role == "user"
        )
        return TURNS.get(text_of(asked.content), text("Done."))


def main(port: str, db: str) -> None:
    agent = Agent(name="docs", model=ByPrompt([]), tools=[clause, exempt_table])
    serve(create_app(agent, db_path=db, titles=False), host="127.0.0.1", port=int(port))


if __name__ == "__main__":
    main(*sys.argv[1:3])
