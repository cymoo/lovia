"""Mid-run input steering: a mailbox for injecting messages into a live run.

The inbound dual of :class:`~lovia.reliability.CancelToken`. Where a cancel
token signals "stop at the next safe point", a :class:`Mailbox` carries user
messages *into* a run: at the start of every turn (a safe point) the runner
takes what is queued, asks the agent's input guardrails about each message,
and appends the accepted ones as normal ``user`` messages, so the model sees
them on its next call. Whatever is still queued when the run ends is left for
the caller to feed into the next run.

Like the cancel token, a mailbox is always present on a run: the runner exposes
the caller-supplied instance — or a default it creates — as
:attr:`RunContext.mailbox <lovia.run_context.RunContext.mailbox>`, so tools and
hooks can steer the run they are part of (a deadline hook nudging "wrap up", a
plugin feeding in fresh context). Drain-at-turn-start has two consequences.
Timing: a push is seen at the next drain — a ``TurnStarted`` hook fires just
*before* its turn's drain, so its push already lands on that same turn's model
call, while pushes from anywhere else land on the following turn. Leftovers: a
push during the final turn is consumed by nobody unless the caller holds the
mailbox — a runner-created default is unreachable once the run ends.

A message that should not wait for the current tools can say so:
:meth:`Mailbox.interrupt` cuts the run's tool calls short so the next turn
starts, and reads it, at once.

Like :class:`CancelToken`, this is intentionally lockless and tiny. ``push`` is
a single ``list.append`` and ``drain``'s rebind-swap is atomic within one
asyncio loop (no ``await`` between the read and the rebind); even under true
threads a concurrent append lands in the captured list rather than being lost.
Safe for same-loop / single-process use — the same multi-worker caveat that
applies to the web layer's per-session state applies here.
"""

from __future__ import annotations

import logging
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Callable, Union

from .parts import ContentPart

logger = logging.getLogger(__name__)

# Content accepted for injection — the same shape as ``InputEntry.content`` and
# ``messages.user()``: plain text, or parts (the web UI's steers with attachments).
InjectedContent = Union[str, list[ContentPart]]


@dataclass(frozen=True)
class Injected:
    """One queued message: what it says, who produced it, and its token."""

    content: InjectedContent
    origin: str
    token: str


@dataclass
class Mailbox:
    """A queue of messages to inject into a running agent at turn boundaries."""

    _items: list[Injected] = field(default_factory=list, init=False)
    # Tokens interrupt() named; a request lasts while its message is queued
    # and a run reads the mailbox (``_readers`` counts the runs).
    _urgent: set[str] = field(default_factory=set, init=False, repr=False)
    _readers: int = field(default=0, init=False, repr=False, compare=False)
    # Told on each interrupt(): the reading run's tool batch, while one runs.
    # Each must be idempotent and safe to call from any thread.
    _wakers: list[Callable[[], None]] = field(
        default_factory=list, init=False, repr=False, compare=False
    )

    def push(
        self,
        content: InjectedContent,
        *,
        origin: str = "user",
        token: str | None = None,
    ) -> str:
        """Queue ``content`` for the next turn; return a token to :meth:`remove` it.

        ``origin`` names who produced it (``InputEntry.origin``). Code that
        pushes on its own behalf — a plugin's report, a hook's nudge — says
        so; left out, the message counts as the user's.

        ``token`` names the message from here to the event that settles it
        (:class:`~lovia.events.UserMessageInjected` or
        :class:`~lovia.events.InputRejected`). Bring your own — unique, and
        yours to keep so — when the sender must know it before this returns,
        or when the message moves to another mailbox; left out, one is made.
        """
        token = token or uuid.uuid4().hex
        self._items.append(Injected(content, origin, token))
        return token

    def remove(self, token: str) -> bool:
        """Withdraw a still-queued item by its :meth:`push` token.

        Returns ``True`` if it was removed, ``False`` if it was already
        consumed or the token is unknown.
        """
        for i, item in enumerate(self._items):
            if item.token == token:
                del self._items[i]
                self._urgent.discard(token)
                return True
        return False

    def interrupt(self, token: str) -> bool:
        """Ask the run reading this mailbox to read the queued message
        ``token`` now, without waiting for its current tool calls.

        The run's tool batch stops: calls still running are cut, and every
        call of the batch left without a result gets an error result saying
        a new message arrived — its outcome unknown if it had started, not
        run if it had not. The run then goes on to its next turn, which
        takes every queued message, as any turn does. A model reply being
        written is finished first, and its calls are not run.

        Returns ``False`` and changes nothing when ``token`` is not queued
        (taken, withdrawn, or never pushed) or no run is reading the
        mailbox. ``True`` means the request stands until the message is
        taken or withdrawn, or the run ends — a run that ends without
        another turn (a final answer, a ``return_direct`` tool, a limit)
        leaves it queued, as ever. Calling it again for the same message is
        harmless.
        """
        if not self._readers or all(item.token != token for item in self._items):
            return False
        self._urgent.add(token)
        for fn in list(self._wakers):
            try:
                fn()
            except Exception:  # interrupt() never fails because of a listener
                logger.exception("mailbox: an interrupt waker failed")
        return True

    def _interrupting(self) -> bool:
        """Whether a message :meth:`interrupt` named is still queued."""
        return any(item.token in self._urgent for item in self._items)

    def _on_interrupt(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Call ``fn`` on each :meth:`interrupt` (now, if one stands);
        returns what unregisters it."""
        self._wakers.append(fn)
        if self._interrupting():
            fn()

        def remove() -> None:
            with suppress(ValueError):
                self._wakers.remove(fn)

        return remove

    def _read(self) -> Callable[[], None]:
        """Count a run as reading the mailbox; returns what ends that, and
        with the last run the standing requests."""

        def done() -> None:
            self._readers -= 1
            if not self._readers:
                self._urgent.clear()

        self._readers += 1
        return done

    def pending(self) -> list[Injected]:
        """What is queued, oldest first, left where it is."""
        return list(self._items)

    def drain(self) -> list[Injected]:
        """Return everything queued so far and clear the mailbox (FIFO)."""
        # Rebind-swap *first* so a concurrent push lands in the fresh list rather
        # than the one we're about to return — never silently dropped (matches
        # the module docstring's lost-append guarantee).
        items, self._items = self._items, []
        self._urgent.clear()
        return items

    def __bool__(self) -> bool:
        """True while messages are still waiting to be drained."""
        return bool(self._items)
