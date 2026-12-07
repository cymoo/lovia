"""Agent-as-tool: wrap an agent as a tool another agent can call.

The parent agent calls it with a free-form prompt and gets the child's final
output back. The child runs in its own sub-loop and does not see the parent's
history.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from .messages import user
from .reliability import DEFAULT_MAX_TURNS
from .types import JsonObject
from .tools import Tool

if TYPE_CHECKING:
    from .agent import Agent
    from .run_context import RunContext
    from .reliability import RetryPolicy, RunBudget
    from .context.policy import ContextPolicy


# Provider tool-name grammars cap length at 64 (OpenAI and Anthropic both
# enforce ``^[a-zA-Z0-9_-]{1,64}$``); generated names must fit under it.
_TOOL_NAME_MAX = 64


def agent_as_tool(
    agent: "Agent[Any]",
    *,
    name: str | None = None,
    description: str | None = None,
    max_turns: int = DEFAULT_MAX_TURNS,
    budget: "RunBudget | None" = None,
    retry: "RetryPolicy | None" = None,
    context_policy: "ContextPolicy | None" = None,
    return_direct: bool = False,
) -> Tool:
    """Wrap ``agent`` as a tool callable by another agent.

    The wrapped agent runs as an isolated sub-runner; its result becomes the
    tool's return value (stringified by the runner as usual). Token usage
    from the sub-run is accumulated into the parent's :class:`Usage` so cost
    reports stay consistent.

    The execution-policy keywords (``max_turns``, ``budget``, ``retry``,
    ``context_policy``) are fixed here by the developer and forwarded to the
    sub-run; they are *not* exposed to the model, which only controls the
    free-form ``input``. ``retry`` and ``context_policy`` left as ``None``
    inherit the wrapped agent's own posture, exactly like a direct
    :meth:`Runner.run`. Bound ``max_turns`` especially: a delegated sub-agent
    loops on its own, and the run default is generous. The sub-run inherits the
    parent's ``deps`` and accumulates into its :class:`Usage` automatically.
    ``budget`` is copied per invocation, so its limits (``max_seconds``,
    ``max_tool_calls``, ...) apply to each sub-run individually rather than
    accumulating across every call of this tool. ``return_direct=True`` makes
    the sub-run's answer the parent run's answer (see :func:`~lovia.tool`).

    The sub-run also inherits the parent's ``cancel_token``: cancellation is
    cooperative, so while the parent is blocked awaiting this sub-run only the
    child is checking the token. Sharing the instance lets a ``cancel()`` trip
    the child at its next turn boundary; the resulting :class:`RunCancelled`
    propagates straight up through the tool call and terminates the parent run.
    The parent's tracer is inherited the same way, so the sub-run's spans join
    the parent's trace.

    The parent's ``mailbox`` is deliberately *not* inherited — the asymmetry
    with ``cancel_token`` is intentional. Cancellation is a broadcast, but an
    injected message is addressed to one conversation, and ``drain()`` is
    destructive: a shared instance would let whichever run reaches a turn
    boundary first steal messages meant for the other. The sub-run gets its own
    runner-created mailbox, reachable from its tools and hooks as
    ``ctx.mailbox``.
    """
    tool_name = name or "ask_" + _slug(agent.name, max_len=_TOOL_NAME_MAX - len("ask_"))
    tool_desc = (
        description or f"Delegate a task to the {agent.name} agent and get its answer."
    )

    async def invoke(args: dict[str, Any], ctx: "RunContext[Any]") -> Any:
        # Imported here to avoid a circular import at module load time.
        from .runner import Runner

        prompt = args.get("input") or ""
        result = await Runner.run(
            agent,
            [user(prompt, origin="agent")],  # the parent model wrote it
            deps=ctx.deps,
            max_turns=max_turns,
            # A fresh copy per invocation: RunBudget carries internal state
            # (its wall-clock start, the tool-call count) that must not leak
            # from one sub-run into the next. ``replace`` re-inits, so the
            # ``init=False`` counters reset while the configured limits copy.
            budget=replace(budget) if budget is not None else None,
            cancel_token=ctx.cancel_token,
            retry=retry,
            context_policy=context_policy,
            # Inherit the parent's tracer so the sub-run's spans join the
            # same trace instead of vanishing into a NoopTracer.
            tracer=ctx._tracer,
            _parent_usage=ctx.usage,
        )
        return result.output

    parameters: JsonObject = {
        "type": "object",
        "properties": {
            "input": {
                "type": "string",
                "description": "The task or question to forward to the agent.",
            }
        },
        "required": ["input"],
        "additionalProperties": False,
    }

    return Tool(
        name=tool_name,
        description=tool_desc,
        parameters=parameters,
        invoke=invoke,
        return_direct=return_direct,
    )


def _slug(s: str, *, max_len: int = _TOOL_NAME_MAX) -> str:
    """Make a string safe to use as a provider-legal tool name.

    Tool-name grammars are ASCII-only and length-capped at every major
    provider (OpenAI enforces ``^[a-zA-Z0-9_-]{1,64}$``), so non-ASCII
    characters are dropped rather than passed through — ``str.isalnum`` alone
    would keep e.g. CJK characters and produce a name the provider rejects
    with a 400. A name with nothing to keep falls back to a stable digest, and
    one longer than ``max_len`` is truncated with a digest suffix — either way
    distinct agents still get distinct tool names; set ``as_tool(name=...)``
    for a readable override (the tool description carries the original agent
    name either way).

    ``max_len`` bounds the slug itself: callers subtract their prefix
    (``ask_``) from the provider's 64-char cap.
    """
    out = []
    for ch in s.lower():
        if ch.isascii() and (ch.isalnum() or ch == "_"):
            out.append(ch)
        elif ch in (" ", "-"):
            out.append("_")
    slug = "".join(out)
    if not slug:
        if not s:
            return "agent"
        digest = hashlib.sha256(s.encode("utf-8")).hexdigest()[:8]
        return f"agent_{digest}"
    if len(slug) > max_len:
        # Digest the full original name so two long names that share a
        # truncated prefix still map to distinct tool names.
        digest = hashlib.sha256(s.encode("utf-8")).hexdigest()[:8]
        slug = f"{slug[: max_len - 9]}_{digest}"
    return slug
