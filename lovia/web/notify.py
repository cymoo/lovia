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
  unless a turn or budget limit cut it: lifting one is a person's call, so
  the message waits with the run for their next message;
* idle → start a clientless supervised run with the message as its input,
  recorded under ``source``, so the model reacts and the exchange persists;
  except in a subagent's task chat: nobody is there to read that run (a
  person sends it nothing, its subagent has finished), so the message is
  kept for the follow-up its parent may send;
* the concurrency cap (or a lost start race) → retry with backoff, then keep
  the message in the chat, as a run that cannot start for any other reason
  (its ``run_deps`` hook or its directory refused, no agent served) does;
* the server is stopping → nothing starts or continues, and a live run is
  on its way out: the message is kept, to be read after the restart.

A message kept while the chat's run is stopped unfinished (on a card, or cut
off with a checkpoint) is kept with that run, not in the chat: see
:func:`_hold`.

Only a chat that is gone drops it: :func:`notify_chat` returns ``False``.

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
from ..types import JsonObject
from .errors import WebError
from .run_deps import RunTrigger, build_run_deps
from .sse import SessionAppendedData
from .waiting import (
    RESUMABLE,
    find_interrupted,
    find_waiting,
    interrupted_by,
    resume_interrupted,
)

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
) -> bool:
    """Deliver ``text`` (produced by ``origin``) to chat ``sid``; a run it
    starts or continues is recorded under ``source``, which also names the
    message in the logs. ``token`` names it in the mailbox it may go to.
    ``False``: the chat is gone, and the message with it."""

    async def keep(why: str | None = None) -> bool:
        if why is not None:
            log.warning("%s: %s; kept in session %s", source, why, sid)
        return await _hold(deps, sid, text, origin=origin, source=source, token=token)

    for delay in _RETRY_DELAYS:
        if delay:
            # A shutdown ends the wait: the message is kept below, within
            # the time the shutdown gives it.
            await deps.supervisor.closing_within(delay)
        live = deps.supervisor.get(sid)
        closing = deps.supervisor.closing
        if live is not None and closing:
            # A shutdown drops the mailbox of the run it cuts: the message
            # goes where that run leaves the chat.
            if live.task is not None:
                await asyncio.wait([live.task])
            live = None
        if live is not None:
            live.inject(text, origin=origin, token=token)
            log.info(
                "%s: injected into session %s's live run (visible at its next turn)",
                source,
                sid,
            )
            return True
        row = await deps.store.get(sid)
        if row is None:
            log.info("%s: session %s is gone; dropped", source, sid)
            return False
        if await _stopped(deps, sid):
            return await keep()
        if (waiting := await find_waiting(deps, sid)) is not None:
            # The chat's run is suspended on a card: the message waits with
            # it and is read once the card is answered. A fresh run would
            # take the suspended one's place, and a resume would only
            # suspend again: the card is the user's to answer.
            entry = _queued_entry(text, origin, token)
            if await deps.store.queue_for_run(waiting.record.id, entry):
                log.info("%s: queued for session %s's waiting run", source, sid)
                return True
            continue  # resumed meanwhile: the next attempt injects into it
        if closing:
            return await keep()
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
            if interrupted_by(interrupted.snapshot) in ("max_turns", "budget"):
                # A limit is a person's to lift: the message waits with the
                # run, and is read when their next message continues it.
                return await keep()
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
                return await keep(f"could not continue its run ({exc.detail})")
            except Exception as exc:  # the run_deps hook refused it
                return await keep(f"could not continue its run ({exc})")
            if resumed is not None:
                log.info("%s: continues session %s's interrupted run", source, sid)
                return True
            continue  # resumed or cleared meanwhile: try again
        if row.parent_id:
            # An idle task chat: only its parent's follow-up starts a run there.
            return await keep()
        try:
            agent = deps.pick(deps.agent_of(row))
        except WebError:
            return await keep("no agent is served for it anymore")
        # The chat's own directory, checked before the hook sees it.
        try:
            binding = deps.chat_binding(agent, row)
        except WebError as exc:
            return await keep(f"its directory is refused ({exc.detail})")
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
            return await keep(f"run_deps refused the run ({exc})")
        try:
            # While run_deps ran, the chat may have been deleted, or the
            # user may have started a run in it and stopped it.
            async with deps._chat_alive(sid) as alive:
                if not alive:
                    log.info("%s: session %s is gone; dropped", source, sid)
                    return False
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
                return await keep()
            log.info("%s: delivered to idle session %s via a new run", source, sid)
            return True
        except WebError as exc:
            # run_active: another run claimed the session between get() and
            # start() — the next attempt injects into it. too_many_runs: at
            # the concurrency cap — wait for a slot. run_waiting: suspended
            # on a card meanwhile — the next attempt queues for it.
            # run_interrupted: cut off meanwhile — the next one continues it.
            if exc.code == "shutting_down":
                return await keep()
            if exc.code not in (
                "run_active",
                "too_many_runs",
                "run_waiting",
                "run_interrupted",
            ):
                raise
    return await keep("no run could take it (supervisor busy)")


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


def _queued_entry(text: str, origin: str, token: str | None) -> JsonObject:
    """The message as a stopped run's record keeps it: with its token, as a
    suspended run keeps its mailbox's."""
    entry = entry_to_dict(InputEntry(role="user", content=text, origin=origin))
    if token is not None:
        entry["token"] = token
    return entry


async def _hold(
    deps: "RouterDeps",
    sid: str,
    text: str,
    *,
    origin: str,
    source: str,
    token: str | None = None,
) -> bool:
    """Keep the message for the chat without starting a run: in the chat
    itself, shown now and read by the model with the next message the chat
    is sent; or, while the chat's run is stopped unfinished (on a card, or
    cut off), with that run, which reads it when it starts again. In the
    chat it would sit above that run's turns, still in its checkpoint, and
    a run that is discarded takes what waited for it along. ``False``: the
    chat is gone."""
    # After a stopped run's own save, or the message would sit above the
    # turns it stopped in.
    await deps.supervisor.settle(sid)
    store = deps.store
    async with deps._chat_alive(sid) as alive:
        if not alive:
            log.info("%s: session %s is gone; dropped", source, sid)
            return False
        live = None if deps.supervisor.closing else deps.supervisor.get(sid)
        if live is not None:
            # Someone spoke again in the meantime: that run reads it.
            live.inject(text, origin=origin, token=token)
            return True
        run_id = await store.get_active_run_id(sid)
        snapshot = (
            await store.checkpointer.load(run_id)
            if run_id and store.checkpointer is not None
            else None
        )
        # Only a record that reads stopped takes it: a run a stop is still
        # winding down reads "running", and leaves its turns in the chat.
        if (
            run_id
            and snapshot is not None
            and snapshot.status in RESUMABLE
            and await store.queue_for_run(
                await store.get_active_record_id(sid, run_id),
                _queued_entry(text, origin, token),
            )
        ):
            log.info("%s: queued for session %s's stopped run", source, sid)
            return True
        entry = InputEntry(role="user", content=text, origin=origin)
        await deps.session.append(sid, [entry])
    deps.emit("session_appended", SessionAppendedData(session_id=sid))
    log.info("%s: kept in session %s for its next message", source, sid)
    return True
