"""The app ``test_elicitation_card.py`` drives: an agent whose MCP server (the
stdio stub of ``tests/plugins``) asks the user in the middle of a call, on a
model that answers each prompt in :data:`TURNS` with that call (anything
else, and every tool result: "Done.").

    python elicitation_app.py PORT DB
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from lovia import Agent
from lovia.parts import text_of
from lovia.plugins.mcp import MCP, MCPServerStdio
from lovia.testing import ScriptedProvider, call, text
from lovia.transcript import InputEntry
from lovia.web import Elicitations, create_app, serve

STUB = str(Path(__file__).parents[2] / "plugins" / "mcp_stub_server.py")

FORM = {
    "mode": "form",
    "message": "Which build should I test?",
    "requestedSchema": {
        "type": "object",
        "properties": {
            "version": {
                "type": "string",
                "title": "Version",
                "description": "Detected from the branch",
                "default": "1.4.2",
            },
            "env": {
                "type": "string",
                "title": "Environment",
                "enum": ["staging", "production"],
                "default": "staging",
            },
            "suites": {
                "type": "array",
                "title": "Suites",
                "items": {
                    "anyOf": [
                        {"const": "unit", "title": "Unit"},
                        {"const": "e2e", "title": "End to end"},
                    ]
                },
                "default": ["unit"],
            },
            "retries": {"type": "integer", "title": "Retries", "minimum": 0},
            "fail_fast": {"type": "boolean", "title": "Fail fast"},
        },
        "required": ["version"],
    },
}


def _ask(elicit: dict[str, Any]) -> Any:
    return call("stub__add", {"a": 1, "b": 2, "elicit": elicit})


def turns(port: str) -> dict[str, Any]:
    link = {
        "mode": "url",
        "message": "Sign in to continue.",
        "elicitationId": "1",
        # The app's own page: a link the test can open without the network.
        "url": f"http://127.0.0.1:{port}/healthz?state=8f3a",
    }
    nested = {
        "mode": "form",
        "message": "Where to?",
        "requestedSchema": {
            "type": "object",
            "properties": {"target": {"type": "object", "properties": {}}},
        },
    }
    return {"form": _ask(FORM), "link": _ask(link), "nested": _ask(nested)}


class ByPrompt(ScriptedProvider):
    """Answers a user message from its turns, and a tool's result plainly."""

    turns: dict[str, Any] = {}

    def _pop(self, input: list[Any]) -> Any:
        last = input[-1]
        if isinstance(last, InputEntry) and last.role == "user":
            return self.turns.get(text_of(last.content), text("Done."))
        return text("Done.")


def main(port: str, db: str) -> None:
    desk = Elicitations(timeout=600)
    model = ByPrompt([])
    model.turns = turns(port)
    server = MCPServerStdio(
        name="stub", command=sys.executable, args=[STUB], elicitation=desk.ask
    )
    agent = Agent(name="tester", model=model, plugins=[MCP(server)])
    app = create_app(agent, db_path=db, titles=False, elicitations=desk)
    serve(app, host="127.0.0.1", port=int(port))


if __name__ == "__main__":
    main(*sys.argv[1:3])
