"""Guardrails — checks with a veto over what enters a run and what it returns.

A guardrail is a callable, sync or async:

* **Input guardrails** are called as ``fn(message, ctx)``, once for each
  ``user`` message about to enter the transcript: the run's opening input, and
  every message a :class:`~lovia.steering.Mailbox` delivers later. A rejected
  message never reaches the model.
* **Output guardrails** are called as ``fn(output, ctx)`` with the run's final
  output. Use them to assert invariants the model can violate (e.g. "must
  mention a citation").

A guardrail rejects by returning a reason string (or ``True``), or by raising
:class:`GuardrailTripped`. ``None`` or ``False`` passes.

A guardrail decides; it does not rewrite. And it may be asked the same thing
twice (a run started over), so it should answer "is this acceptable now" and
keep no count.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any, Awaitable, Callable, Sequence, Union

from .exceptions import GuardrailTripped, RunCancelled
from .messages import Message
from .run_context import RunContext

logger = logging.getLogger(__name__)

GuardrailVerdict = Union[None, str, bool]
"""``None``, ``False`` or ``""`` passes; a non-empty string rejects with that
reason, ``True`` with a generic one."""

InputGuardrail = Callable[
    [Message, RunContext[Any]], "GuardrailVerdict | Awaitable[GuardrailVerdict]"
]
"""``fn(message, ctx)``: one new ``user`` message. ``message.origin`` says who
produced it; what was accepted before it is in ``ctx.entries``."""

OutputGuardrail = Callable[
    [Any, RunContext[Any]], "GuardrailVerdict | Awaitable[GuardrailVerdict]"
]
"""``fn(output, ctx)``: the run's final output, parsed."""

# What the sender is told when a guardrail broke instead of deciding: the
# exception's own text may quote the input it choked on.
_FAILED = "the input guardrail failed"


async def input_rejection(
    guardrails: Sequence[InputGuardrail], message: Message, ctx: RunContext[Any]
) -> str | None:
    """Why ``message`` may not enter the run, or ``None`` when it may.

    Fails closed: a guardrail that raises, or returns something outside its
    contract, rejects. :class:`~lovia.RunCancelled` passes through, and a stop
    issued while a guardrail was deciding wins over whatever it answered.
    """
    for guard in guardrails:
        reason = await _ask(guard, message, ctx)
        ctx.cancel_token.check()
        if reason is not None:
            return reason
    return None


async def _ask(
    guard: InputGuardrail, message: Message, ctx: RunContext[Any]
) -> str | None:
    """One input guardrail's answer: the reason it rejects, or ``None``."""
    try:
        verdict = guard(message, ctx)
        if inspect.isawaitable(verdict):
            verdict = await verdict
    except RunCancelled:
        raise
    except GuardrailTripped as exc:
        return str(exc) or "rejected"  # with its hint, if it gave one
    except Exception as exc:
        logger.warning(
            "guardrail.error: %s failed (%s); the message is rejected",
            getattr(guard, "__qualname__", guard),
            type(exc).__name__,
        )
        logger.debug("guardrail.error: traceback", exc_info=True)
        return _FAILED
    if verdict is None or verdict is False:
        return None
    if verdict is True:
        return "rejected"
    if isinstance(verdict, str):
        return verdict or None
    logger.warning(
        "guardrail.error: %s returned %s, not a reason or None; "
        "the message is rejected",
        getattr(guard, "__qualname__", guard),
        type(verdict).__name__,
    )
    return _FAILED


async def _run_guardrail(
    guard: OutputGuardrail,
    arg: Any,
    ctx: RunContext[Any],
    *,
    kind: str,
) -> None:
    """Execute a guardrail; raise :class:`GuardrailTripped` on violation."""
    verdict = guard(arg, ctx)
    if inspect.isawaitable(verdict):
        verdict = await verdict
    if not verdict:
        return
    if verdict is True:
        raise GuardrailTripped(f"{kind} guardrail rejected the value")
    raise GuardrailTripped(f"{kind} guardrail: {verdict}")


async def check_output_guardrails(
    guardrails: Sequence[OutputGuardrail], output: Any, ctx: RunContext[Any]
) -> None:
    for g in guardrails:
        await _run_guardrail(g, output, ctx, kind="output")
