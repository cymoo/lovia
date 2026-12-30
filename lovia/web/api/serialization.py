"""Framework-free serialization shared by the API routers.

Kept import-light on purpose — NO ``fastapi`` here, only lovia core + the web
schemas — so the same helpers serve both Pydantic responses (``SessionDetail``)
and the plain-dict / plain-text exports.

The live-streaming formatters in :mod:`lovia.web.sse` are deliberately *not*
shared with this module: they render a different shape for the SSE UI (e.g.
pydantic tool results as ``key: value`` lines), and folding them together would
change the wire format.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict
from typing import Any, Literal, NamedTuple, cast

from ...messages import Message
from ...parts import ImagePart
from ...plugins.subagents import _FORK_HEAD, leg_started
from ...session import (
    CUT_META_KEY,
    DIRECT_META_KEY,
    NOTICE_META_KEY,
    TIMING_META_KEY,
    Segment,
)
from ...transcript import (
    InputEntry,
    ToolResultEntry,
    TranscriptEntry,
    entries_to_messages,
)
from ..schemas import (
    ChatSessionInfo,
    EntryAt,
    MessageAt,
    MessageOut,
    RunErrorOut,
    RunRecordInfo,
    SessionSummary,
    StepInfo,
    ToolImageOut,
)
from ..stop_check import without_stop_check
from ..store import ChatMeta, LatestRun, RunRow


def session_info(
    meta: ChatMeta, *, last_run: LatestRun | None = None, processes_running: int = 0
) -> ChatSessionInfo:
    """Project a metadata row onto the public session-list shape."""
    return ChatSessionInfo(
        id=meta.id,
        title=meta.title,
        agent=meta.agent,
        created_at=meta.created_at,
        updated_at=meta.updated_at,
        pinned=meta.pinned,
        archived=meta.archived,
        parent_id=meta.parent_id,
        spawn_id=meta.origin_ref if meta.parent_id else None,
        last_run_status=cast(Any, last_run.status) if last_run else None,
        last_run_seconds=last_run.seconds if last_run else None,
        last_run_ended_at=last_run.finished_at
        if last_run and last_run.seconds is not None
        else None,
        origin_kind=origin_kind(meta.origin_kind),
        workspace_mode=meta.workspace_mode,
        workspace_mode_rev=meta.workspace_mode_rev,
        workspace_root=meta.workspace_root,
        model=meta.model,
        processes_running=processes_running,
        snippet=meta.snippet,
        entry=EntryAt(run=meta.entry[0], index=meta.entry[1]) if meta.entry else None,
    )


# The arguments a step's line is made of (static/js/render/builtin-views.js), each
# this long at most: never a file's content, nor what a custom tool was given.
_STEP_ARGS = frozenset(
    {"path", "pattern", "query", "url", "command", "description", "process_id", "title"}
)
_STEP_ARG_CHARS = 300


def step_info(name: str, arguments: str) -> StepInfo:
    """A tool call as one line needs it."""
    try:
        args = json.loads(arguments or "{}")
    except ValueError:
        args = None
    return StepInfo(
        name=name,
        args={
            key: value[:_STEP_ARG_CHARS]
            for key, value in (args.items() if isinstance(args, dict) else ())
            if key in _STEP_ARGS and isinstance(value, str)
        },
    )


def session_summary(
    view: Sequence[MessageOut],
    *,
    live: bool,
    step: StepInfo | None,
    last_run: LatestRun | None,
) -> SessionSummary:
    """``view`` (:func:`segments_to_out`) in short; ``live``: a run is under
    way or waiting, at ``step``."""
    # A return_direct tool's result is its run's answer: the report, even empty.
    said = [("answer" if m.direct else m.role, _text_of(m.content)) for m in view]
    # A fork's chat opens on the conversation it inherited, which may hold an
    # earlier fork's task too: its own is the last message under the fork's
    # head, and only what follows is its work.
    task = next(
        (
            i
            for i in range(len(said) - 1, -1, -1)
            if said[i][0] == "user" and said[i][1].startswith(_FORK_HEAD)
        ),
        None,
    )
    if task is not None:
        said = [("user", said[task][1].removeprefix(_FORK_HEAD)), *said[task + 1 :]]
    over = None if live or last_run is None else last_run.status
    report = next(
        (
            t
            for r, t in reversed(said)
            if r == "answer" or (r == "assistant" and t.strip())
        ),
        None,
    )
    return SessionSummary(
        prompt=next((t for r, t in said if r == "user"), ""),
        step=step if live else None,
        # A stopped run's last words are no report.
        report=(report or None) if over == "completed" else None,
        error=run_error(last_run) if over == "failed" else None,
    )


def run_error(run: RunRow | LatestRun | None) -> RunErrorOut | None:
    """A run record's error as every response carries it; None without one."""
    if run is None:
        return None
    return RunErrorOut.recorded(run.error, run.error_code, run.status)


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return "\n".join(
        p["text"] for p in parts if isinstance(p, dict) and p.get("type") == "text"
    )


