"""Production-reliability primitives: budgets, retries, cancellation.

These types are small intentionally — they describe policies that the runner
honors at well-defined points (between turns, before a tool call, around a
provider stream). They are independent: each can be used without the others.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, TypeVar

from .exceptions import BudgetExceeded, ProviderError, RunCancelled
from .messages import Usage

_T = TypeVar("_T")

logger = logging.getLogger(__name__)

# Every run's turn cap unless its caller sets one: Runner, as_tool, Subagents,
# and the web server all default to this one number.
DEFAULT_MAX_TURNS = 200


@dataclass
class RunBudget:
    """Hard limits on a single run.

    The runner checks the budget *between* model turns and at each tool
    call's preflight (before it is dispatched). Tools and model calls that
    are already in flight when the budget trips are allowed to finish — under
    parallel tool execution a trip stops *dispatching* further calls and
    drains the in-flight ones to completion; the check happens at the next
    safe point.

    ``max_tool_calls`` counts every *requested* tool call — including ones the
    runner rejects (unknown tool, malformed arguments, denied approval), not
    just those that actually execute.

    Any limit set to ``None`` is unconstrained. ``max_seconds`` measures wall
    clock from the first :meth:`check` call.

    A run resumed from its checkpoint keeps counting where it stopped: the
    runner seeds the budget (:meth:`resume`) with the run's tool calls so far
    and its running time, which leaves out time spent suspended between legs.
    Tokens carry over too, through the run's restored usage.

    An instance carries single-run state (the wall-clock start, the tool-call
    count): create a fresh budget per run rather than reusing one across runs,
    or its clock and counters carry over. :func:`~lovia.agent_tool.agent_as_tool`
    copies the budget it was given per invocation for exactly this reason.
    """

    max_input_tokens: int | None = None
    """Cap on cumulative input tokens; ``None`` = unconstrained."""

    max_output_tokens: int | None = None
    """Cap on cumulative output tokens; ``None`` = unconstrained."""

    max_total_tokens: int | None = None
    """Cap on cumulative input+output tokens; ``None`` = unconstrained."""

    max_tool_calls: int | None = None
    """Cap on *requested* tool calls, rejected ones included; ``None`` =
    unconstrained."""

    max_seconds: float | None = None
    """Wall-clock cap, measured from the first check; ``None`` =
    unconstrained."""

    _started_at: float | None = field(default=None, init=False, repr=False)
    _tool_calls: int = field(default=0, init=False, repr=False)
    # Seconds run before this clock started: earlier legs of a resumed run.
    _carried: float = field(default=0.0, init=False, repr=False)

    def record_tool_call(self) -> None:
        self._tool_calls += 1

    def resume(self, *, tool_calls: int, elapsed: float) -> None:
        """Continue a resumed run's count: ``tool_calls`` already made, and
        ``elapsed`` seconds already run, both charged against the limits.
        The clock still starts at the first :meth:`check`."""
        self._tool_calls = tool_calls
        self._carried = elapsed
        self._started_at = None

    @property
    def elapsed(self) -> float:
        """Seconds charged to ``max_seconds`` so far."""
        if self._started_at is None:
            return self._carried
        return self._carried + (time.monotonic() - self._started_at)

    def check(self, usage: Usage) -> None:
        """Raise :class:`BudgetExceeded` if any limit is exceeded."""
        now = time.monotonic()
        if self._started_at is None:
            self._started_at = now

        if (
            self.max_input_tokens is not None
            and usage.input_tokens > self.max_input_tokens
        ):
            raise BudgetExceeded(
                f"input tokens {usage.input_tokens} exceeds budget {self.max_input_tokens}"
            )
        if (
            self.max_output_tokens is not None
            and usage.output_tokens > self.max_output_tokens
        ):
            raise BudgetExceeded(
                f"output tokens {usage.output_tokens} exceeds budget {self.max_output_tokens}"
            )
        if (
            self.max_total_tokens is not None
            and usage.total_tokens > self.max_total_tokens
        ):
            raise BudgetExceeded(
                f"total tokens {usage.total_tokens} exceeds budget {self.max_total_tokens}"
            )
        if self.max_tool_calls is not None and self._tool_calls > self.max_tool_calls:
            raise BudgetExceeded(
                f"tool call count {self._tool_calls} exceeds budget {self.max_tool_calls}"
            )
        if self.max_seconds is not None:
            elapsed = self._carried + (now - self._started_at)
            if elapsed > self.max_seconds:
                raise BudgetExceeded(
                    f"elapsed {elapsed:.1f}s exceeds budget {self.max_seconds:.1f}s"
                )


@dataclass
class CancelToken:
    """A cancellation signal.

    Pass one to :meth:`Runner.run` and call :meth:`cancel` from any task or
    thread to request termination. Three things are cut at once: a model reply
    that is streaming (its request is closed, the turn leaves nothing, and
    its tokens go uncounted), a compaction (the summary being written is
    dropped, those made before it are kept), and asynchronous tool calls
    still running (no result; a resume settles them by ``Tool.idempotent``).
    Everything else stops at the next safe point, where the runner checks the
    token: between turns, before each model call, at each tool call's
    preflight, and after each completed tool result — raising
    :class:`RunCancelled`.
    """

    _cancelled: bool = field(default=False, init=False)
    _reason: str | None = field(default=None, init=False)
    # Told on the first cancel(). Each must be idempotent and safe to call
    # from any thread.
    _callbacks: list[Callable[[], None]] = field(
        default_factory=list, init=False, repr=False, compare=False
    )

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled

    @property
    def reason(self) -> str | None:
        """What :meth:`cancel` was given, if anything."""
        return self._reason

    def cancel(self, reason: str | None = None) -> None:
        first = not self._cancelled
        self._cancelled = True
        self._reason = reason
        if first:
            for fn in list(self._callbacks):
                try:
                    fn()
                except Exception:  # cancel() never fails because of a listener
                    logger.exception("cancel_token: a cancel callback failed")

    def _on_cancel(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Call ``fn`` on the first :meth:`cancel` (now, if that has been);
        returns what unregisters it. Registered before the check, so a
        cancel() racing in from another thread is never missed — ``fn`` may
        then run twice."""
        self._callbacks.append(fn)
        if self._cancelled:
            fn()

        def remove() -> None:
            with contextlib.suppress(ValueError):
                self._callbacks.remove(fn)

        return remove

    def check(self) -> None:
        if self._cancelled:
            msg = self._reason or "run cancelled"
            raise RunCancelled(msg)


