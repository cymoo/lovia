"""Plugins: declarative, additive capability bundles attached to an Agent.

A :class:`Plugin` contributes tools, system-prompt instructions, per-turn view
injectors, event observers (hooks), and input/output guardrails to a run. The
runner activates each once per run via the async :meth:`Plugin.setup`, and tears down any resources via
:attr:`PluginInstance.aclose` when the run ends.

Built-in plugins live in this package. What it exports is the covered surface;
each plugin's extension seams (Memory's index and notes store, Skills' sources,
Subagents' ``run_child``) are importable from its own submodule and may change
in any release.
"""

from __future__ import annotations

from .base import Plugin, PluginInstance
from .mcp import MCP, MCPServerStdio, MCPServerStreamableHTTP
from .memory import Embedder, Memory, OpenAIEmbedder
from .skills import SkillMetadata, SkillNotFoundError, Skills, SkillsError
from .subagents import SubagentMessage, SubagentReport, Subagents
from .todo import Todo, TodoItem, todos_from_entries

__all__ = [
    "Plugin",
    "PluginInstance",
    "MCP",
    "MCPServerStdio",
    "MCPServerStreamableHTTP",
    "Embedder",
    "Memory",
    "OpenAIEmbedder",
    "SkillMetadata",
    "SkillNotFoundError",
    "Skills",
    "SkillsError",
    "SubagentMessage",
    "SubagentReport",
    "Subagents",
    "Todo",
    "TodoItem",
    "todos_from_entries",
]
