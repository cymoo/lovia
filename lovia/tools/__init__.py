"""Tools: the :class:`Tool` type, the ``@tool`` decorator, and built-ins.

Infrastructure (defining and running tools) lives in :mod:`lovia.tools.base`;
the built-in tools live in their own modules and are re-exported here. The
workspace file/shell tools read the active session from
``RunContext.workspace`` — configure ``Agent(plugins=[Workspace.local(...)])``
and they are added to the agent automatically.
"""

from __future__ import annotations

from .base import Tool, output_limit, tool
from .fence import FENCE_NOTE, fence
from .human import HumanChannel, ask_human
from .page import HttpReader, Page, PageImage, PageReader, web_fetch
from .progress import progress_reporter
from .recall import recall_tool_result
from .search import SearchResult, WebSearch, web_search
from .time import current_date, now

__all__ = [
    "FENCE_NOTE",
    "HttpReader",
    "HumanChannel",
    "Page",
    "PageImage",
    "PageReader",
    "SearchResult",
    "Tool",
    "WebSearch",
    "ask_human",
    "current_date",
    "fence",
    "now",
    "output_limit",
    "progress_reporter",
    "recall_tool_result",
    "tool",
    "web_fetch",
    "web_search",
]