OriginKind = Literal["fork", "spawn", "schedule"]
_ORIGIN_KINDS: tuple[OriginKind, ...] = ("fork", "spawn", "schedule")


def origin_kind(value: str | None) -> OriginKind | None:
    """A stored ``origin_kind`` as the API speaks it; an unknown one is None."""
    return next((k for k in _ORIGIN_KINDS if k == value), None)


def run_record(row: RunRow, labels: Mapping[str, str]) -> RunRecordInfo:
    """Project a run record onto the public run-history shape; ``labels`` is
    ``RouterDeps.model_labels()``."""
    # The store keeps status/usage as plain SQLite values; the supervisor only
    # ever writes the literal statuses and usage_dict shape the model declares.
    return RunRecordInfo(
        run_id=row.id,
        session_id=row.session_id,
        agent=row.agent,
        source=row.source,
        status=cast(Any, row.status),
        error=run_error(row),
        started_at=row.started_at,
        finished_at=row.finished_at,
        usage=cast("dict[str, int] | None", row.usage),
        model=row.model,
        model_label=labels.get(row.model) if row.model else None,
    )


def drop_system_entries(entries: list[TranscriptEntry]) -> list[TranscriptEntry]:
    """Strip ``system`` input entries — they are re-generated per run, so no
    view (session detail, attach snapshot, resume seed) should replay them."""
    return [
        e for e in entries if not (isinstance(e, InputEntry) and e.role == "system")
    ]


def _tool_calls(m: Message) -> list[dict[str, Any]]:
    return [
        {"id": c.id, "name": c.name, "arguments": c.arguments} for c in m.tool_calls
    ]


def _content(m: Message) -> Any:
    """Content for JSON output.

    A turn carrying non-text parts (images/files) is returned as the full part
    list — serialized to plain dicts (``{"type": "image", ...}``) — so the client
    can render attachment thumbnails; ``Message.text`` would collapse them away.
    Plain-text turns return the flattened string (the common case), falling back
    to the raw content when text is empty.
    """
    content = m.content
    if isinstance(content, list) and any(
        getattr(p, "type", "text") != "text" for p in content
    ):
        return [asdict(p) for p in content]
    text = m.text or content
    return _as_written(m, text) if isinstance(text, str) else text


def display_text(m: Message) -> str:
    """Stringified display text for plain-text / markdown export."""
    val = m.text or m.content
    return _as_written(m, val) if isinstance(val, str) else str(val or "")


def _as_written(m: Message, text: str) -> str:
    """A user turn as its author wrote it: a schedule's stop check is the
    agent's, not theirs (see :mod:`lovia.web.stop_check`)."""
    return without_stop_check(text) if m.role == "user" else text


def tool_image_stubs(parts: list[Any] | None) -> list[ToolImageOut]:
    """Image stubs for one tool result's parts (0-based over its image parts)."""
    if not parts:
        return []
    return [
        ToolImageOut(index=i, mime_type=p.mime_type)
        for i, p in enumerate(p for p in parts if isinstance(p, ImagePart))
    ]


