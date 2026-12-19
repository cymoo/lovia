"""Session routes: list, fetch, rename, delete, rewind, fork, todos, and export."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import time
from typing import Any, cast
from weakref import WeakValueDictionary

try:
    from fastapi import APIRouter, Query
    from fastapi.responses import JSONResponse, PlainTextResponse, Response
except ImportError as exc:  # pragma: no cover - depends on optional env
    from .._deps import raise_missing_web_extra

    raise_missing_web_extra(exc)

from ...checkpointer import RunSnapshot
from ...parts import ImagePart
from ...plugins import todos_from_entries
from ...plugins.subagents import leg_started
from ...transcript import (
    InputEntry,
    ToolResultEntry,
    TranscriptEntry,
    entry_from_dict,
)
from ...types import JsonObject
from ..errors import WebError, task_chat_read_only
from ..sse import (
    SessionCreatedData,
    SessionDeletedData,
    SessionRetitledData,
    SessionRewoundData,
    SessionUpdatedData,
    approval_data,
)
from ..schemas import (
    ApprovalOut,
    ChatSessionInfo,
    ForkRequest,
    ForkResponse,
    GrantInfo,
    MessageOut,
    RewindRequest,
    RewindResponse,
    RunInfo,
    WaitsOn,
    RunErrorOut,
    RunRecordInfo,
    SessionDetail,
    SessionOrigin,
    SessionPatch,
    SessionSummary,
    TodoItemOut,
    TodosResponse,
)
from ...runtime.loop import pending_tool_calls
from ..subagents import stop_rewound
from ..supervisor import RunController, agent_grant_context
from ..titles import provisional_title
from ..store import APPROVAL_ARGS_KEPT, ChatStore
from ..waiting import KEPT_ORIGINS, RESUMABLE, find_waiting, interrupted_by
from ..workspaces import ChatBinding
from .deps import RouterDeps
from .routing import GuardedRoute
from .serialization import (
    Run,
    export_md,
    export_messages,
    export_txt,
    message_to_json_dict,
    origin_kind,
    tool_result_flags,
    run_error,
    run_record,
    segments_runs,
    segments_to_out,
    session_info,
    session_summary,
    step_info,
    user_turn_refs,
    view_messages,
)

log = logging.getLogger(__name__)

# How many chats one GET /api/sessions?ids= reads.
_IDS_MAX = 100


def _kept_arguments(arguments: object) -> str | None:
    """A call's JSON arguments as ``WaitsOn`` carries them: kept as an
    approval's are (``store.record_approval``), else None."""
    if isinstance(arguments, str) and len(arguments.encode()) <= APPROVAL_ARGS_KEPT:
        return arguments
    return None


def _waits_on(waiting_for: JsonObject | None) -> WaitsOn | None:
    """What a ``waiting`` run's record says it waits on (``RunInfo.waits_on``)."""
    waiting_for = waiting_for or {}
    request = waiting_for.get("request")
    if not isinstance(request, dict):
        return None
    call_id, name = request.get("id"), request.get("name")
    if not isinstance(call_id, str):
        return None
    kind = waiting_for.get("kind") or "approval"
    if kind not in ("approval", "question", "call"):
        return None
    return WaitsOn(
        kind=kind,
        id=call_id,
        name=name if isinstance(name, str) else "",
        arguments=_kept_arguments(request.get("arguments")),
    )


def _asks(arguments: str, question: str) -> bool:
    """Whether a call's raw JSON ``arguments`` ask ``question``."""
    try:
        args = json.loads(arguments)
    except ValueError:
        return False
    return isinstance(args, dict) and args.get("question") == question


def _in_flight(snapshot: RunSnapshot) -> Run:
    """A checkpointed run still going, as the last of a view's runs: no run_id,
    so its turns get no ref until it finishes (the stream's refs frame) — a ref
    never names a turn its run has not written yet."""
    return Run(None, list(snapshot.entries))


# What a tool result says of the background work its call started. A task
# leg (spawn_subagent, or send_to_subagent going on with a finished task) is
# in the result's ``raw`` (plugins/subagents.py leg_started); a command (the
# shell tool, workspace/tools.py) in its text, which tests/web pins.
# By what the result names, not by call id: some providers reuse those.
_COMMAND_STARTED = re.compile(
    r"(?:started background process|moved to background as process) (\S+) "
)
# The head of what such work sends the chat: a task's report or message, a
# command's exit notice (plugins/subagents.py, web/processes.py).
_WORK_SAYS = re.compile(r"\[(?:subagent (t\d+)|process (\S+)): ")


