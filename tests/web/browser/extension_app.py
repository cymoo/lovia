"""The app ``test_extensions.py`` drives: example 33's extension script and
template (``examples/web_extensions``) on an agent whose model is never
called, with one chat already answered through ``search_docs``.

    python extension_app.py PORT DB
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from lovia import Agent, tool
from lovia.testing import ScriptedProvider
from lovia.transcript import (
    AssistantTextEntry,
    InputEntry,
    ToolCallEntry,
    ToolResultEntry,
)
from lovia.web import ChatUI, create_app, serve
from lovia.web.store import ChatStore

CHAT = "d" * 32
HIT = {
    "title": "Rotating API keys",
    "url": "https://example.com/docs/keys#rotate",
    "snippet": "Create the new key, then revoke the old.",
}


@tool
def search_docs(query: str) -> str:
    """Search the documentation.

    Args:
        query: What to look for.
    """
    return json.dumps({"results": [HIT]})


async def _seed(store: ChatStore) -> None:
    entries = [
        InputEntry(role="user", content="How do I rotate an API key?"),
        ToolCallEntry(
            call_id="c1", name="search_docs", arguments='{"query": "rotate key"}'
        ),
        ToolResultEntry(call_id="c1", output=json.dumps({"results": [HIT]})),
        AssistantTextEntry(content="Create the new key, then revoke the old."),
    ]
    await store.session.append(CHAT, entries, run_id="run-docs")
    await store.upsert(CHAT, agent="docs", title="Rotating a key")


def main(port: str, db: str) -> None:
    store = ChatStore.sqlite(db)
    asyncio.run(_seed(store))
    agent = Agent(
        name="docs",
        instructions="Answer from the documentation.",
        model=ScriptedProvider([]),
        tools=[search_docs],
    )
    assets = Path(__file__).resolve().parents[3] / "examples" / "web_extensions"
    ui = ChatUI(assets=assets, scripts=["extension.js"], styles=["extension.css"])
    app = create_app(agent, store=store, ui=ui, titles=False)

    @app.get("/acme/docs")
    def docs() -> list[dict[str, str]]:
        return [{"slug": "keys-rotate", "title": HIT["title"], "snippet": "…"}]

    serve(app, host="127.0.0.1", port=int(port))


if __name__ == "__main__":
    main(*sys.argv[1:3])