ToolFlags = tuple[bool, list[ToolImageOut]]


def tool_result_flags(entries: list[TranscriptEntry]) -> list[ToolFlags]:
    """What ``entries_to_messages`` drops when it flattens a
    :class:`ToolResultEntry` to a plain ``tool`` message: whether the call
    failed, and the result's image stubs (no bytes — the client fetches them
    from the tool-images route). Replays and exports re-derive them here so
    they match what the live SSE stream carried.

    One per result, in order — as ``entries_to_messages`` makes one ``tool``
    message per result — so they pair by position, not by call id: a
    provider may reuse ids, and one call's failure must not mark another's."""
    return [
        (e.is_error, tool_image_stubs(e.parts))
        for e in entries
        if isinstance(e, ToolResultEntry)
    ]


def _apply_tool_flags(
    outs: list[MessageOut], entries: list[TranscriptEntry]
) -> list[MessageOut]:
    """Stamp ``is_error``, image stubs and the task a call started onto
    tool-result messages."""
    tools = (o for o in outs if o.role == "tool")
    results = (e for e in entries if isinstance(e, ToolResultEntry))
    for o, e, (failed, stubs) in zip(tools, results, tool_result_flags(entries)):
        o.is_error = o.is_error or failed
        if stubs:
            o.images = stubs
        if not e.is_error and (leg := leg_started(e.raw)):
            o.task = leg["spawn"]
    return outs


def message_to_out(m: Message, *, timestamp: float | None = None) -> MessageOut:
    return MessageOut(
        role=m.role,
        content=_content(m),
        reasoning=m.reasoning,
        tool_call_id=m.tool_call_id,
        name=m.name,
        tool_calls=_tool_calls(m),
        timestamp=timestamp,
        origin=m.origin,
    )


class Run(NamedTuple):
    """One run a view covers. ``run_id`` is None while it is in flight (its
    turns get no ref yet); ``timing`` is its segment's recorded ``(started_at,
    finished_at)``, None when unrecorded; ``direct``: its last tool result is
    its answer (``DIRECT_META_KEY``); ``cut``: its answer was cut at the
    output limit (``CUT_META_KEY``)."""

    run_id: str | None
    entries: list[TranscriptEntry]
    timing: tuple[float, float] | None = None
    direct: bool = False
    cut: bool = False


#: The runs a view covers, in transcript order.
Runs = list[Run]


def _fill_gaps(times: list[float | None], first: float, last: float) -> list[float]:
    """``times`` with each stretch of unknowns spread evenly between its known
    neighbours, exclusive — or ``first``/``last``, inclusive, at either end,
    though never past a known neighbour: the result stays in order."""
    out = list(times)
    i, n = 0, len(out)
    while i < n:
        if out[i] is not None:
            i += 1
            continue
        j = i
        while j < n and out[j] is None:
            j += 1
        lo = out[i - 1] if i > 0 else None
        hi = out[j] if j < n else None
        a = first if lo is None else lo
        if hi is not None:
            a = min(a, hi)
        b = max(a, last if hi is None else hi)
        steps = (j - i - 1) + (lo is not None) + (hi is not None)
        for k in range(j - i):
            pos = k + (lo is not None)
            out[i + k] = a + (b - a) * pos / steps if steps else a
        i = j
    return cast(list[float], out)