def _cut_work(cut: list[TranscriptEntry]) -> tuple[dict[str, str], set[str]]:
    """What the tool calls in ``cut`` started: task id → spawn id, and
    command ids."""
    results = [e for e in cut if isinstance(e, ToolResultEntry)]
    legs = {leg["id"]: leg["spawn"] for e in results if (leg := leg_started(e.raw))}
    commands = {m[1] for e in results if (m := _COMMAND_STARTED.match(e.output))}
    return legs, commands


async def _waited_with(
    store: ChatStore, session_id: str, run_id: str
) -> list[InputEntry]:
    """The reports and exit notices queued on the chat's stopped run
    ``run_id`` (``queue_for_run``), as a stop would keep them."""
    record = await store.get_active_record_id(session_id, run_id)
    rows = await store.list_runs(run_id=record, limit=1)
    queued = (rows[0].waiting_for or {}).get("queued") if rows else None
    return [
        e
        for e in map(entry_from_dict, cast("list[JsonObject]", queued or []))
        if isinstance(e, InputEntry) and (e.origin is None or e.origin in KEPT_ORIGINS)
    ]


async def _stop_cut_work(
    deps: RouterDeps, session_id: str, legs: dict[str, str], commands: set[str]
) -> None:
    """Stop the background work the tool calls cut by a rewind started
    (:func:`_cut_work`): such work belongs to the call that started it, and
    nothing left in the chat would know its report or its exit notice. What
    the calls of the kept part started goes on.

    Never raises: the rewind is done by now."""
    try:
        if legs:
            await stop_rewound(deps, session_id, set(legs.values()))
        if commands:
            await deps.processes.stop_running(session_id, cut=commands)
    except Exception:  # noqa: BLE001 — best effort
        log.warning(
            "rewind of %s: could not stop what its cut turns started",
            session_id,
            exc_info=True,
        )


async def _session_view(
    deps: RouterDeps, session_id: str, *, created_at: float, updated_at: float
) -> tuple[list[MessageOut], str | None, JsonObject | None]:
    """Resolve the transcript view + reconnect pointer for one session, and
    the card a suspended run waits on.

    * Live supervised run → flat history spliced with the checkpoint's entries
      so far, advertising the run's id (even before its first checkpoint) so
      the client reconnects — attach then delivers the authoritative snapshot.
    * Run suspended on a card → the same splice, and the card instead of a
      pointer: answering it resumes the run, opening the chat must not.
    * No live run but a resumable checkpoint (restart recovery) → the same
      splice, advertising the stored pointer; a stale pointer is cleaned up.
      One cut off by a limit or a failure gets ``{"kind": "message", ...}``
      instead of the pointer: the next message continues it. (Never in a
      subagent's task chat: a run cut off there keeps no checkpoint.)
    * Finished → rebuilt from segments so persisted per-run compaction notices
      replay (a live run surfaces compaction over SSE instead).
    """
    store, session = deps.store, deps.session
    # A run stopped a moment ago is past the live branch but may not be saved.
    await deps.supervisor.settle(session_id)

    live = deps.supervisor.get(session_id)
    if live is not None:
        runs = segments_runs(await session.segments(session_id))
        if store.checkpointer is not None and live.run_id is not None:
            snapshot = await store.checkpointer.load(live.run_id)
            if snapshot is not None and snapshot.status in RESUMABLE:
                runs.append(_in_flight(snapshot))
        view = view_messages(runs, created_at=created_at, updated_at=updated_at)
        return view, live.run_id, None

    if (waiting := await find_waiting(deps, session_id)) is not None:
        runs = segments_runs(await session.segments(session_id))
        runs.append(_in_flight(waiting.snapshot))
        view = view_messages(runs, created_at=created_at, updated_at=updated_at)
        return view, None, {**waiting.request, "kind": waiting.kind}

    candidate = (
        await store.get_active_run_id(session_id)
        if store.checkpointer is not None
        else None
    )
    if candidate and store.checkpointer is not None:
        snapshot = await store.checkpointer.load(candidate)
        if snapshot is not None and snapshot.status in RESUMABLE:
            runs = segments_runs(await session.segments(session_id))
            runs.append(_in_flight(snapshot))
            view = view_messages(runs, created_at=created_at, updated_at=updated_at)
            if (reason := interrupted_by(snapshot)) is not None:
                # Cut off by a limit or a failure: no reconnect; the person's
                # next message continues it.
                error = (snapshot.error or {}).get("message")
                last = (await store.latest_runs([session_id])).get(session_id)
                return (
                    view,
                    None,
                    {
                        "kind": "message",
                        "reason": reason,
                        "error": error,
                        "code": last.error_code if last else None,
                    },
                )
            return view, candidate, None
        # Stale pointer — clean it up so a reload doesn't offer a dead reconnect.
        await store.clear_active_run_id(session_id)
        if snapshot is not None:
            await store.checkpointer.delete(candidate)

    segments = await session.segments(session_id)
    return (
        segments_to_out(segments, created_at=created_at, updated_at=updated_at),
        None,
        None,
    )


