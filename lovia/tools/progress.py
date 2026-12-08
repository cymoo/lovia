"""A running tool call's progress: the reporter a tool calls, and the slot
the run loop delivers it from (:class:`~lovia.events.ToolCallProgress`).

The loop binds one :class:`ProgressSlot` per executed call, in the context of
the task that runs it; :func:`progress_reporter` hands the tool a function
bound to that slot, usable from any task or thread. A report only stores the
latest value and, when no wake is pending, queues the slot for the loop's
drain, which turns it into the event — at most one per
:data:`PROGRESS_INTERVAL` per call, timed from the last one it sent.
"""

from __future__ import annotations

import asyncio
import math
import threading
from contextvars import ContextVar
from typing import Any, Protocol

from ..events import ToolCallProgress
from ..messages import ToolCall

__all__ = ["ProgressReporter", "progress_reporter"]

#: The longest ``message`` an event carries, in characters; a longer one
#: keeps its tail. Room for the last 20–100 lines of build-like output, while
#: bounding one call's traffic to ~64 K characters a second at the throttle.
PROGRESS_CAP = 16_384

#: Seconds between two progress events of one call, at least.
PROGRESS_INTERVAL = 0.25


class ProgressReporter(Protocol):
    """Report how far the tool call it is bound to has got.

    ``message`` is free text, several lines if need be (a UI's default card
    shows the last); ``progress`` and ``total`` are optional counts. Each
    report replaces the previous one. Never raises; does nothing once the call
    has ended, or outside a call the run loop executes.
    """

    def __call__(
        self,
        message: str = "",
        progress: float | None = None,
        total: float | None = None,
    ) -> None: ...


def _ignore(
    message: str = "", progress: float | None = None, total: float | None = None
) -> None:
    """The reporter outside a run's tool call."""


class ProgressSlot:
    """One executed call's latest progress, and its wake on the run loop's
    tool queue. Created and drained on the loop thread; reported to from any.
    """

    def __init__(
        self,
        call: ToolCall,
        queue: "asyncio.Queue[Any]",
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self.call = call
        self.closed = False
        self._queue = queue
        self._loop = loop
        self._thread = threading.get_ident()
        self._lock = threading.Lock()
        self._value: tuple[str, float | None, float | None] | None = None
        # A wake is on its way: the slot is queued, or a timer will queue it.
        self._pending = False
        self._timer: asyncio.TimerHandle | None = None
        self._last: float | None = None

    def report(
        self,
        message: str = "",
        progress: float | None = None,
        total: float | None = None,
    ) -> None:
        if self.closed:
            return
        value = (_capped(str(message)), _number(progress), _number(total))
        with self._lock:
            self._value = value
            if self._pending:
                return
            self._pending = True
        if threading.get_ident() == self._thread:
            self._wake()
            return
        try:
            self._loop.call_soon_threadsafe(self._wake)
        except RuntimeError:  # the loop is closed: nobody is listening
            pass

    def _wake(self) -> None:
        """Queue the slot now, or when the interval since the last event
        it sent has passed. Loop thread."""
        if self.closed:
            return
        now = self._loop.time()
        due = now if self._last is None else self._last + PROGRESS_INTERVAL
        if due <= now:
            self._queue.put_nowait(self)
        else:
            self._timer = self._loop.call_at(due, self._enqueue)

    def _enqueue(self) -> None:
        self._timer = None
        if not self.closed:
            self._queue.put_nowait(self)

    def take(self) -> ToolCallProgress | None:
        """The event for the latest report, or None: the slot is closed, or
        the interval since the last event was sent hasn't passed (a report
        came while that one's hooks ran), and a timer queues it again. The
        drain calls it as it dequeues the slot. Loop thread."""
        if self.closed:
            return None
        now = self._loop.time()
        if self._last is not None and now < self._last + PROGRESS_INTERVAL:
            if self._timer is None:
                due = self._last + PROGRESS_INTERVAL
                self._timer = self._loop.call_at(due, self._enqueue)
            return None
        with self._lock:
            self._pending = False
            value = self._value
        if value is None:
            return None
        self._last = now
        return ToolCallProgress(self.call, *value)

    def sent(self) -> None:
        """The event from :meth:`take` went out, past its hooks: the
        interval counts from now. Loop thread."""
        self._last = self._loop.time()

    def close(self) -> None:
        """The call has ended: later reports do nothing, a queued wake is
        dropped. Loop thread."""
        self.closed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None


_slot: ContextVar[ProgressSlot | None] = ContextVar("lovia_progress_slot", default=None)


def progress_reporter() -> ProgressReporter:
    """A function reporting the progress of the tool call now running.

    Call it in the tool's body; the function it returns stays bound to that
    call, so it can go wherever the work is done — another task, a thread, a
    library's callback. Each report becomes a
    :class:`~lovia.events.ToolCallProgress` that replaces the previous one;
    reports closer together than a quarter second are merged into the latest.
    Delivery is best effort: one made just before the call returns may never
    be sent. Outside a call the run loop executes (a tool function called
    directly, a test), it returns a function that does nothing.
    """
    slot = _slot.get()
    return _ignore if slot is None else slot.report


def _capped(text: str) -> str:
    """``text`` held to :data:`PROGRESS_CAP`, keeping its tail, and valid
    UTF-8 (a lone surrogate, from output decoded with ``surrogateescape``,
    becomes ``?``). A line the cut splits goes too, unless nothing would be
    left."""
    if len(text) > PROGRESS_CAP:
        tail = text[-PROGRESS_CAP:]
        cut = -1 if text[-PROGRESS_CAP - 1] == "\n" else tail.find("\n")
        text = tail[cut + 1 :] if 0 <= cut < len(tail) - 1 else tail
    return text.encode("utf-8", "replace").decode("utf-8")


def _number(value: Any) -> float | None:
    """A finite number, or None: NaN and infinities have no JSON form."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None