def _runs_to_out(
    runs: Runs, *, created_at: float, updated_at: float
) -> tuple[list[MessageOut], list[int]]:
    """Each run's messages, and the index where each run's messages end.

    A timed run's messages span its start (its opening user turn) to its finish
    (its last answer, which carries its ``duration``), evenly between. An untimed run's — written before timing was, or still in
    flight — spread between their known neighbours, the session's
    ``created_at``/``updated_at`` standing in at the ends. Runs never merge
    (each opens with a fresh user turn), so projecting run by run matches
    projecting the whole transcript.
    """
    outs: list[MessageOut] = []
    entries: list[TranscriptEntry] = []
    times: list[float | None] = []
    ends: list[int] = []
    for run in runs:
        kept = drop_system_entries(run.entries)
        entries.extend(kept)
        msgs = [message_to_out(m) for m in entries_to_messages(kept)]
        if run.timing is not None and msgs:
            start, finish = run.timing
            # The answer is where the finish shows: anything after it (a
            # stopped run's trailing tool result) finished then too.
            end = next(
                (
                    i
                    for i in range(len(msgs) - 1, -1, -1)
                    if msgs[i].role == "assistant"
                ),
                len(msgs) - 1,
            )
            span = max(end, 1)
            times.extend(
                start + (finish - start) * min(i, end) / span for i in range(len(msgs))
            )
            if msgs[end].role == "assistant":
                msgs[end].duration = max(0.0, finish - start)
        else:
            times.extend([None] * len(msgs))
        if run.direct and msgs and msgs[-1].role == "tool":
            msgs[-1].direct = True
        if run.cut and (said := [m for m in msgs if m.role != "tool"]):
            said[-1].cut = True
        outs.extend(msgs)
        ends.append(len(outs))
    for out, ts in zip(outs, _fill_gaps(times, created_at, updated_at)):
        out.timestamp = ts
    return _apply_tool_flags(outs, entries), ends


def user_turn_refs(runs: Runs) -> list[str | None]:
    """Each user turn's ref, in transcript order: ``"<run_id>:<n>"`` — its
    run's segment id and its place among that run's user turns.

    A run's segment is never appended to again (a rewind only cuts a run's
    tail; new turns always start a new run), so a ref once cut never comes
    back naming another turn — unlike a turn's position, which a rewind and a
    retry reuse.
    """
    refs: list[str | None] = []
    for run in runs:
        n = 0
        for e in run.entries:
            if isinstance(e, InputEntry) and e.role == "user":
                refs.append(f"{run.run_id}:{n}" if run.run_id else None)
                n += 1
    return refs


def stamp_refs(outs: list[MessageOut], runs: Runs) -> list[MessageOut]:
    """Give each user message its ref (see :func:`user_turn_refs`). When the
    counts disagree nothing is stamped: no ref beats a wrong one."""
    users = [o for o in outs if o.role == "user"]
    refs = user_turn_refs(runs)
    if len(users) == len(refs):
        for out, ref in zip(users, refs):
            out.ref = ref
    return outs


def _message_spans(entries: list[TranscriptEntry]) -> list[tuple[int, int]]:
    """The ``(first, last)`` entry indices of each message
    ``entries_to_messages(drop_system_entries(entries))`` makes, in order: an
    input or a tool result is one; a stretch of reasoning, text and calls is
    one answer. System entries make none, and never break a stretch."""
    spans: list[tuple[int, int]] = []
    answering = False
    for i, e in enumerate(entries):
        if isinstance(e, InputEntry) and e.role == "system":
            continue
        part = not isinstance(e, (InputEntry, ToolResultEntry))
        if part and answering:
            spans[-1] = (spans[-1][0], i)
        else:
            spans.append((i, i))
        answering = part
    return spans


def user_turn_places(entries: list[TranscriptEntry]) -> list[tuple[int, int | None]]:
    """Each user turn of a run's ``entries`` and its reply, as message actions
    name them (``msg.entry`` on the page): the turn's index, and the first
    index of the first answer after it, before the next user turn — None when
    none came. The ``at.first`` :func:`stamp_places` gives those messages."""
    places: list[tuple[int, int | None]] = []
    for first, _ in _message_spans(entries):
        e = entries[first]
        if isinstance(e, InputEntry):
            places.append((first, None))
        elif places and places[-1][1] is None and not isinstance(e, ToolResultEntry):
            places[-1] = (places[-1][0], first)
    return places


