"""Bridge between ``ask_human`` questions and ``POST /api/chat/answer``.

The mirror image of :mod:`lovia.web.approvals`, for the tool that asks the
*other* direction: the model requests operator input mid-run, the question
travels to the client as the ``ask_human`` ``tool_call_started`` event it already
streams (no extra event kind), and the browser answers over HTTP.

One registry serves every session: ``ask_human`` is an execution barrier
(``parallel=False``) and the web app runs at most one live run per session,
so "the pending question of session X" is unambiguous — the registry keys by
``HumanQuestion.session_id`` and ``POST /api/chat/answer`` needs only
``{session_id, answer}``.

Questions parked with nobody watching are the same hazard as approvals: a
clientless (scheduled) run would hold its concurrency slot forever. The same
remedy applies — after ``suspend_after`` seconds the question is suspended
(:meth:`HumanChannel.suspend`): the run stops at its ``ask_human`` call and
frees its slot, and the card stays. Answering it then resumes the run, which
asks the same question again: :meth:`QuestionRegistry.preanswer` has the
answer ready, so it is answered as it arrives.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from ..tools.human import HumanChannel, HumanQuestion

log = logging.getLogger(__name__)


class QuestionRegistry:
    """Session-scoped adapter around :class:`lovia.tools.HumanChannel`.

    :meth:`start` spawns the single consumer of ``channel.questions()`` —
    nothing else may iterate it. :meth:`aclose` closes the channel (cancelling
    any parked tool calls so runs wind down) and stops the consumer.
    """

    def __init__(
        self, channel: HumanChannel, *, suspend_after: float | None = None
    ) -> None:
        self._channel = channel
        self._suspend_after = suspend_after
        self._by_session: dict[str, HumanQuestion] = {}
        self._timers: dict[str, asyncio.TimerHandle] = {}
        # A suspended question's answer, by the run that asked it (a resume
        # keeps its run_id), given before that run asks it again:
        # (question, answer). Another run's question never matches.
        self._preanswers: dict[str, tuple[str, str]] = {}
        self._task: asyncio.Task[None] | None = None
        # Called with a session id when its pending question starts or stops
        # waiting (``RouterDeps`` announces it, so pages refetch the runs).
        self.on_change: Callable[[str], None] | None = None

    # -- lifecycle --------------------------------------------------------- #
    def start(self) -> None:
        """Begin consuming questions. Requires a running event loop."""
        if self._task is None:
            self._task = asyncio.create_task(
                self._consume(), name="lovia-web-questions"
            )

    async def aclose(self) -> None:
        """Close the channel (failing parked calls) and stop the consumer."""
        self._channel.close("server shutting down")
        # Join the consumer FIRST (close() ends its iterator, so this is a
        # join, not a kill): a question it already pulled from the feed would
        # otherwise repopulate the maps and arm a timer after the clear.
        if self._task is not None:
            await self._task
            self._task = None
        for timer in self._timers.values():
            timer.cancel()
        self._timers.clear()
        self._by_session.clear()

    async def _consume(self) -> None:
        async for q in self._channel.questions():
            sid = q.session_id or ""
            # One live run per session and ask_human is a barrier, so a
            # previous entry can only be a resolved leftover — replace it.
            self._drop_timer(sid)
            ready = self._preanswers.pop(q.run_id, None) if q.run_id else None
            if ready is not None and ready[0] == q.question:
                # The question its run was suspended on, answered meanwhile.
                self._channel.answer(q.id, ready[1])
                log.info("question for session %s answered on resume", sid or "<none>")
                continue
            self._by_session[sid] = q
            if self._suspend_after is not None:
                loop = asyncio.get_running_loop()
                self._timers[sid] = loop.call_later(
                    self._suspend_after, self._expire, sid, q.id
                )
            log.info(
                "question parked: session=%s options=%d (%s)",
                sid or "<none>",
                len(q.options),
                "waits for an answer"
                if self._suspend_after is None
                else f"suspends after {self._suspend_after:.0f}s",
            )
            self._changed(sid)

    def preanswer(self, run_id: str, question: str, answer: str) -> None:
        """Answer ``question`` for run ``run_id``, resumed, as soon as it asks
        it again (a suspended question was answered while it waited)."""
        self._preanswers[run_id] = (question, answer)

    # -- resolution -------------------------------------------------------- #
    def pending(self, session_id: str) -> HumanQuestion | None:
        """The session's pending question, if it is still unanswered."""
        q = self._by_session.get(session_id)
        if q is None:
            return None
        if all(p.id != q.id for p in self._channel.pending):
            # Resolved behind our back (run cancelled, channel closed): the
            # entry is stale — drop it rather than serve a ghost.
            self._forget(session_id)
            return None
        return q

    def resolve(self, session_id: str, answer: str) -> bool:
        """Answer the session's pending question. ``False`` if none matches."""
        q = self.pending(session_id)
        if q is None:
            return False
        self._forget(session_id)
        self._channel.answer(q.id, answer)
        return True

    def cancel_session(self, session_id: str, reason: str = "run cancelled") -> None:
        """Cancel the session's pending question(s), if any (idempotent)."""
        q = self._by_session.get(session_id)
        if q is not None:
            self._forget(session_id)
            self._channel.cancel(q.id, reason)
        # The consumer indexes asynchronously — a just-asked question may
        # still be in the feed only. Sweep the channel too, so a cancelled
        # run can never stay parked on a question we have not seen yet.
        for pending in self._channel.pending:
            if (pending.session_id or "") == session_id:
                self._channel.cancel(pending.id, reason)

    def suspend_session(self, session_id: str) -> bool:
        """Suspend the session's pending question: its run stops at the call
        and resumes when it is answered. Whether there was one."""
        q = self.pending(session_id)
        if q is None:
            return False
        self._forget(session_id)
        self._channel.suspend(q.id)
        return True

    # -- internals --------------------------------------------------------- #
    def _expire(self, session_id: str, question_id: str) -> None:
        q = self._by_session.get(session_id)
        if q is None or q.id != question_id:  # answered or replaced meanwhile
            return
        if self.suspend_session(session_id):
            log.info(
                "question for session %s unanswered: run suspended",
                session_id or "<none>",
            )

    def _forget(self, session_id: str) -> None:
        if self._by_session.pop(session_id, None) is not None:
            self._changed(session_id)
        self._drop_timer(session_id)

    def _changed(self, session_id: str) -> None:
        if self.on_change is not None:
            try:
                self.on_change(session_id)
            except Exception:  # noqa: BLE001 — a listener must not break the registry
                log.exception("question listener failed for %s", session_id)

    def _drop_timer(self, session_id: str) -> None:
        timer = self._timers.pop(session_id, None)
        if timer is not None:
            timer.cancel()


__all__ = ["QuestionRegistry"]
