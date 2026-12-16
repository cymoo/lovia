"""Suggested next questions, written by the chat's own model as "ask links".

With ``create_app(followups=True)`` (or Settings → Assistant in ``lovia web``)
a chat's agent is told it may end an answer with a few questions as Markdown
links to ``#ask``; the page draws such links as chips and a click sends the
link's text as the user's next message. One linked to ``#ask!`` is the
recommended next step, drawn as the filled chip (the first, if the model marks
more). Nothing else changes: the links are
part of the answer, so streaming, history, copy and export need nothing.
"""

from __future__ import annotations

from typing import Any

from ..agent import Agent

ASK_LINKS = (
    "When the user would clearly want to ask something next, you may end your "
    "answer with up to three such questions as Markdown links to `#ask`, one per "
    "list item, in the user's own voice and language, each under 12 words: "
    "`- [How do I add auth?](#ask)`. They go in a list of their own, last in the "
    "answer, never mixed with other items. Link one to `#ask!` instead only when it is "
    "clearly the best next step, and never more than one. "
    "Clicking one sends it as their next message. "
    "Be sparing: add none after a greeting, a thank-you, a finished task with no "
    "real next step, or when you are asking the user something yourself. Never "
    "repeat a question already asked."
)


def _ask_links(_ctx: Any) -> str:
    return ASK_LINKS


def with_ask_links(agent: Agent[Any]) -> Agent[Any]:
    """``agent`` told it may end an answer with ask links."""
    return agent.with_instructions(_ask_links)
