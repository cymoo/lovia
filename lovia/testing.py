"""Deterministic test doubles for agents, tests, and evals.

:class:`ScriptedProvider` behaves like a real :class:`~lovia.providers.Provider` but
replays pre-canned responses from a queue, so agent behavior can be exercised
offline, free, and reproducibly::

    from lovia import Agent
    from lovia.testing import ScriptedProvider, call, text

    agent = Agent(
        name="bot",
        model=ScriptedProvider([call("search", {"q": "tides"}), text("Done.")]),
    )

A turn of the script may be an exception, which that call raises::

    ScriptedProvider([ProviderError("Overloaded", retryable=True), text("ok")])

A scripted provider **pops a shared script** — it is neither repeat- nor
concurrency-safe. Build a fresh instance (and agent) per run.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any, AsyncIterator, Sequence

from .messages import AssistantTurn, Message, ToolCall, Usage
from .providers.base import ModelSettings
from .transcript import (
    EntryCompletedDelta,
    FinishDelta,
    ModelDelta,
    ReasoningDelta,
    ReasoningEntry,
    TextDelta,
    ToolCallDelta,
    TranscriptEntry,
    UsageDelta,
    entries_to_messages,
)


@dataclass
class _ScriptedTurn(AssistantTurn):
    """An :class:`AssistantTurn` that also carries scripted reasoning text."""

    reasoning: str | None = None


class ScriptedProvider:
    """Replay a list of pre-canned :class:`AssistantTurn` answers.

    A turn may be an exception instead: that call is recorded like any
    other, then raises it — a provider error, a context overflow.
    """

    name = "scripted"
    model: str | None = None
    supports_json_schema = False

    def __init__(self, script: Sequence[AssistantTurn | BaseException]) -> None:
        #: What each call was sent, flattened to chat-shaped :class:`Message`.
        self.calls: list[list[Message]] = []
        #: What each call was sent, as the :class:`TranscriptEntry` list
        #: itself (each entry a shallow copy): origins, parts and tool
        #: results exactly as a provider receives them.
        self.entries: list[list[TranscriptEntry]] = []
        self._script = list(script)

    def extend(self, turns: Sequence[AssistantTurn | BaseException]) -> None:
        """Add ``turns`` to the end of the script: what a test that is
        already running (a server, a long chat) answers next."""
        self._script.extend(turns)

    def _pop(self, input: list[TranscriptEntry]) -> AssistantTurn | BaseException:
        messages = entries_to_messages(input)
        self.calls.append([_copy(m) for m in messages])
        self.entries.append([copy.copy(e) for e in input])
        if not self._script:
            raise AssertionError("ScriptedProvider ran out of canned responses")
        return self._script.pop(0)

    async def stream(
        self,
        entries: list[TranscriptEntry],
        *,
        tools: list[dict[str, Any]] | None = None,
        response_format: dict[str, Any] | None = None,
        settings: ModelSettings | None = None,
    ) -> AsyncIterator[ModelDelta]:
        msg = self._pop(entries)
        if isinstance(msg, BaseException):
            raise msg
        # Reasoning streams first (matches Anthropic ordering).
        reasoning = getattr(msg, "reasoning", None)
        if reasoning:
            for ch in reasoning:
                yield ReasoningDelta(text=ch)
            yield EntryCompletedDelta(
                ReasoningEntry(content=reasoning, provider=self.name)
            )
        # Text streams character-by-character so consumers see multiple deltas.
        if msg.content:
            for ch in msg.content:
                yield TextDelta(text=ch)
        # Tool calls: emit the full assembled call as a single delta per index.
        for idx, tc in enumerate(msg.tool_calls):
            yield ToolCallDelta(
                index=idx, call_id=tc.id, name=tc.name, arguments=tc.arguments
            )
        yield UsageDelta(usage=msg.usage)
        yield FinishDelta(reason=msg.finish_reason)


def text(content: str, *, reasoning: str | None = None) -> AssistantTurn:
    """A scripted turn that answers with plain text."""
    return _ScriptedTurn(
        content=content,
        usage=Usage(input_tokens=1, output_tokens=1),
        reasoning=reasoning,
    )


def call(
    name: str, args: dict[str, Any], *, call_id: str | None = None
) -> AssistantTurn:
    """A scripted turn that requests one tool call."""
    return AssistantTurn(
        content=None,
        tool_calls=[
            ToolCall(
                id=call_id or f"call_{name}", name=name, arguments=json.dumps(args)
            )
        ],
        usage=Usage(input_tokens=1, output_tokens=1),
    )


def batch(
    *specs: "tuple[str, dict[str, Any]] | tuple[str, dict[str, Any], str]",
) -> AssistantTurn:
    """A scripted turn that requests several tool calls at once.

    Each spec is ``(name, args)`` or ``(name, args, call_id)``; ids default to
    ``call_<index>_<name>`` so duplicate tool names stay distinct.
    """
    tool_calls = []
    for idx, spec in enumerate(specs):
        name, args = spec[0], spec[1]
        call_id = spec[2] if len(spec) == 3 else f"call_{idx}_{name}"
        tool_calls.append(ToolCall(id=call_id, name=name, arguments=json.dumps(args)))
    return AssistantTurn(
        content=None,
        tool_calls=tool_calls,
        usage=Usage(input_tokens=1, output_tokens=1),
    )


def _copy(m: Message) -> Message:
    return Message(
        role=m.role,
        content=m.content,
        reasoning=m.reasoning,
        tool_calls=list(m.tool_calls),
        tool_call_id=m.tool_call_id,
        name=m.name,
        origin=m.origin,
    )


__all__ = ["ScriptedProvider", "batch", "call", "text"]