def stamp_places(outs: list[MessageOut], runs: Runs) -> list[MessageOut]:
    """Give each message of a finished run the entries it is made of (see
    :class:`~lovia.web.schemas.MessageAt`). When the counts disagree nothing
    is stamped, as for refs."""
    places = [
        (run.run_id, span) for run in runs for span in _message_spans(run.entries)
    ]
    said = [o for o in outs if o.role != "context_compacted"]
    if len(said) == len(places):
        for out, (run_id, (first, last)) in zip(said, places):
            if run_id is not None:
                out.at = MessageAt(run=run_id, first=first, last=last)
    return outs


def segment_timing(meta: dict[str, Any] | None) -> tuple[float, float] | None:
    """A segment's recorded ``(started_at, finished_at)``, or None."""
    timing = (meta or {}).get(TIMING_META_KEY)
    if isinstance(timing, dict):
        start, finish = timing.get("started_at"), timing.get("finished_at")
        if isinstance(start, (int, float)) and isinstance(finish, (int, float)):
            return float(start), float(finish)
    return None


def segment_direct(meta: dict[str, Any] | None) -> bool:
    """Whether a segment's run answered with its last tool result."""
    return (meta or {}).get(DIRECT_META_KEY) is True


def segments_runs(segments: list[Segment]) -> Runs:
    return [
        Run(
            seg.run_id,
            seg.entries,
            segment_timing(seg.meta),
            segment_direct(seg.meta),
            (seg.meta or {}).get(CUT_META_KEY) is True,
        )
        for seg in segments
    ]


def segments_to_out(
    segments: list[Segment], *, created_at: float, updated_at: float
) -> list[MessageOut]:
    """Project run ``segments`` to the session-detail message shape (see
    :func:`_runs_to_out`), splicing a synthetic ``context_compacted`` entry
    for each compaction notice a run recorded in its ``meta``, where it
    happened (:func:`notice_places`); each borrows the timestamp of the
    message it follows."""
    runs = segments_runs(segments)
    outs, ends = _runs_to_out(runs, created_at=created_at, updated_at=updated_at)
    # Insert from last to first so earlier indices stay valid.
    for i in reversed(range(len(segments))):
        start = ends[i - 1] if i else 0
        for at, notice in reversed(notice_places(segments[i])):
            pos = start + at
            outs.insert(
                pos,
                MessageOut(
                    role="context_compacted",
                    content=None,
                    compaction=notice,
                    timestamp=outs[pos - 1].timestamp if pos > 0 else created_at,
                ),
            )
    return stamp_places(stamp_refs(outs, runs), runs)


def notice_places(segment: Segment) -> list[tuple[int, dict[str, Any]]]:
    """A run's compaction notices, in order, each with how many of the run's
    messages come before it: those its ``position`` entries make, so the card
    sits above what the call it shaped said. A notice with no position (one
    dict, as older segments hold) goes at the run's end."""
    raw = (segment.meta or {}).get(NOTICE_META_KEY)
    notices = [raw] if isinstance(raw, dict) else raw if isinstance(raw, list) else []
    if not notices:
        return []
    count = len(entries_to_messages(drop_system_entries(segment.entries)))
    places: list[tuple[int, dict[str, Any]]] = []
    for notice in notices:
        if not isinstance(notice, dict):
            continue
        position = notice.get("position")
        at = count
        if isinstance(position, int) and not isinstance(position, bool):
            head = drop_system_entries(segment.entries[: max(position, 0)])
            at = min(count, len(entries_to_messages(head)))
        places.append((at, notice))
    return sorted(places, key=lambda p: p[0])


def view_messages(
    runs: Runs, *, created_at: float, updated_at: float
) -> list[MessageOut]:
    """Project session history + a run in flight to the session-detail message
    shape (see :func:`_runs_to_out`), refs and places stamped. Shared by ``GET
    /api/sessions/{id}`` and the live re-attach snapshot so both render
    byte-identically."""
    outs, _ = _runs_to_out(runs, created_at=created_at, updated_at=updated_at)
    return stamp_places(stamp_refs(outs, runs), runs)