async def _last_error(deps: RouterDeps, session_id: str) -> RunErrorOut | None:
    """The error of the chat's last run, when it failed for good (no
    checkpoint is kept to say so) and what it left is still the chat's tail."""
    last = (await deps.store.latest_runs([session_id])).get(session_id)
    if last is None or last.status != "failed" or not last.error:
        return None
    # Run records outlive a rewind: one that cut the run away took its error
    # too. A record is named after its run's first leg, whose segment a later
    # leg always follows.
    segments = await deps.session.segments(session_id)
    if not any(seg.run_id == last.id for seg in segments):
        return None
    return run_error(last)


def build_sessions_router(deps: RouterDeps) -> APIRouter:
    router = APIRouter(route_class=GuardedRoute)
    store = deps.store
    session = deps.session

    @router.get("/api/sessions", response_model=list[ChatSessionInfo])
    async def list_sessions(
        q: str = Query("", max_length=200),
        limit: int = Query(200, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        parent: str | None = Query(None, max_length=64),
        per_workspace: int | None = Query(None, ge=1, le=1000),
        archived: bool = Query(False),
        ids: str | None = Query(None),
    ) -> list[ChatSessionInfo]:
        if ids is not None:
            # Chats by id (comma-separated): task and archived chats too; an
            # id with no chat is left out — it was deleted.
            wanted = [i for i in (s.strip() for s in ids.split(",")) if i]
            if q or parent:
                raise WebError(
                    400,
                    "invalid_request",
                    "ids cannot be combined with q or parent",
                )
            if len(wanted) > _IDS_MAX:
                raise WebError(
                    400,
                    "invalid_request",
                    f"at most {_IDS_MAX} ids at a time",
                    hint="split the ids over several requests",
                )
            metas = await store.get_many(wanted)
        elif parent:
            # A chat's own subagent tasks — the Background tab.
            metas = await store.list_children(parent)
        elif q:
            metas = await store.search(q, limit=limit, offset=offset)
        else:
            # per_workspace: the sidebar's groups — each directory's most
            # recent chats, plus every pinned one. archived: the chats put
            # away instead of those in use (a search covers both).
            metas = await store.list(
                limit=limit,
                offset=offset,
                per_workspace=per_workspace,
                archived=archived,
            )
        # Task sessions carry their latest run's outcome, so the Background
        # tab lists finished tasks without per-task follow-up requests.
        task_ids = [m.id for m in metas if m.parent_id]
        last_runs = await store.latest_runs(task_ids)
        return [
            session_info(
                m,
                last_run=last_runs.get(m.id),
                processes_running=deps.processes.running(m.id),
            )
            for m in metas
        ]

    @router.get("/api/runs", response_model=list[RunInfo])
    async def list_runs() -> list[RunInfo]:
        """Currently-live supervised runs (in-memory; authoritative for active),
        then the runs suspended on a card (``waiting``, from their records)."""
        live = [
            RunInfo(
                session_id=sid,
                run_id=c.record_id,
                agent=deps.name_of(c.agent),  # registry key, same as AgentInfo
                status=c.status,
                turns=c.turns,
                source=c.source,
                started_at=c.started_at,
                pending_approval=dict(approval_data(c.pending_approval))
                if c.pending_approval is not None
                else None,
                waits_on=_live_waits_on(sid, c),
                step=step_info(call.name, call.arguments)
                if (call := c.open_call()) is not None
                else None,
            )
            for sid, c in deps.supervisor
        ]
        busy = {r.session_id for r in live}
        waiting = [
            RunInfo(
                session_id=row.session_id,
                run_id=row.id,
                agent=row.agent or "",
                status="waiting",
                turns=0,
                source=row.source,
                started_at=row.started_at,
                # An approval card only: a question or a tool's own wait has
                # no card a page could answer outside its chat.
                pending_approval=cast(
                    "dict[str, Any] | None",
                    (row.waiting_for or {}).get("request") or None,
                )
                if (row.waiting_for or {}).get("kind", "approval") == "approval"
                else None,
                waits_on=_waits_on(row.waiting_for),
            )
            for row in await store.waiting_runs()
            if row.session_id is not None and row.session_id not in busy
        ]
        return [*live, *waiting]

    def _live_waits_on(sid: str, ctrl: RunController) -> WaitsOn | None:
        if ctrl.pending_approval is not None:
            call = ctrl.pending_approval.request.call
            return WaitsOn(
                kind="approval",
                id=call.id,
                name=call.name,
                arguments=_kept_arguments(call.arguments),
            )
        asked = deps.elicitations.pending(sid) if deps.elicitations else []
        if asked:
            # An MCP server's own question, in the middle of a call it does
            # not name: the server is who asks.
            return WaitsOn(
                kind="elicitation", id=asked[0].id, name=asked[0].request.server or ""
            )
        q = deps.questions.pending(sid) if deps.questions is not None else None
        if q is None:
            return None
        # Name the asking call — the same id a suspension of it records, so a
        # page tells the user once. Calls after it in its turn have no result
        # yet either, so match its question; ask_human is an execution
        # barrier, so failing that it is the first call still open.
        open_calls = pending_tool_calls(
            [*ctrl.completed_mirror, *ctrl.current_turn_entries]
        )
        if not open_calls:
            return None
        asking = next(
            (c for c in open_calls if _asks(c.arguments, q.question)), open_calls[0]
        )
        return WaitsOn(
            kind="question",
            id=asking.id,
            name=asking.name,
            arguments=_kept_arguments(asking.arguments),
        )

    @router.get("/api/runs/history", response_model=list[RunRecordInfo])
    async def run_history(
        session_id: str | None = Query(None),
        source: str | None = Query(None, max_length=200),
        since: float | None = Query(None),
        run_id: str | None = Query(None, max_length=200),
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> list[RunRecordInfo]:
        """Persisted run records, newest first (live runs stay on ``/api/runs``).

        ``since`` keeps only runs finished after that timestamp — how a client
        asks "what completed while I was away?" after a reload. ``run_id``
        looks one run up by the id its lifecycle events carry.
        """
        rows = await store.list_runs(
            session_id=session_id,
            source=source,
            since=since,
            run_id=run_id,
            limit=limit,
            offset=offset,
        )
        labels = deps.model_labels()
        return [run_record(r, labels) for r in rows]

    @router.delete("/api/sessions")
    async def delete_all_sessions() -> dict[str, bool]:
        """Delete every session's transcript and metadata (stopping live runs)."""
        # As in delete_session, the mark keeps new runs and tasks out meanwhile.
        async with deps._deleting_every_chat():
            for sid, _ctrl in deps.supervisor:
                deps.supervisor.cancel(sid, discard=True, reason="the chat was deleted")
            # As in delete_session: let every stopped run wind down first —
            # those stopped just now and those stopped earlier but still
            # winding down.
            await deps.supervisor.drain()
            deps.supervisor.last_client.clear()
            deps.supervisor.forget_all()  # runs suspended there end too
            # Reap every chat's workspace session (and its background processes).
            await deps.workspaces.aclose(keep_records=False)
            if deps.config_runtime is not None:
                await deps.config_runtime.mcp.close()
            await store.delete_all()
        deps.emit("session_deleted", SessionDeletedData(session_ids=[], all=True))
        return {"ok": True}

    @router.get("/api/sessions/{session_id}", response_model=SessionDetail)
    async def get_session(session_id: str) -> SessionDetail:
        meta = await store.get(session_id)
        now = time.time()
        created = meta.created_at if meta else now
        updated = meta.updated_at if meta else now
        entries, active_run_id, waiting = await _session_view(
            deps, session_id, created_at=created, updated_at=updated
        )
        origin = None
        kind = origin_kind(meta.origin_kind) if meta is not None else None
        if meta is not None and kind == "schedule" and meta.origin_ref:
            sched = await store.get_schedule(meta.origin_ref)
            origin = SessionOrigin(
                kind=kind,
                schedule_id=meta.origin_ref,
                title=(sched.name or provisional_title(sched.input)) if sched else None,
                exists=sched is not None,
            )
        elif meta is not None and kind is not None and meta.origin_session_id:
            source = await store.get(meta.origin_session_id)
            origin = SessionOrigin(
                kind=kind,
                session_id=meta.origin_session_id,
                ref=meta.origin_ref,
                title=source.title if source else None,
                exists=source is not None,
            )
        return SessionDetail(
            id=meta.id if meta else session_id,
            title=meta.title if meta else None,
            agent=meta.agent if meta else None,
            created_at=created,
            updated_at=updated,
            entries=entries,
            active_run_id=active_run_id,
            waiting=waiting,
            last_error=await _last_error(deps, session_id)
            if active_run_id is None and waiting is None
            else None,
            pinned=meta.pinned if meta else False,
            archived=meta.archived if meta else False,
            parent_id=meta.parent_id if meta else None,
            origin=origin,
            workspace_mode=meta.workspace_mode if meta else None,
            workspace_mode_rev=meta.workspace_mode_rev if meta else 0,
            workspace_root=meta.workspace_root if meta else None,
            model=meta.model if meta else None,
            background_cleared=list(meta.background_cleared) if meta else [],
            approvals={
                row.call_id: ApprovalOut(
                    name=row.name,
                    arguments=row.arguments,
                    outcome=row.outcome,
                    cause=row.cause,
                    reason=row.reason,
                    scopes=list(row.scopes),
                    decided_at=row.decided_at,
                )
                for row in await store.list_approvals(session_id)
            },
            exists=meta is not None,
        )

    @router.get("/api/sessions/{session_id}/summary", response_model=SessionSummary)
    async def get_summary(session_id: str) -> SessionSummary:
        """The chat in short: what it was asked, what it is doing, what it
        answered — a subagent task's detail, without its transcript."""
        meta = await store.get(session_id)
        if meta is None:
            raise WebError(404, "session_not_found", "session not found")
        view, _, waiting = await _session_view(
            deps,
            session_id,
            created_at=meta.created_at,
            updated_at=meta.updated_at,
        )
        ctrl = deps.supervisor.get(session_id)
        call = ctrl.open_call() if ctrl is not None else None
        return session_summary(
            view,
            live=ctrl is not None or waiting is not None,
            step=step_info(call.name, call.arguments) if call is not None else None,
            last_run=(await store.latest_runs([session_id])).get(session_id),
        )

    @router.get("/api/sessions/{session_id}/ui-data/{ref}")
    async def get_ui_data(session_id: str, ref: str) -> Response:
        """A UI component's full props, kept out of the model's context by
        ``put_ui_data`` during a run of this chat. A ref never changes."""
        data = await store.get_ui_data(session_id, ref)
        if data is None:
            raise WebError(
                404,
                "ui_data_not_found",
                "no such component data in this chat",
                hint="the chat or its data was deleted; the page shows the preview",
            )
        return Response(
            data,
            media_type="application/json",
            headers={"Cache-Control": "private, max-age=31536000, immutable"},
        )

    @router.get("/api/sessions/{session_id}/tool-images/{call_id}/{index}")
    async def get_tool_image(session_id: str, call_id: str, index: int) -> Response:
        """Serve one image part of a tool result, straight from the transcript.

        The source of truth is what the model actually saw — not the current
        workspace file (which may have changed or live outside the root), so
        the bytes come from the stored entry. Lookup order mirrors freshness:
        the live run's in-memory mirror first (a checkpoint may not have
        landed yet), then the persisted session, then a resumable
        checkpoint's entries (restart recovery). ``index`` is 0-based over
        the result's *image* parts, matching the stubs in SSE and
        ``MessageOut.images``.
        """

        def find(entries: list[Any]) -> ImagePart | None:
            for entry in reversed(entries):
                if (
                    isinstance(entry, ToolResultEntry)
                    and entry.call_id == call_id
                    and entry.parts
                ):
                    images = [p for p in entry.parts if isinstance(p, ImagePart)]
                    if 0 <= index < len(images):
                        return images[index]
                    # Keep scanning: providers have been seen reusing call
                    # ids, so an older entry under this id may carry the
                    # requested index.
            return None

        image: ImagePart | None = None
        live = deps.supervisor.get(session_id)
        if live is not None:
            image = find([*live.completed_mirror, *live.current_turn_entries])
        if image is None:
            image = find(await session.load(session_id))
        if image is None and store.checkpointer is not None:
            candidate = await store.get_active_run_id(session_id)
            if candidate:
                snapshot = await store.checkpointer.load(candidate)
                if snapshot is not None:
                    image = find(list(snapshot.entries))
        if image is None:
            raise WebError(404, "image_not_found", "no such tool image")
        if image.data is None:
            # A URL-sourced part has no bytes to serve; the client falls back
            # to its chip. 404 keeps the route contract simple.
            raise WebError(404, "image_not_found", "image part is a URL reference")
        try:
            payload = base64.b64decode(image.data, validate=True)
        except binascii.Error:
            raise WebError(
                404, "image_not_found", "image part is not valid base64"
            ) from None
        return Response(
            content=payload,
            media_type=image.mime_type or "application/octet-stream",
            headers={
                # The transcript is append-only: a (call_id, index) never
                # changes its bytes, so the browser may cache hard.
                "Cache-Control": "private, max-age=31536000, immutable",
            },
        )

    @router.patch("/api/sessions/{session_id}", response_model=ChatSessionInfo)
    async def update_session(session_id: str, req: SessionPatch) -> ChatSessionInfo:
        """Rename, (un)pin, switch the permission mode or the model of a
        session, and/or clear its finished background work — applies
        whichever fields are set."""
        meta = await store.get(session_id)
        if meta is None:
            raise WebError(404, "session_not_found", "session not found")
        mode = req.workspace_mode
        if mode is not None:
            switch = deps.workspace_switch
            if switch is None:
                raise WebError(
                    404,
                    "feature_unavailable",
                    "this server doesn't let chats pick a permission mode",
                )
            if mode not in switch.modes:
                raise WebError(
                    400,
                    "invalid_request",
                    f"mode {mode!r} is not available on this server",
                    hint=f"choose one of: {', '.join(switch.modes)}",
                )
        # An explicit null puts the chat back on the server's default.
        pick_model = "model" in req.model_fields_set
        if pick_model and req.model is not None:
            deps.check_chat_model(req.model)
        root = req.workspace_root
        if root is not None:
            if deps.workspace_switch is None:
                raise WebError(
                    404,
                    "feature_unavailable",
                    "this server doesn't let chats pick a directory",
                )
            if meta.workspace_root is not None:
                raise WebError(
                    409,
                    "workspace_fixed",
                    "this chat already works in a directory",
                    hint="a chat's directory never changes: start a new chat "
                    "in the other one",
                )
            # Bound (and announced) first: a refused directory changes nothing.
            await deps.associate([session_id], root)
        if req.title is not None:
            await store.set_title(session_id, req.title)
        # Archived before pinned: sent together, the pin is what stays.
        if req.archived is not None:
            await store.set_archived(session_id, req.archived)
        if req.pinned is not None:
            await store.set_pinned(session_id, req.pinned)
        if mode is not None:
            # Live: a reply in flight goes on in the new mode, and so do the
            # chat's tasks.
            await deps.switch_mode(session_id, mode)
        if pick_model:
            await store.set_model(session_id, req.model)
        if req.background_cleared is not None:
            await store.set_background_cleared(session_id, req.background_cleared)
        meta = await store.get(session_id)
        if meta is None:  # deleted concurrently between the update and re-read
            raise WebError(404, "session_not_found", "session not found")
        if req.title is not None:
            deps.emit(
                "session_retitled",
                SessionRetitledData(session_id=session_id, title=meta.title),
            )
        if req.pinned is not None or req.archived is not None:
            deps.emit(
                "session_updated",
                SessionUpdatedData(
                    session_id=session_id, pinned=meta.pinned, archived=meta.archived
                ),
            )
        if mode is not None:
            deps.emit_workspace(meta)
        return session_info(meta, processes_running=deps.processes.running(session_id))

    @router.get("/api/sessions/{session_id}/grants", response_model=list[GrantInfo])
    async def list_grants(session_id: str) -> list[GrantInfo]:
        """The chat's remembered approvals, flagged ``active`` when they apply
        to the chat as served now (same agent and workspace root). A task
        lists its chat's: those are the ones its runs use."""
        owner, owner_agent = await deps.grant_owner(session_id)
        rows = await store.list_grants(owner)
        if not rows:
            return []
        current = await _current_grant_context(
            session_id, owner_agent if owner != session_id else None
        )
        return [
            GrantInfo(
                scope=r.scope,
                context=r.context,
                created_at=r.created_at,
                active=r.context == current,
            )
            for r in rows
        ]

    @router.delete("/api/sessions/{session_id}/grants")
    async def revoke_grant(
        session_id: str, scope: str = Query(...), context: str = Query(...)
    ) -> dict[str, bool]:
        """Forget one remembered approval. Later calls in that scope ask
        again; a call it already approved is not affected. A task's are its
        chat's, so this forgets it there."""
        owner, _ = await deps.grant_owner(session_id)
        removed = await store.delete_grant(owner, scope, context)
        return {"removed": removed}

    async def _current_grant_context(
        session_id: str, owner_agent: str | None
    ) -> str | None:
        ctrl = deps.supervisor.get(session_id)
        if ctrl is not None:
            return ctrl.grant_context()
        meta = await store.get(session_id)
        name = owner_agent or (meta.agent if meta else None)
        agent = deps.agents.get(name) if name else None
        if meta is None or name is None or agent is None:
            return None
        # In the chat's own directory (none stored: the agent's own).
        where = ChatBinding(meta.workspace_root, None)
        return agent_grant_context(name, deps.at_root(agent, where))

    @router.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str) -> dict[str, bool]:
        # Its subagent tasks go with it (``store.delete``), so they stop too.
        # The mark keeps new runs and tasks out of the tree meanwhile (see
        # ``RouterDeps._chat_alive``), so the tree read here is the whole tree.
        async with deps._deleting_tree(session_id) as tree:
            # Stop live runs first (discarding their partial transcripts) —
            # otherwise they keep burning tokens and re-persist entries for the
            # deleted chats when they wind down.
            for sid in tree:
                deps.supervisor.cancel(sid, discard=True, reason="the chat was deleted")
            for sid in tree:
                # A stopped run winds down on its own time (a tool finishing a
                # step, a final answer just read), and may then append itself
                # to the Session. Wait that out before deleting the rows (on a
                # timeout, delete anyway).
                await deps.supervisor.drain(sid)
                deps.supervisor.last_client.pop(sid, None)
                deps.supervisor.forget(sid)  # a run suspended there ends too
                # Deleting the chat is what ends its workspace session —
                # background processes deliberately survive run ends, so this
                # is where they die.
                await deps.workspaces.close(sid, keep_records=False)
                if deps.config_runtime is not None:
                    # And the MCP connections it kept between its runs.
                    await deps.config_runtime.mcp.close(sid)
            await store.delete(session_id)
        # One notice for the whole tree: a chat may have many tasks.
        deps.emit(
            "session_deleted", SessionDeletedData(session_ids=list(tree), all=False)
        )
        return {"ok": True}

    # One rewind of a chat at a time: each maps its target onto the transcript
    # as it read it, so an overlapping one would cut by a stale reading.
    rewinding: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    @router.post("/api/sessions/{session_id}/rewind", response_model=RewindResponse)
    async def rewind_session(session_id: str, req: RewindRequest) -> RewindResponse:
        """Rewind to just before the user message ``ref`` (or ``user_turn``) names.

        The destructive-undo behind edit-and-resend / regenerate: the target
        user message and everything after it are dropped; the caller then
        sends the (edited or original) text as a fresh turn. Refused while a
        run is live — its in-flight state would resurrect the tail.
        """
        async with rewinding.setdefault(session_id, asyncio.Lock()):
            return await rewind_locked(session_id, req)

    async def rewind_locked(session_id: str, req: RewindRequest) -> RewindResponse:
        task = await store.get(session_id)
        if task is not None and task.parent_id:
            # A rewind makes room for a message the chat would not take.
            raise task_chat_read_only()
        if deps.supervisor.get(session_id) is not None:
            raise WebError(
                409,
                "run_active",
                "a run is active for this session",
                hint="stop it first",
            )
        # A run the user just stopped is evicted from the supervisor at once,
        # but its task is still winding down — and that task's `finally` is
        # what folds the interrupted turn into the Session. Rewinding across
        # that window is the edit-and-resend bug: the ordinal is mapped over a
        # transcript still missing its last user turn (404 for a message the
        # user can plainly see), and the late persist would append that turn
        # back after the cut. Cancellation is cooperative, so this waits out
        # whatever tool was mid-flight.
        if not await deps.supervisor.drain(session_id):
            raise WebError(
                409,
                "run_stopping",
                "a run is still stopping for this session",
                hint="try again shortly",
            )
        rewind = getattr(session, "rewind", None)
        if rewind is None:
            raise WebError(
                501,
                "feature_unavailable",
                "the configured session store does not support rewind",
            )
        # A resumable checkpoint's snapshot may hold user turns the client
        # rendered (the spliced view) that the store doesn't — count them so
        # ordinal mapping agrees with what the client saw. Read-only for now:
        # nothing is destroyed until the ordinal validates.
        ckpt_user_turns = 0
        dropped: list[TranscriptEntry] = []  # the checkpoint's, cut whole
        runs = segments_runs(await session.segments(session_id))
        entries = [e for run in runs for e in run.entries]
        stale = await store.get_active_run_id(session_id)
        if stale and store.checkpointer is not None:
            snapshot = await store.checkpointer.load(stale)
            if snapshot is not None and snapshot.status in RESUMABLE:
                ckpt_user_turns = sum(
                    1
                    for e in snapshot.entries
                    if isinstance(e, InputEntry) and e.role == "user"
                )
                runs.append(_in_flight(snapshot))
                dropped = list(snapshot.entries)
        user_turn = req.user_turn
        if req.ref is not None:
            refs = user_turn_refs(runs)
            if req.ref not in refs:
                raise WebError(404, "turn_not_found", f"message {req.ref!r} not found")
            user_turn = refs.index(req.ref)
        assert user_turn is not None  # RewindRequest takes exactly one
        # Map the user-turn ordinal onto the flat entry index that starts it.
        cut = None
        seen = -1
        for i, entry in enumerate(entries):
            if isinstance(entry, InputEntry) and entry.role == "user":
                seen += 1
                if seen == user_turn:
                    cut = i
                    break
        if cut is None and user_turn > seen + ckpt_user_turns:
            # Out of range (e.g. a stale client): refuse BEFORE touching the
            # checkpoint — a bad ordinal must not cost a resumable run.
            raise WebError(404, "turn_not_found", f"user turn {user_turn} not found")
        # Validated — now the destructive part. The resume pointer dies with
        # every rewind (its snapshot replays a tail that no longer exists);
        # a cut inside the checkpoint's own turns means "drop the checkpoint,
        # keep the whole stored transcript" (removed = 0).
        waited: list[InputEntry] = []
        if stale:
            waited = await _waited_with(store, session_id, stale)
            if store.checkpointer is not None:
                await store.checkpointer.delete(stale)
            await store.clear_active_run_id(session_id, expected=stale)
        removed = 0 if cut is None else await rewind(session_id, keep_entries=cut)
        legs, commands = _cut_work(([] if cut is None else entries[cut:]) + dropped)
        await _stop_cut_work(deps, session_id, legs, commands)
        # What the kept part's work sent while the dropped run was stopped
        # stays in the chat, read with the next message, as a stop keeps it;
        # what the cut work sent goes with it.
        if kept := [
            cast(TranscriptEntry, e)
            for e in waited
            if not (
                (m := _WORK_SAYS.match(str(e.content)))
                and (m[1] in legs or m[2] in commands)
            )
        ]:
            await session.append(session_id, kept)
        deps.emit("session_rewound", SessionRewoundData(session_id=session_id))
        meta = await store.get(session_id)
        now = time.time()
        view, _, _ = await _session_view(
            deps,
            session_id,
            created_at=meta.created_at if meta else now,
            updated_at=meta.updated_at if meta else now,
        )
        return RewindResponse(removed=removed, entries=view)

    @router.post("/api/sessions/{session_id}/fork", response_model=ForkResponse)
    async def fork_session(session_id: str, req: ForkRequest) -> ForkResponse:
        """Copy the chat — up to just before the user message ``ref`` names,
        or whole — into a new, independent chat.

        A fork copies finished history only (see ``ChatStore.fork``), so it
        never touches a run or a checkpoint. A ``ref`` names a message of a
        finished run, so a run going on meanwhile changes nothing. A whole copy
        means "the chat as I see it", which a live, stopping or resumable run
        extends past the finished history: refused until that run settles.
        """
        async with deps._chat_alive(session_id) as alive:
            pass
        if not alive:
            raise WebError(404, "session_not_found", f"unknown session {session_id}")
        if req.ref is None:
            if deps.supervisor.get(session_id) is not None:
                raise WebError(
                    409,
                    "run_active",
                    "a run is active for this session",
                    hint="duplicate the chat once it finishes",
                )
            if not await deps.supervisor.drain(session_id):
                raise WebError(
                    409,
                    "run_stopping",
                    "a run is still stopping for this session",
                    hint="try again shortly",
                )
            stale = await store.get_active_run_id(session_id)
            if stale and store.checkpointer is not None:
                snapshot = await store.checkpointer.load(stale)
                if snapshot is not None and snapshot.status in RESUMABLE:
                    raise WebError(
                        409,
                        "run_unfinished",
                        "the chat's last run was interrupted",
                        hint="resume it or send a new message first",
                    )
        try:
            fork_id = await store.fork(session_id, ref=req.ref)
        except ValueError:
            raise WebError(
                404, "turn_not_found", f"message {req.ref!r} not found"
            ) from None
        except LookupError:
            raise WebError(
                404, "session_not_found", f"unknown session {session_id}"
            ) from None
        if fork_id is None:
            raise WebError(
                409,
                "nothing_to_fork",
                "there is no finished history to copy",
                hint="fork from a later message",
            )
        meta = await store.get(fork_id)
        deps.emit(
            "session_created",
            SessionCreatedData(
                session_id=fork_id,
                agent=meta.agent if meta else None,
                title=meta.title if meta else None,
            ),
        )
        return ForkResponse(session_id=fork_id)

    @router.get("/api/sessions/{session_id}/todos", response_model=TodosResponse)
    async def get_todos(session_id: str) -> TodosResponse:
        """Latest todo list for a session, reconstructed from its transcript."""
        entries = await session.load(session_id)
        todos = todos_from_entries(entries)
        return TodosResponse(
            todos=[
                TodoItemOut(
                    content=t.content, status=t.status, active_form=t.active_form
                )
                for t in todos
            ]
        )

    @router.get("/api/sessions/{session_id}/export")
    async def export_session(
        session_id: str, format: str = Query("md", pattern="^(md|json|txt)$")
    ) -> Any:
        """Export a session as markdown, JSON, or plain text."""
        meta = await store.get(session_id)
        entries, msgs, answers = export_messages(await session.segments(session_id))

        if format == "json":
            # One per tool message, in order (see tool_result_flags).
            flags = iter(tool_result_flags(entries))
            return JSONResponse(
                content={
                    "session_id": session_id,
                    "title": meta.title if meta else None,
                    "agent": meta.agent if meta else None,
                    "messages": [
                        message_to_json_dict(
                            m,
                            flags=next(flags, None) if m.role == "tool" else None,
                            direct=i in answers,
                        )
                        for i, m in enumerate(msgs)
                    ],
                }
            )

        filename = f"lovia-{session_id[:8]}.{format}"
        if format == "txt":
            return PlainTextResponse(
                export_txt(msgs, answers=answers),
                headers={"Content-Disposition": f"attachment; filename={filename}"},
            )

        return PlainTextResponse(
            export_md(
                msgs,
                title=(meta.title if meta else None) or "Chat",
                session_id=session_id,
                answers=answers,
            ),
            media_type="text/markdown",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    return router
