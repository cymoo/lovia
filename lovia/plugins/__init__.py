"""Plugins: declarative, additive capability bundles attached to an Agent.

A :class:`Plugin` contributes tools, system-prompt instructions, per-turn view
injectors, event observers (hooks), and input/output guardrails to a run. The
runner activates each once per run via the async :meth:`Plugin.setup`, and tears down any resources via
:attr:`PluginInstance.aclose` when the run ends.

Built-in plugins live in this package.
"""

from __future__ import annotations

from .base import Plugin, PluginInstance, ViewInjector
from .mcp import MCP, MCPServerStdio, MCPServerStreamableHTTP
from .memory import (
    Doc,
    Embedder,
    FileNotesStore,
    Fusable,
    Hit,
    HybridIndex,
    Index,
    KeywordIndex,
    Memory,
    NotesStore,
    OpenAIEmbedder,
    VectorIndex,
)
from .skills import (
    DirectorySkillSource,
    Skill,
    SkillCatalog,
    SkillFilter,
    SkillMetadata,
    SkillNotFoundError,
    SkillSource,
    Skills,
    SkillsError,
)
from .subagents import (
    ChildSpec,
    DeliverFn,
    ForkSeed,
    RunChildFn,
    SubagentMessage,
    SubagentReport,
    Subagents,
)
from .todo import (
    Todo,
    TodoItem,
    TodoList,
    TodoStatus,
    render_todos,
    todos_from_entries,
)

__all__ = [
    "Plugin",
    "PluginInstance",
    "ViewInjector",
    "MCP",
    "MCPServerStdio",
    "MCPServerStreamableHTTP",
    "Doc",
    "Embedder",
    "FileNotesStore",
    "Fusable",
    "Hit",
    "HybridIndex",
    "Index",
    "KeywordIndex",
    "Memory",
    "NotesStore",
    "OpenAIEmbedder",
    "VectorIndex",
    "DirectorySkillSource",
    "Skill",
    "SkillCatalog",
    "SkillFilter",
    "SkillMetadata",
    "SkillNotFoundError",
    "SkillSource",
    "Skills",
    "SkillsError",
    "ChildSpec",
    "DeliverFn",
    "ForkSeed",
    "RunChildFn",
    "SubagentMessage",
    "SubagentReport",
    "Subagents",
    "Todo",
    "TodoItem",
    "TodoList",
    "TodoStatus",
    "render_todos",
    "todos_from_entries",
]