# A predicate deciding whether an exception is worth retrying. Provider
# adapters mark deterministic failures as ``retryable=False``.
RetryPredicate = Callable[[BaseException], bool]


def _default_retry_on(exc: BaseException) -> bool:
    return isinstance(exc, ProviderError) and exc.retryable is not False


# Frozen: instances are shared (they are the default value of several
# ``retry=`` parameters), so the policy must stay immutable.
@dataclass(frozen=True)
class RetryPolicy:
    """Exponential-backoff retry policy applied around provider calls.

    The runner retries each call to :meth:`Provider.stream` according to this
    policy. By default (``restart_on_partial=True``) it also recovers from
    errors that strike **after** streaming has begun, using *replace*
    semantics: the partial output is discarded (the runner emits
    :class:`~lovia.events.OutputDiscarded`) and the turn is re-streamed from
    scratch. Streamed deltas are provisional until
    :class:`~lovia.events.ModelCallCompleted`; only then is the assistant turn
    durable. Set ``restart_on_partial=False`` to keep the conservative behavior
    where a mid-stream error propagates immediately rather than re-streaming.

    ``retry_on`` decides which exceptions are transient. ``backoff_base`` and
    ``backoff_max`` define the exponential schedule; a small jitter is added
    so concurrent retries don't synchronize.

    ``max_attempts`` is the total number of calls to :meth:`Provider.stream`
    (the first call counts as attempt 1), so ``max_attempts=4`` means at most
    three retries and ``max_attempts=1`` disables retrying.

    The defaults lean patient — network blips, timeouts, and 429s are routine
    for long-running agents: 5 attempts with a jittered ~1s/2s/4s/8s schedule,
    capped at 30s per wait. Interactive callers that prefer failing fast can
    tighten per agent (``Agent(retry=RetryPolicy(max_attempts=2))``) or per
    run.
    """

    max_attempts: int = 5
    """Total calls to ``Provider.stream`` (the first counts as attempt 1):
    ``5`` means at most four retries; ``1`` disables retrying."""

    restart_on_partial: bool = True
    """Also recover from errors after streaming began, discarding the partial
    output (an ``OutputDiscarded`` event) and re-streaming the turn. ``False``
    propagates mid-stream errors immediately."""

    backoff_base: float = 1.0
    """First-retry delay in seconds; doubles each retry (±50% jitter)."""

    backoff_max: float = 30.0
    """Ceiling on any single backoff delay, in seconds."""

    retry_on: RetryPredicate = field(default=_default_retry_on)
    """Predicate deciding which exceptions are transient."""

    sleep: Callable[[float], Awaitable[None]] = field(default=asyncio.sleep)
    """Sleep function — override in tests to skip real waiting."""

    def backoff_delay(self, attempt: int) -> float:
        """Jittered exponential delay before retrying after ``attempt`` failures."""
        delay = min(self.backoff_max, self.backoff_base * (2 ** (attempt - 1)))
        return float(delay * (0.5 + random.random()))


async def finish(aw: Awaitable[_T]) -> _T:
    """Await ``aw``; a cancelled caller first waits for it to end, then the
    cancellation propagates.

    For a write handed to a thread, often under a lock: the thread can't be
    stopped, so walking away would release the lock while it still writes.
    Cancellations that arrive during that wait are absorbed by it.
    """
    task = asyncio.ensure_future(aw)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait([task])
        if not task.cancelled():
            task.exception()  # retrieved: the cancellation is what propagates
        raise
