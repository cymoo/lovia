"""Scheduled / deferred background runs (Phase 3).

A single async loop polls the ``chat_schedules`` table and, when a schedule is due,
fires a **supervised** run via :class:`~lovia.web.supervisor.RunSupervisor`
(headless — no client needs to be attached). Triggers: ``cron`` (croniter),
``every`` (interval seconds), ``at`` (one-shot epoch timestamp).

Delivery is **at-most-once, coalesced**: an overdue schedule fires once
(missed slots collapse), ``next_fire`` is advanced *before* the run starts (a
crash mid-fire won't re-fire the slot), and a fire is skipped if that
schedule's previous run is still live. Restart recovery is automatic — the
loop simply reads the durable store on boot.

A schedule may carry a stop condition (``until``) — each fire's instruction
then ends with a protocol block (:func:`fire_input`) telling the run to
evaluate it and ``cancel_schedule`` itself when met — plus deterministic
safety nets (``max_fires``, ``expires_at``) the loop enforces regardless.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from ..messages import user
from .errors import WebError
from .run_deps import RunTrigger, build_run_deps
from .sse import SessionCreatedData
from .stop_check import with_stop_check
from .store import RunRow
from .titles import provisional_title
from .waiting import find_interrupted, find_waiting

if TYPE_CHECKING:
    from .api.deps import RouterDeps
    from .store import ScheduleRow

log = logging.getLogger(__name__)

#: Why a fire into a fixed chat was skipped while its run waits to be continued.
_INTERRUPTED = "the chat's last run was interrupted"

TRIGGER_KINDS = ("cron", "every", "at")


# --------------------------------------------------------------------------- #
# Trigger math
# --------------------------------------------------------------------------- #


def _interval_seconds(expr: str) -> float:
    secs = float(expr)
    if secs <= 0:
        raise ValueError("an 'every' interval must be > 0 seconds")
    return secs


def _croniter_next(expr: str, after: float) -> float:
    try:
        from croniter import croniter
    except ImportError as exc:  # pragma: no cover - cron is opt-in
        raise RuntimeError(
            "cron triggers need the 'croniter' package — install lovia[web]"
        ) from exc
    # A bare epoch start makes croniter match the cron fields against UTC wall
    # time; pass an aware local datetime instead so fields mean the server's
    # local wall clock — crontab convention, and what the UI's humanized
    # trigger description ("daily at 22:00") promises.
    start = datetime.fromtimestamp(after).astimezone()
    return float(croniter(expr, start).get_next(float))


def validate_trigger(kind: str, expr: str) -> None:
    """Raise ``ValueError`` (→ 422) if ``(kind, expr)`` is not a valid trigger."""
    if kind == "at":
        float(expr)  # an epoch timestamp
    elif kind == "every":
        _interval_seconds(expr)
    elif kind == "cron":
        # Crontab's five fields only: croniter also takes a seconds and a year
        # field, which would fire as often as the poll, or run out of slots.
        if len(expr.split()) != 5:
            raise ValueError(
                f"invalid cron expression {expr!r}: use 5 fields "
                "(minute hour day-of-month month day-of-week)"
            )
        try:
            _croniter_next(expr, time.time())  # croniter validates the expression
        except RuntimeError:
            raise  # croniter not installed — surface as-is
        except Exception as exc:
            raise ValueError(f"invalid cron expression {expr!r}: {exc}") from exc
    else:
        raise ValueError(f"unknown trigger kind {kind!r} (use one of {TRIGGER_KINDS})")


def initial_next_fire(kind: str, expr: str, *, now: float) -> float:
    """The first ``next_fire`` when a schedule is created."""
    if kind == "at":
        return float(expr)
    if kind == "every":
        return now + _interval_seconds(expr)
    if kind == "cron":
        return _croniter_next(expr, now)
    raise ValueError(f"unknown trigger kind {kind!r}")


def advance_next_fire(kind: str, expr: str, *, now: float) -> float | None:
    """The next ``next_fire`` after a fire, or ``None`` when there is none —
    a one-shot (``at``), or a cron with no slot left — and the schedule should
    deactivate. Coalesced: always the first slot strictly after ``now``
    (missed slots are skipped)."""
    if kind == "at":
        return None
    if kind == "every":
        return now + _interval_seconds(expr)
    if kind == "cron":
        try:
            return _croniter_next(expr, now)
        except RuntimeError:
            raise  # croniter not installed
        except ValueError:
            # Out of slots (an expression stored before cron was held to five
            # fields). Raising here would leave next_fire due: a fire per poll.
            return None
    raise ValueError(f"unknown trigger kind {kind!r}")


def _refusal(exc: WebError) -> str:
    """A refused directory, as a schedule's miss records it."""
    why: dict[str, str] = exc.detail if isinstance(exc.detail, dict) else {}
    return f"{why.get('message')} — {why.get('hint')}"


