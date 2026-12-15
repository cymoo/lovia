"""lovia - a lightweight and elegant async agent framework.

Typical use::

    from lovia import Agent, Runner, tool

    @tool
    async def add(a: int, b: int) -> int:
        '''Add two integers.'''
        return a + b

    agent = Agent(
        name="calc",
        instructions="You are a helpful calculator.",
        model="openai:gpt-5.5",
        tools=[add],
    )

    import asyncio
    result = asyncio.run(Runner.run(agent, "What is 2 + 3?"))
    print(result.output)
"""

from __future__ import annotations

from . import events
from .agent import Agent
from .checkpointer import CheckpointOptions
from .stores import SQLiteCheckpointer, SQLiteSession
from .parts import (
    FilePart,
    ImagePart,
    TextPart,
)
from .guardrails import Continue
from .exceptions import (
    BudgetExceeded,
    ContextOverflowError,
    GuardrailTripped,
    LoviaError,
    MaxTurnsExceeded,
    OutputValidationError,
    ProviderError,
    RunCancelled,
    RunSuspended,
    ToolError,
    UserError,
)
from .context import Compaction
from .hooks import AgentHooks
from .messages import (
    Message,
    Usage,
    assistant,
    system,
    user,
)
from .providers import ModelSettings, model_from_env
from .reliability import CancelToken, RetryPolicy, RunBudget
from .steering import Mailbox
from .run_context import RunContext
from .runtime.result import RunHandle, RunResult
from .runner import Runner
from .session import Segment, Session
from .transcript import TranscriptEntry
from .plugins import (
    MCP,
    Memory,
    Plugin,
    PluginInstance,
    Skills,
    Subagents,
    Todo,
)
from .tools import Tool, tool
from .approvals import Approval, Verdict
from .http_config import client_options
from .log_config import enable_logging

__all__ = [
    "Agent",
    "AgentHooks",
    "Approval",
    "BudgetExceeded",
    "CancelToken",
    "Message",
    "CheckpointOptions",
    "ContextOverflowError",
    "Compaction",
    "Continue",
    "GuardrailTripped",
    "ImagePart",
    "TranscriptEntry",
    "LoviaError",
    "Mailbox",
    "MaxTurnsExceeded",
    "MCP",
    "Memory",
    "ModelSettings",
    "FilePart",
    "OutputValidationError",
    "Plugin",
    "PluginInstance",
    "ProviderError",
    "RetryPolicy",
    "RunBudget",
    "RunCancelled",
    "RunSuspended",
    "RunContext",
    "RunHandle",
    "RunResult",
    "Runner",
    "SQLiteCheckpointer",
    "SQLiteSession",
    "Segment",
    "Session",
    "Skills",
    "Subagents",
    "TextPart",
    "Todo",
    "Tool",
    "ToolError",
    "Usage",
    "UserError",
    "Verdict",
    "assistant",
    "client_options",
    "enable_logging",
    "events",
    "model_from_env",
    "system",
    "tool",
    "user",
]

__version__ = "0.9.494"
