"""Mid-run input steering: a mailbox for injecting messages into a live run.

The inbound dual of :class:`~lovia.reliability.CancelToken`. Where a cancel
token signals "stop at the next safe point", a :class:`Mailbox` carries user
messages *into* a run: the runner drains it at the start of every turn (a safe
point) and appends each item as a normal ``user`` message, so the model sees it
on its next call. Whatever is still queued when the run ends is left for the
caller to feed into the next run.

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

Like :class:`CancelToken`, this is intentionally lockless and tiny. ``push`` is
a single ``list.append`` and ``drain``'s rebind-swap is atomic within one
asyncio loop (no ``await`` between the read and the rebind); even under true
threads a concurrent append lands in the captured list rather than being lost.
Safe for same-loop / single-process use — the same multi-worker caveat that
applies to the web layer's per-session state applies here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Union

from .parts import ContentPart

# Content accepted for injection — the same shape as ``InputEntry.content`` and
# ``messages.user()``: plain text, or parts (the web UI's steers with attachments).
InjectedContent = Union[str, list[ContentPart]]


@dataclass(frozen=True)
class Injected:
    """One queued message: what it says, who produced it, and its token."""

    content: InjectedContent
    origin: str
    token: int


@dataclass
class Mailbox:
    """A queue of messages to inject into a running agent at turn boundaries."""

    _items: list[Injected] = field(default_factory=list, init=False)
    _seq: int = field(default=0, init=False)

    def push(self, content: InjectedContent, *, origin: str = "user") -> int:
        """Queue ``content`` for the next turn; return a token to :meth:`remove` it.

        ``origin`` names who produced it (``InputEntry.origin``). Code that
        pushes on its own behalf — a plugin's report, a hook's nudge — says
        so; left out, the message counts as the user's.
        """
        self._seq += 1
        self._items.append(Injected(content, origin, self._seq))
        return self._seq

    def remove(self, token: int) -> bool:
        """Withdraw a still-queued item by its :meth:`push` token.

        Returns ``True`` if it was removed, ``False`` if it was already drained
        (consumed) or the token is unknown.
        """
        for i, item in enumerate(self._items):
            if item.token == token:
                del self._items[i]
                return True
        return False

    def drain(self) -> list[Injected]:
        """Return everything queued so far and clear the mailbox (FIFO)."""
        # Rebind-swap *first* so a concurrent push lands in the fresh list rather
        # than the one we're about to return — never silently dropped (matches
        # the module docstring's lost-append guarantee).
        items, self._items = self._items, []
        return items

    def __bool__(self) -> bool:
        """True while messages are still waiting to be drained."""
        return bool(self._items)