def fire_input(sched: ScheduleRow) -> str:
    """The instruction a fire delivers: the schedule's input, plus a
    stop-condition protocol block when ``until`` is set.

    The block asks the fired run itself to evaluate the condition — it just
    did the task, so it is the one holding the evidence — and to stop the
    schedule via ``cancel_schedule``. That tool comes with the Scheduling
    plugin; an agent without it will report the missing tool, and the
    schedule's safety nets (``max_fires``/``expires_at``) still bound it.
    """
    if not sched.until:
        return sched.input
    return with_stop_check(sched.input, sched.id, sched.until)


# --------------------------------------------------------------------------- #
# Scheduler
# --------------------------------------------------------------------------- #


class Scheduler:
    def __init__(self, deps: RouterDeps, *, poll_interval: float = 1.0) -> None:
        self.deps = deps
        self.store = deps.store
        self._poll = poll_interval
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.run_due()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive
                log.warning("scheduler tick failed: %s", exc)
            await asyncio.sleep(self._poll)

    async def run_due(self) -> None:
        """Fire every schedule that is due. Public so tests can drive it.

        A due schedule whose ``expires_at`` has passed is deactivated instead
        of fired. The check is lazy — it runs at the schedule's next due slot,
        not at the moment of expiry — and lives here rather than in ``_fire``
        so the run-now endpoint deliberately bypasses it (matching how run-now
        already fires paused schedules).
        """
        now = time.time()
        for sched in await self.store.due_schedules(now):
            if sched.expires_at is not None and now >= sched.expires_at:
                log.info("schedule %s expired; deactivating", sched.id)
                await self.store.set_schedule_active(
                    sched.id, active=False, finished_reason="expired"
                )
                continue
            await self._fire(sched, now)

    async def fire_now(self, sched: ScheduleRow) -> str | None:
        """Fire ``sched`` immediately (``POST /api/schedules/{id}/run``).

        Counts as a regular fire: the cadence advances (an interval restarts
        from now, a one-shot completes) but a paused schedule stays paused.
        Returns the target session id, or ``None`` when the fire was skipped.
        """
        return await self._fire(sched, time.time())

    async def _fire(self, sched: ScheduleRow, now: float) -> str | None:
        """Fire one schedule; returns the session it ran/injected into, or
        ``None`` when skipped (agent unavailable, previous run still live, or
        deferred at the concurrency cap)."""
        agent_name = sched.agent or self.deps.default_agent
        if agent_name is not None and agent_name not in self.deps.agents:
            # The schedule_run tool stores ``agent.name``, which may differ from
            # the registry key (create_app({"alias": agent})) — recover by
            # matching the self-name before declaring the agent gone.
            agent_name = next(
                (k for k, a in self.deps.agents.items() if a.name == agent_name),
                agent_name,
            )
        if agent_name is None or agent_name not in self.deps.agents:
            # Unlike a chat's, a schedule's next run is unattended: running it
            # on another agent (another prompt, another default mode) is not
            # a quiet fallback. It fails, naming the agent, until re-pointed.
            detail = (
                f"agent {sched.agent!r} is not served anymore"
                if sched.agent
                else "no agent is served"
            )
            await self._miss(sched, now, agent_name, detail)
            return None
        agent = self.deps.agents[agent_name]

        if sched.session_id is not None:
            # Continue a fixed conversation: inject if a run is live, else start.
            target = sched.session_id
            meta = await self.store.get(target)
            if meta is not None and meta.parent_id:
                # A subagent's task chat takes no message but its parent's.
                await self._miss(
                    sched, now, agent_name, "its chat is a task's: it takes no messages"
                )
                return None
            live = self.deps.supervisor.get(target)
            if live is not None:
                live.inject(fire_input(sched), origin="scheduler")
                await self._advance(sched, now, last_session_id=target)
                # Delivered into a live run — that run's outcome is its own
                # (and recorded under the run's own source), so no record here.
                return target
            if await find_waiting(self.deps, target) is not None:
                # Its run waits on an approval: no run to deliver into, and a
                # fresh one would take that one's place.
                await self._skip_waiting(sched, now, agent_name, target)
                return None
            if await find_interrupted(self.deps, target) is not None:
                # Its run was cut off and waits for a person (see below).
                await self._skip_waiting(sched, now, agent_name, target, _INTERRUPTED)
                return None
            meta = await self.store.get(target)
            is_new = meta is None
        else:
            # Fresh session per fire — but skip if the previous fire's run is
            # still going (don't pile up).
            prev = sched.last_session_id
            if prev is not None and self.deps.supervisor.get(prev) is not None:
                log.info("schedule %s: previous run still active; skipping", sched.id)
                await self._advance(sched, now, last_session_id=prev)
                await self._record(
                    sched,
                    now,
                    agent_name,
                    "skipped",
                    "the previous run was still going",
                )
                return None
            if prev is not None and await find_waiting(self.deps, prev) is not None:
                # Not over either: suspended on its card. A fire a day must not
                # leave a waiting chat a day behind the same card.
                await self._skip_waiting(
                    sched,
                    now,
                    agent_name,
                    prev,
                    "the previous run is waiting for approval",
                )
                return None
            target = uuid.uuid4().hex
            meta = None
            is_new = True

        # Where the fire works, checked before the hook sees it: a chat the
        # fire creates takes the schedule's directory and mode (those of the
        # chat that made it), an existing one its own. A refused directory
        # is a miss.
        try:
            binding = (
                self.deps.new_chat_binding(
                    agent, sched.workspace_mode, sched.workspace_root
                )
                if is_new
                else self.deps.chat_binding(agent, meta)
            )
        except WebError as exc:
            await self._miss(sched, now, agent_name, _refusal(exc))
            return None

        # The run_deps hook decides first, before anything is written. A
        # refusal is a miss, like an unserved agent: recorded, and the schedule
        # moves on — so one that persists can't hold up the schedules after it.
        try:
            run_deps = await build_run_deps(
                self.deps.run_deps,
                RunTrigger(
                    session_id=target,
                    # On the chat's model, as the run will be: a schedule
                    # bound to a chat fires in it, on what it picked.
                    agent=self.deps.on_chat_model(
                        self.deps.at_root(agent, binding),
                        meta.model if meta else None,
                    ),
                    source=f"schedule:{sched.id}",
                    client_context=sched.context or {},
                ),
            )
        except Exception as exc:
            await self._miss(sched, now, agent_name, f"run refused: {exc}")
            return None

        # Every fire registers through the delete gate (see
        # RouterDeps._chat_alive): a fixed chat deleted while run_deps ran takes
        # this schedule with it, and the fire must not bring the chat back; a
        # delete-all in progress turns away even a fresh chat. The chat need
        # not be stored — a fire may create it. A refused fire leaves next_fire
        # due, so a schedule that outlives the delete fires on a later poll.
        title = provisional_title(sched.input) if is_new else None
        try:
            async with self.deps._chat_alive(target, stored=False) as alive:
                if not alive or await self.store.get_schedule(sched.id) is None:
                    log.info("schedule %s: a delete is under way; skipped", sched.id)
                    return None
                # Stored on a chat the fire creates; an existing one keeps
                # its own (the upsert only touches it).
                await self.store.upsert(
                    target,
                    agent=agent_name,  # registry key — the identity pick() speaks
                    title=title,
                    # A fixed chat is the user's even when this fire creates it.
                    scheduled_by=sched.id if sched.session_id is None else None,
                    workspace_root=binding.root if is_new else None,
                    workspace_mode=binding.mode if is_new else None,
                )
                await self.deps.supervisor.start(
                    session_id=target,
                    agent=agent,
                    input=[user(fire_input(sched), origin="scheduler")],
                    is_new=is_new,
                    title_message=sched.input,
                    autostart=True,  # clientless: begin the run with no subscriber
                    # The supervisor records the run under this source, which
                    # is exactly what makes it this schedule's history/last
                    # outcome.
                    source=f"schedule:{sched.id}",
                    client=sched.context,
                    run_deps=run_deps,
                )
        except WebError as exc:
            live = self.deps.supervisor.get(target)
            if exc.code == "run_active" and live is not None:
                # A run took the chat while the hook ran: deliver into it, as
                # for a chat already busy above.
                live.inject(fire_input(sched), origin="scheduler")
                await self._advance(sched, now, last_session_id=target)
                return target
            if exc.code == "run_waiting":
                # Suspended on a card since the check above.
                await self._skip_waiting(sched, now, agent_name, target)
                return None
            if exc.code == "run_interrupted":
                # Cut off (a limit, a failure, a shutdown) since the check
                # above and not continued yet: a fire would orphan its work,
                # and continuing it unattended could run into the same wall
                # on every fire.
                await self._skip_waiting(sched, now, agent_name, target, _INTERRUPTED)
                return None
            if exc.code == "too_many_runs":
                # At the concurrency cap: defer (leave next_fire due → retried).
                # Drop the freshly-created session row so repeated 429s on a
                # fresh-session schedule don't leak empty chats (each retry mints
                # a new UUID). start() raises 429 before any state change, so the
                # only side effect to undo is our own upsert above — not the
                # schedule bound to that chat, which retries.
                log.info("schedule %s: at concurrency cap; deferring", sched.id)
                if is_new:
                    await self.store.delete(target, schedules=False)
                return None
            if exc.code in ("workspace_not_allowed", "workspace_missing"):
                # Refused at the start's own check (the directory went away
                # since the one above): a miss, so the schedule moves on.
                if is_new:
                    await self.store.delete(target, schedules=False)
                await self._miss(sched, now, agent_name, _refusal(exc))
                return None
            raise
        if is_new:
            # After start() succeeded — a 429-deferred fire deletes its fresh
            # session above, which must not have been announced.
            self.deps.emit(
                "session_created",
                SessionCreatedData(session_id=target, agent=agent_name, title=title),
            )
        await self._advance(sched, now, last_session_id=target)
        return target

    async def _skip_waiting(
        self,
        sched: ScheduleRow,
        now: float,
        agent_name: str | None,
        target: str,
        why: str = "the chat's run is waiting for approval",
    ) -> None:
        log.info("schedule %s: skipping chat %s: %s", sched.id, target, why)
        await self._advance(sched, now, last_session_id=target)
        await self._record(sched, now, agent_name, "skipped", why)

    async def _miss(
        self, sched: ScheduleRow, now: float, agent_name: str | None, detail: str
    ) -> None:
        """A fire that started no run: advance past it and record why."""
        log.warning("schedule %s: %s; advancing", sched.id, detail)
        await self._advance(sched, now, last_session_id=sched.last_session_id)
        await self._record(sched, now, agent_name, "failed", detail)

    async def _record(
        self,
        sched: ScheduleRow,
        now: float,
        agent_name: str | None,
        status: str,
        detail: str,
    ) -> None:
        """File a zero-length run record for a fire that started no run (the
        supervisor writes none), so the schedule's history shows it.
        Best-effort bookkeeping: never let it break the fire loop."""
        try:
            await self.store.start_run(
                RunRow(
                    id=uuid.uuid4().hex,
                    session_id=None,
                    agent=agent_name,
                    source=f"schedule:{sched.id}",
                    status=status,
                    error=detail,
                    started_at=now,
                    finished_at=now,
                    usage=None,
                )
            )
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("schedule %s: run record write failed: %s", sched.id, exc)

    async def _advance(
        self, sched: ScheduleRow, now: float, *, last_session_id: str | None
    ) -> None:
        nxt = advance_next_fire(sched.trigger_kind, sched.trigger_expr, now=now)
        # This attempt is the Nth (mark_fired itself increments fire_count):
        # the max_fires safety net lets it run, then deactivates for good.
        tripped = (
            sched.max_fires is not None and sched.fire_count + 1 >= sched.max_fires
        )
        reason = None
        if tripped:
            reason = "max fires reached"
        elif nxt is None and sched.trigger_kind != "at":
            reason = "no more fire times"
        await self.store.mark_fired(
            sched.id,
            next_fire=nxt if nxt is not None else now,  # one-shot: unused once inactive
            # ``and sched.active`` keeps a manually-fired paused schedule paused
            # (the polling loop only ever fires active rows, where it's a no-op).
            active=nxt is not None and sched.active and not tripped,
            last_session_id=last_session_id,
            finished_reason=reason,
        )
