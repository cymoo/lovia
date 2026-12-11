"""A reading list: the assistant saves links with a tool, a page lists them.

Shows three of an extension's fields: ``customize`` (a tool for the
assistant), ``router`` (the page's data, behind lovia's auth) and
``static`` + ``scripts`` (the page). Everything is kept in ``ctx.data``.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException

from lovia import tool
from lovia.web.extensions import Extension, ExtensionContext

Link = dict[str, str]


def extension(ctx: ExtensionContext) -> Extension:
    saved = ctx.data / "links.json"

    def load() -> list[Link]:
        return json.loads(saved.read_text()) if saved.exists() else []

    def store(links: list[Link]) -> None:
        saved.write_text(json.dumps(links, ensure_ascii=False, indent=2))

    @tool
    def save_for_later(url: str, title: str) -> str:
        """Save a link to the user's reading list, to read later."""
        # The page draws it as a link: nothing but http(s) gets that far.
        if not url.startswith(("http://", "https://")):
            raise ValueError("only http(s) links can be saved")
        store([*(x for x in load() if x["url"] != url), {"url": url, "title": title}])
        return f"Saved to the reading list: {title}"

    router = APIRouter()

    @router.get("/links")
    async def links() -> list[Link]:
        return load()

    @router.delete("/links")
    async def remove(url: str) -> list[Link]:
        links = load()
        kept = [x for x in links if x["url"] != url]
        if len(kept) == len(links):
            raise HTTPException(404, "not on the list")
        store(kept)
        return kept

    return Extension(
        static=Path(__file__).parent / "static",
        scripts=["view.js"],
        router=router,
        customize=lambda agent: agent.clone(tools=[*agent.tools, save_for_later]),
    )
