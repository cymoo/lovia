"""Result and handle types returned by runner entry points."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, AsyncIterator

from .. import events
from ..approvals import ApprovalChannel
from ..messages import Message, Usage
from ..reliability import CancelToken
from ..transcript import TranscriptEntry, entries_to_messages


@dataclass
class RunResult:
    """The terminal state of a completed run."""

    output: Any
    """The final answer: a ``str``, or an instance of the run's
    ``output_type``."""

    entries: list[TranscriptEntry]
    """**This run's own** transcript: the run's input plus everything it
    produced (assistant / reasoning / tool entries). It deliberately excludes the system prompt and prior session history, so it
    is the same whether the run finished fresh or was rebuilt from a
    checkpoint snapshot. For the *full* transcript, read
    ``RunContext.entries`` inside a hook, or ``Session.load()`` after the
    run."""

    usage: Usage
    """Cumulative token usage, agent-as-tool sub-runs included."""

    turns: int
    """Number of model turns the run took."""

    finish_reason: str | None = None
    """Provider-reported finish reason of the final model turn (``"stop"``,
    ``"length"``, ...) — check it to tell a complete answer from a
    ``max_tokens``-truncated one. ``None`` when the provider reported none, or
    on a replay of a completed checkpoint saved before 0.9.323."""

    last_input_tokens: int | None = None
    """Prompt size of the run's **final** model call — how full the context
    actually is, unlike :attr:`usage`'s ``input_tokens`` which sums the
    prompts of every call the run made. ``None`` when no call reported it."""

    direct: bool = False
    """Whether :attr:`output` is the run's last tool result, verbatim — a
    ``return_direct`` tool ended the run — rather than the model's text."""

    @property
    def messages(self) -> list[Message]:
        """Lossy message view derived from :attr:`entries`."""
        return entries_to_messages(self.entries)

    def __repr__(self) -> str:
        """Compact summary — the full ``entries`` list is too noisy to dump.

        Shows the output (truncated), turn count, and token totals so an
        interactive ``print(result)`` is informative without flooding the REPL.
        """
        # ``repr`` of the output handles both cases cleanly: a str renders
        # quoted ('hi'), a model/dataclass renders as its own repr (Brief(...)).
        shown = repr(self.output)
        if len(shown) > 80:
            shown = shown[:77] + "..."
        return (
            f"RunResult(output={shown}, turns={self.turns}, "
            f"tokens={self.usage.total_tokens})"
        )


class RunHandle:
    """Awaitable, async-iterable handle to a streamed run.

    Iteration is single-shot and **never raises for run failures**: every
    stream ends with exactly one terminal event —
    :class:`~lovia.events.RunCompleted` or :class:`~lovia.events.RunFailed` —
    and then stops. :meth:`result` returns the :class:`RunResult`, or raises
    the failure (:class:`~lovia.exceptions.RunCancelled`,
    :class:`~lovia.exceptions.BudgetExceeded`, ...), so the ``async for`` body
    stays free of try/except. Only ``asyncio`` task cancellation and other
    ``BaseException``\\ s still propagate through iteration.

    :meth:`cancel` requests cooperative cancellation without needing a
    pre-wired :class:`~lovia.CancelToken`.
    """

    def __init__(
        self,
        _stream: AsyncIterator[events.Event],
        approvals: ApprovalChannel,
        cancel_token: CancelToken,
    ) -> None:
        self._stream = _stream
        self._result: RunResult | None = None
        self._error: BaseException | None = None
        self._done = asyncio.Event()
        self._consumed = False
        self._cancel_token = cancel_token
        self.approvals = approvals

    def cancel(self, reason: str | None = None) -> None:
        """Request cancellation of this run.

        Same effect as cancelling the run's :class:`~lovia.CancelToken`: a
        model reply that is streaming, a compaction and asynchronous tool
        calls still running are cut at once, the loop otherwise stops at the
        next safe point (a turn start, the moment before a model call, a tool
        call, a retry backoff), the stream ends with
        :class:`~lovia.events.RunFailed`, and :meth:`result` raises
        :class:`~lovia.exceptions.RunCancelled`. A cancel that lands once the
        final answer has been read in full has no later safe point; that run
        completes normally.
        """
        self._cancel_token.cancel(reason)

    def __aiter__(self) -> AsyncIterator[events.Event]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[events.Event]:
        if self._consumed:
            raise RuntimeError("RunHandle can only be iterated once")
        self._consumed = True
        owner = asyncio.current_task()
        terminal_seen = False
        try:
            async for ev in self._stream:
                if isinstance(ev, events.RunCompleted):
                    self._result = ev.result
                    terminal_seen = True
                elif isinstance(ev, events.RunFailed):
                    # Honor the terminal-event contract on its own: a producer
                    # that emits RunFailed and then ends cleanly (without also
                    # raising, as RunLoop happens to) must still make result()
                    # raise the run's error rather than report abandonment.
                    self._error = ev.error
                    terminal_seen = True
                yield ev
        except GeneratorExit:
            # The consumer broke out of iteration. Don't record this as the
            # run's error — a later ``result()`` call should report
            # abandonment, not re-raise GeneratorExit.
            self._done.set()
            raise
        except Exception as exc:
            # Terminal run failure: end iteration cleanly and hold the
            # exception for result(). The loop emits RunFailed itself once a
            # run is under way; a failure before that (bootstrap, snapshot
            # load) reaches here with no terminal event, so supply it.
            self._error = exc
            self._done.set()
            if not terminal_seen:
                yield events.RunFailed(error=exc)
        except BaseException as exc:
            # asyncio.CancelledError, KeyboardInterrupt, ...: not a run
            # outcome — record for result() but let it propagate.
            self._error = exc
            self._done.set()
            raise
        else:
            self._done.set()
        finally:
            # Closing this iterator closes the run's stream at once, down to
            # its running tools — but only from the task that iterated it: the
            # run's resources (an MCP transport's task scope, a tracer's
            # context) must be left by the task that entered them. A bare
            # ``break`` has the iterator closed from a finalizer task, so the
            # run stays open until the handle is collected: close it, e.g.
            # with ``contextlib.aclosing``, to stop the run promptly.
            close = getattr(self._stream, "aclose", None)
            if close is not None and asyncio.current_task() is owner:
                await close()

    async def result(self) -> RunResult:
        """Return the final :class:`RunResult`, driving the stream if needed."""
        if not self._consumed:
            async for _ in self:
                pass
        else:
            await self._done.wait()
        if self._error is not None:
            raise self._error
        if self._result is None:
            raise RuntimeError(
                "Run was abandoned before completion (the event stream was "
                "closed before RunCompleted was emitted)"
            )
        return self._result

    def __await__(self):  # type: ignore[no-untyped-def]
        return self.result().__await__()


__all__ = ["RunHandle", "RunResult"]
