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

Like :class:`CancelToken`, this is intentionally lockless and tiny. ``push`` is
a single ``list.append`` and ``drain``'s rebind-swap is atomic within one
asyncio loop (no ``await`` between the read and the rebind); even under true
threads a concurrent append lands in the captured list rather than being lost.
Safe for same-loop / single-process use — the same multi-worker caveat that
applies to the web layer's per-session state applies here.
"""

from __future__ import annotations

import uuid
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
    token: str


@dataclass
class Mailbox:
    """A queue of messages to inject into a running agent at turn boundaries."""

    _items: list[Injected] = field(default_factory=list, init=False)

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
                return True
        return False

    def pending(self) -> list[Injected]:
        """What is queued, oldest first, left where it is."""
        return list(self._items)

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
