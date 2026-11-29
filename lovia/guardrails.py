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
:class:`GuardrailTripped`. ``None`` or ``False`` passes. An output guardrail
has a third answer, :class:`Continue`: not acceptable yet, here is why — and
the run goes back to the model with that.

A guardrail decides; it does not rewrite. And it may be asked the same thing
twice (a run started over), so it should answer "is this acceptable now" and
keep no count.
"""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Continue:
    """An output guardrail's "not done yet": send the run back to the model.

    ``feedback`` is handed to the model as a message of the runner's own
    (``origin="runtime"``), and the run goes on from there — "2 tests still
    fail: …". It is a real transcript entry: the Session keeps it. An agent
    allows :attr:`~lovia.Agent.output_continue_limit` such rounds a run;
    asking for more is a rejection.

    ``required=False`` asks only if the run can go on: when it has no such
    round or no turn left, the answer stands instead. For a check that would
    rather let an answer through than be what ends the run.
    """

    feedback: str
    required: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.feedback, str) or not self.feedback.strip():
            raise ValueError("Continue needs the feedback to give the model")


OutputGuardrail = Callable[
    [Any, RunContext[Any]],
    "GuardrailVerdict | Continue | Awaitable[GuardrailVerdict | Continue]",
]
"""``fn(output, ctx)``: the run's final output, parsed — an ``output_type``
object when the agent has one, else the text. Besides a verdict it may return
:class:`Continue`."""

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


async def output_verdict(
    guardrails: Sequence[OutputGuardrail], output: Any, ctx: RunContext[Any]
) -> list[Continue]:
    """Put ``output`` to the output guardrails, in order.

    Raises :class:`GuardrailTripped` at the first that rejects — and for one
    that raises anything else, or answers outside its contract: it fails
    closed. Otherwise returns the :class:`Continue` requests, none when every
    guardrail passed. A rejection outranks a request to continue, whichever
    came first.
    """
    requests: list[Continue] = []
    for guard in guardrails:
        try:
            verdict = guard(output, ctx)
            if inspect.isawaitable(verdict):
                verdict = await verdict
        except (RunCancelled, GuardrailTripped):
            raise
        except Exception as exc:
            logger.warning(
                "guardrail.error: %s failed (%s); the output is rejected",
                getattr(guard, "__qualname__", guard),
                type(exc).__name__,
            )
            raise GuardrailTripped("the output guardrail failed") from exc
        ctx.cancel_token.check()
        if verdict is None or verdict is False:
            continue
        if isinstance(verdict, Continue):
            requests.append(verdict)
        elif verdict is True:
            raise GuardrailTripped("output guardrail rejected the value")
        elif isinstance(verdict, str):
            if verdict:
                raise GuardrailTripped(f"output guardrail: {verdict}")
        else:
            raise GuardrailTripped(
                "the output guardrail failed",
                hint=(
                    f"{getattr(guard, '__qualname__', guard)} returned "
                    f"{type(verdict).__name__}; return a reason, Continue(...) "
                    "or None."
                ),
            )
    return requests