def export_messages(
    segments: list[Segment],
) -> tuple[list[TranscriptEntry], list[Message], set[int]]:
    """A chat's entries and messages for an export, and the indices of the
    messages that are their run's answer: the tool result a ``return_direct``
    tool ended its run with. Run by run, as :func:`_runs_to_out` projects."""
    entries: list[TranscriptEntry] = []
    msgs: list[Message] = []
    answers: set[int] = set()
    for seg in segments:
        own = entries_to_messages(seg.entries)
        entries.extend(seg.entries)
        msgs.extend(own)
        if segment_direct(seg.meta) and own and own[-1].role == "tool":
            answers.add(len(msgs) - 1)
    return entries, msgs, answers


def message_to_json_dict(
    m: Message, *, flags: ToolFlags | None = None, direct: bool = False
) -> dict[str, Any]:
    """One message in the JSON-export envelope.

    ``tool_call_id``/``name`` are included so a consumer can attribute a tool
    *result* message back to the call it answers (results don't carry the tool
    name themselves). A result also carries ``is_error`` and its ``images``
    (its ``flags`` from :func:`tool_result_flags`), as the session view does,
    and ``direct``: whether it is its run's answer (:func:`export_messages`).
    """
    out: dict[str, Any] = {
        "role": m.role,
        "content": _content(m),
        "reasoning": m.reasoning,
        "tool_calls": _tool_calls(m),
        "tool_call_id": m.tool_call_id,
        "name": m.name,
    }
    if m.role == "tool" and m.tool_call_id:
        failed, stubs = flags or (False, [])
        out["is_error"] = failed
        out["images"] = [i.model_dump() for i in stubs]
        out["direct"] = direct
    return out


def export_txt(msgs: list[Message], *, answers: Collection[int] = ()) -> str:
    """Render a transcript as plain text; ``answers`` (see
    :func:`export_messages`) read as the assistant's."""
    lines: list[str] = []
    for i, m in enumerate(msgs):
        text = display_text(m)
        if text:
            role = "assistant" if i in answers else m.role
            lines.append(f"## {role.upper()}\n\n{text}\n")
        for tc in m.tool_calls:
            lines.append(f"### Tool: {tc.name}\n```\n{tc.arguments}\n```\n")
    return "\n".join(lines)


def export_md(
    msgs: list[Message],
    *,
    title: str,
    session_id: str,
    answers: Collection[int] = (),
) -> str:
    """Render a transcript as Markdown.

    Reasoning is a *visible* blockquote (not a collapsed ``<details>``) so it
    survives a Markdown→PDF conversion, and it precedes the answer under one
    heading — the model reasons first, so the export mirrors that order.
    ``answers`` (see :func:`export_messages`) read as the assistant's text.
    """
    lines: list[str] = [f"# {title}\n", f"*Session: `{session_id}`*\n"]
    # A tool *result* message has no name of its own; map call id → name so it
    # can be labelled with the tool it came from. Skip empty ids: some providers
    # default a missing tool-call id to "", which would collide and mislabel
    # results that also have no id.
    tool_names = {tc.id: tc.name for m in msgs for tc in m.tool_calls if tc.id}
    for i, m in enumerate(msgs):
        text = display_text(m)
        if i in answers:
            if text.strip():
                lines.append(f"### Assistant\n\n{text}\n")
            continue
        if m.role == "tool":
            if not text.strip():
                continue
            name = (
                tool_names.get(m.tool_call_id) if m.tool_call_id else None
            ) or m.name
            label = f"Tool result: `{name}`" if name else "Tool result"
            lines.append(f"**{label}**\n\n```\n{text}\n```\n")
            continue
        if text or m.reasoning or m.tool_calls:
            lines.append(f"### {m.role.capitalize()}\n")
        if m.reasoning:
            quoted = "\n".join(
                f"> {ln}" if ln.strip() else ">" for ln in m.reasoning.splitlines()
            )
            lines.append(f"> **💭 Thinking**\n>\n{quoted}\n")
        if text:
            lines.append(f"{text}\n")
        for tc in m.tool_calls:
            lines.append(f"**Tool: `{tc.name}`**\n\n```json\n{tc.arguments}\n```\n")
    return "\n".join(lines)
