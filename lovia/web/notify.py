"""Deliver a message nobody typed into a chat: inject, keep, queue, continue
or start.

A subagent's report, or a message it sends while it runs, is such a
message: it may land in a chat with a live
run, a stopped one, one suspended on a card, one cut off, or an idle one.
:func:`notify_chat` routes it the way the chat is:

* a live supervised run → inject into its mailbox (the next turn sees it;
  the supervisor's auto-chain covers a run that is just finishing);
* the chat's last run was stopped → keep the message in the chat, starting
  nothing: the user said stop, so the model reads it with their next message
  (``session_appended`` tells open pages);
* suspended on a card → queue it with that run, read once the card is
  answered;
* cut off, and nobody has continued it → the message continues that run;
* idle → start a clientless supervised run with the message as its input,
  recorded under ``source``, so the model reacts and the exchange persists;
  except in a task chat whose subagent has finished (its last run was the
  task's own): nobody is there to read that run, so the message is kept;
* the concurrency cap (or a lost start race) → retry with backoff, then drop
  with a warning. Delivery is best effort.

A message a run ended with still queued (:func:`redeliver`) is delivered
again, as if it arrived just then.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from ..messages import user
from ..plugins.subagents import _MESSAGE
from ..steering import Injected
from ..transcript import InputEntry, entry_to_dict
from .errors import WebError
from .run_deps import RunTrigger, build_run_deps
from .sse import SessionAppendedData
from .waiting import find_interrupted, find_waiting, resume_interrupted

if TYPE_CHECKING:
    from .api.deps import RouterDeps

__all__ = ["notify_chat", "redeliver"]

log = logging.getLogger(__name__)

# The source a redelivered message's run is recorded under: what the sender
# named it is gone with the mailbox, but not the kind of sender.
_SOURCES = {"subagent": "subagent-report:unread", "process": "process:unread"}
# Marks the mailbox token of a message delivered a second time.
_AGAIN = "again:"

# Backoff between delivery attempts when the supervisor is at its concurrency
# cap (or a start race was lost). Long enough for a slot to free up, short
# enough that the message still lands while the user is around.
_RETRY_DELAYS = (0.0, 2.0, 5.0, 15.0, 30.0)


async def notify_chat(
    deps: "RouterDeps",
    sid: str,
    text: str,
    *,
    origin: str,
    source: str,
    token: str | None = None,
) -> None:
    """Deliver ``text`` (produced by ``origin``) to chat ``sid``; a run it
    starts or continues is recorded under ``source``, which also names the
    message in the logs. ``token`` names it in the mailbox it may go to."""
    for delay in _RETRY_DELAYS:
        if delay:
            await asyncio.sleep(delay)
        live = deps.supervisor.get(sid)
        if live is not None:
            live.inject(text, origin=origin, token=token)
            log.info(
                "%s: injected into session %s's live run (visible at its next turn)",
                source,
                sid,
            )
            return
        row = await deps.store.get(sid)
        if row is None:
            log.info("%s: session %s is gone; dropped", source, sid)
            return
        if await _stopped(deps, sid):
            await _hold(deps, sid, text, origin=origin, source=source, token=token)
            return
        if (waiting := await find_waiting(deps, sid)) is not None:
            # The chat's run is suspended on a card: the message waits with
            # it and is read once the card is answered. A fresh run would
            # take the suspended one's place, and a resume would only
            # suspend again: the card is the user's to answer.
            entry = entry_to_dict(InputEntry(role="user", content=text, origin=origin))
            if token is not None:  # kept, as a suspended run keeps its mailbox's
                entry["token"] = token
            if await deps.store.queue_for_waiting(waiting.record.id, entry):
                log.info("%s: queued for session %s's waiting run", source, sid)
                return
            continue  # resumed meanwhile: the next attempt injects into it
        if (interrupted := await find_interrupted(deps, sid)) is not None:
            # The chat's run was cut off and nobody has continued it: the
            # message continues it, as a person's would. A fresh run would
            # orphan its work (it lives in its checkpoint).
            last = (await deps.store.latest_runs([sid])).get(sid)
            if last is not None and last.status == "running":
                # Not cut off: suspended on a card that a request has just
                # claimed and is about to resume (its record reads
                # "running", no run registered yet). The answer and what
                # was queued with the card go first: try again then.
                continue
            try:
                resumed = await resume_interrupted(
                    deps,
                    sid,
                    interrupted,
                    message=text,
                    origin=origin,
                    source=source,
                    token=token,
                )
            except WebError as exc:
                # Taken by another run meanwhile (the next attempt injects
                # into it), or at the run cap: try again, as a start does.
                if exc.code in ("run_active", "too_many_runs"):
                    continue
                log.warning(
                    "%s: could not continue session %s's run (%s); dropped",
                    source,
                    sid,
                    exc.detail,
                )
                return
            except Exception as exc:  # the run_deps hook refused it
                log.warning(
                    "%s: could not continue session %s's run (%s); dropped",
                    source,
                    sid,
                    exc,
                )
                return
            if resumed is not None:
                log.info("%s: continues session %s's interrupted run", source, sid)
                return
            continue  # resumed or cleared meanwhile: try again
        if await _task_over(deps, sid):
            await _hold(deps, sid, text, origin=origin, source=source, token=token)
            return
        try:
            agent = deps.pick(deps.agent_of(row))
        except WebError:
            log.warning("%s: no agent is served anymore; dropped", source)
            return
        # The chat's own directory, checked before the hook sees it.
        try:
            binding = deps.chat_binding(agent, row)
        except WebError as exc:
            log.warning(
                "%s: session %s's directory is refused (%s); dropped",
                source,
                sid,
                exc.detail,
            )
            return
        # The chat's own context: this run continues it.
        client = deps.supervisor.last_client.get(sid)
        try:
            run_deps = await build_run_deps(
                deps.run_deps,
                RunTrigger(
                    session_id=sid,
                    # On the chat's model, as the run will be (``api/chat.py``).
                    agent=deps.on_chat_model(
                        deps.at_root(agent, binding), row.model if row else None
                    ),
                    source=source,
                    client_context=client or {},
                ),
            )
        except Exception as exc:
            log.warning("%s: run_deps refused the run (%s); dropped", source, exc)
            return
        try:
            # While run_deps ran, the chat may have been deleted, or the
            # user may have started a run in it and stopped it.
            async with deps._chat_alive(sid) as alive:
                if not alive:
                    log.info("%s: session %s is gone; dropped", source, sid)
                    return
                held = await _stopped(deps, sid)
                if not held:
                    await deps.supervisor.start(
                        session_id=sid,
                        agent=agent,
                        input=[user(text, origin=origin)],
                        is_new=False,
                        title_message=None,
                        autostart=True,  # clientless: consume it unattended
                        source=source,
                        client=client,
                        run_deps=run_deps,
                    )
            if held:  # outside the block: _hold takes the chat itself
                await _hold(deps, sid, text, origin=origin, source=source, token=token)
                return
            log.info("%s: delivered to idle session %s via a new run", source, sid)
            return
        except WebError as exc:
            # run_active: another run claimed the session between get() and
            # start() — the next attempt injects into it. too_many_runs: at
            # the concurrency cap — wait for a slot. run_waiting: suspended
            # on a card meanwhile — the next attempt queues for it.
            # run_interrupted: cut off meanwhile — the next one continues it.
            if exc.code not in (
                "run_active",
                "too_many_runs",
                "run_waiting",
                "run_interrupted",
            ):
                raise
    log.warning(
        "%s: could not deliver to session %s (supervisor busy); dropped", source, sid
    )


async def redeliver(deps: "RouterDeps", sid: str, unread: list[Injected]) -> None:
    """Deliver again, in order, the reports and exit notices a run of chat
    ``sid`` ended with unread. One left unread a second time is only kept in
    the chat: a run that cannot read it (cut off again and again, its
    provider down) is not handed it forever."""
    for item in unread:
        if not isinstance(item.content, str):  # pragma: no cover - text only
            continue
        source = _SOURCES.get(item.origin, item.origin)
        if item.origin == "subagent" and _MESSAGE.match(item.content):
            source = "subagent-message:unread"  # a running task's, not its report
        try:
            if item.token.startswith(_AGAIN):
                await _hold(
                    deps,
                    sid,
                    item.content,
                    origin=item.origin,
                    source=source,
                    token=item.token,
                )
            else:
                await notify_chat(
                    deps,
                    sid,
                    item.content,
                    origin=item.origin,
                    source=source,
                    token=_AGAIN + item.token,
                )
        except Exception:  # noqa: BLE001 — best effort, like the first try
            log.warning("%s: delivery to %s failed", source, sid, exc_info=True)


async def _stopped(deps: "RouterDeps", sid: str) -> bool:
    """Whether the chat's last run was stopped: one still winding down (its
    record reads "cancelled" only once it has), or the newest record says so."""
    if deps.supervisor.stopping(sid):
        return True
    last = (await deps.store.latest_runs([sid])).get(sid)
    return last is not None and last.status == "cancelled"


async def _task_over(deps: "RouterDeps", sid: str) -> bool:
    """Whether this is a task chat whose subagent has finished: its last run
    was the task's own (``subagent:<session>``), not one a person started
    there afterwards."""
    last = (await deps.store.latest_runs([sid])).get(sid)
    return last is not None and last.source.startswith("subagent:")


async def _hold(
    deps: "RouterDeps",
    sid: str,
    text: str,
    *,
    origin: str,
    source: str,
    token: str | None = None,
) -> None:
    """Keep the message in the chat without starting a run: shown now, read
    by the model with the next message someone sends there."""
    # After a stopped run's own save, or the message would sit above the
    # turns it stopped in.
    await deps.supervisor.settle(sid)
    async with deps._chat_alive(sid) as alive:
        if not alive:
            log.info("%s: session %s is gone; dropped", source, sid)
            return
        if (live := deps.supervisor.get(sid)) is not None:
            # Someone spoke again in the meantime: that run reads it.
            live.inject(text, origin=origin, token=token)
            return
        entry = InputEntry(role="user", content=text, origin=origin)
        await deps.session.append(sid, [entry])
    deps.emit("session_appended", SessionAppendedData(session_id=sid))
    log.info("%s: kept in session %s for its next message", source, sid)
