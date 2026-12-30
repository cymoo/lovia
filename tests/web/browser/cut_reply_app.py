"""The app ``test_cut_reply.py`` drives: a model whose replies are cut at the
output limit, after some text, while reasoning, or before anything (the prompt
says which); any other prompt is answered whole.

    python cut_reply_app.py PORT DB
"""

from __future__ import annotations

import sys
from dataclasses import replace
from typing import Any

from lovia import Agent
from lovia.parts import text_of
from lovia.testing import ScriptedProvider, text
from lovia.transcript import InputEntry
from lovia.web import create_app, serve

CUT = {
    "partial": text("Half an answ"),
    "thinking": text("", reasoning="Still weighing it."),
    "nothing": text(""),
}


class ByPrompt(ScriptedProvider):
    """Answers the last message the user typed, whatever the runner sent since."""

    def _pop(self, input: list[Any]) -> Any:
        asked = next(
            text_of(e.content)
            for e in reversed(input)
            if isinstance(e, InputEntry) and e.role == "user" and e.origin == "user"
        )
        if asked in CUT:
            return replace(CUT[asked], finish_reason="length")
        return text("Whole.")


def main(port: str, db: str) -> None:
    agent = Agent(name="cut", model=ByPrompt([]))
    serve(create_app(agent, db_path=db, titles=False), host="127.0.0.1", port=int(port))


if __name__ == "__main__":
    main(*sys.argv[1:3])
