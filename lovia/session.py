"""Session protocol.

A :class:`Session` stores the conversation history for a multi-turn chat. It
is an intentionally minimal async protocol; concrete implementations live in
:mod:`lovia.stores`.

The runner accepts an optional ``Session``; if provided, it loads prior entries
as the canonical provider input and, when a run finishes, **appends** that run's
own new entries as one segment. The store is **append-only**: a completed run is
never rewritten, so prior history is immutable. Application code controls the
``session_id`` so multi-user systems just key sessions by user / conversation id.

What counts as *finished* is the caller's call. The runner auto-appends a
segment only when a run **completes successfully**; an interrupted run is left in
its checkpoint, not here. Recording an interrupted run instead — appending its
partial transcript as a finished segment and dropping the checkpoint — is a
deliberate **caller** decision, since only the caller knows whether the
interruption will be resumed or abandoned (the bundled web UI does this when a
user stops a run). A finalized partial must still be tool-consistent; see
:func:`lovia.transcript.drop_dangling_tool_calls`.

Why :class:`TranscriptEntry` and not :class:`Message`?
The TranscriptEntry form is richer (it preserves reasoning, server-side tool
calls, and provider-specific metadata). Chat-style adapters can still flatten
entries via :func:`lovia.transcript.entries_to_messages`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .types import JsonObject
from .transcript import TranscriptEntry


@dataclass
class Segment:
    """One completed run's contribution to a session.

    A session is an append-only log of these: each finished run appends its own
    ``entries`` as one segment keyed by ``run_id``, with opaque per-run ``meta``
    (e.g. the context policy's carried cross-run state, or compaction notices —
    see ``STATE_META_KEY`` / ``NOTICE_META_KEY``). Stores persist ``meta``
    verbatim and never interpret it.
    """

    run_id: str
    entries: list[TranscriptEntry]
    meta: JsonObject | None = None


# Reserved keys the loop stows in a finished run's segment ``meta`` (stores
# persist ``meta`` verbatim and never interpret it — see :class:`Segment`). Each
# is stored under the same name the ``RunState`` field and the checkpoint use, so
# the carried state has one name everywhere:
#
# * ``context_state`` — the context policy's carried state (its sticky decisions
#   plus calibration), round-tripped into the next run's ``context_state`` so a
#   follow-up run resumes without re-deriving. The same blob the checkpoint
#   stores; opaque to the loop.
# * ``calibration`` — ``{"input_tokens", "view_id"}``: the real input-token
#   count of the run's final call and the ``ContextResult.view_id`` of the view
#   it sent. The next run hands both to its policy (``last_input_tokens`` /
#   ``last_view_id``), which pairs the count with its carried estimate only
#   when the ids match — so a run of single calls (plain chat) calibrates, and
#   a policy switch on the session can't mis-pair. Only read from the segment
#   whose ``context_state`` is carried.
# * ``context_notice`` — the run's compactions, a list of JSON-safe
#   ``CompactionNotice`` dicts, each with its ``position`` among the segment's
#   entries, that the web UI replays when a finished session is reloaded.
#   Older segments hold one dict (the run's last compaction, no position),
#   read as placed at the run's end.
# * ``timing`` — ``{"started_at", "finished_at"}`` in epoch seconds: when the
#   run first started (a resumed run keeps its original start) and when its
#   segment was written. Absent on segments from before it was recorded.
# * ``direct`` — ``True`` when the run's answer is its last tool result, from a
#   ``return_direct`` tool (``RunResult.direct``), not model text. Absent
#   otherwise: a run that merely ends on a tool result (a stopped one) is no
#   such answer.
# * ``cut`` — ``True`` when the run ended on a reply cut at the output token
#   limit (``RunResult.finish_reason`` is ``"length"``): its answer is partial,
#   or empty. Absent otherwise.
STATE_META_KEY = "context_state"
CALIBRATION_META_KEY = "calibration"
NOTICE_META_KEY = "context_notice"
TIMING_META_KEY = "timing"
DIRECT_META_KEY = "direct"
CUT_META_KEY = "cut"


class Session(Protocol):
    """A conversation transcript store keyed by ``session_id``.

    The contract is **append-only**: each finished run appends its own entries
    as one segment, ``segments`` returns them in run order, and stored history
    is never mutated. :meth:`segments` is the read primitive; :meth:`load` is a
    derived flat concatenation — a concrete default is provided, so an
    implementation that *subclasses* :class:`Session` only needs ``segments``,
    ``append``, and ``clear``. There is deliberately no ``replace`` — immutable
    history is what lets the runner persist only a run's delta and keeps
    cross-run state (run boundaries, per-run ``meta``) consistent.

    The bundled stores additionally provide two operator-invoked maintenance
    methods deliberately kept **off** this protocol (so custom stores need not
    implement them) — the sanctioned exceptions to append-only:
    ``trim_tool_results(...)`` truncates old stored tool outputs while
    preserving run and entry structure, and ``rewind(session_id,
    keep_entries=N)`` drops the transcript's tail (the primitive behind "edit
    & resend" / "regenerate"). See :mod:`lovia.stores.session`.
    """

    async def segments(self, session_id: str) -> list[Segment]:
        """Return every run :class:`Segment` for ``session_id``, in run order."""
        ...

    async def load(self, session_id: str) -> list[TranscriptEntry]:
        """Return the full transcript for ``session_id`` as one flat list.

        Defaults to flattening :meth:`segments`; a store may override it with a
        cheaper read.
        """
        out: list[TranscriptEntry] = []
        for seg in await self.segments(session_id):
            out.extend(seg.entries)
        return out

    async def append(
        self,
        session_id: str,
        entries: list[TranscriptEntry],
        *,
        run_id: str | None = None,
        meta: JsonObject | None = None,
    ) -> str:
        """Append one run's ``entries`` as a new segment; return its ``run_id``.

        ``run_id`` identifies the run and, when checkpointing, ties the segment
        to its checkpoint. Append is **idempotent** on it: appending again for a
        ``run_id`` already stored under ``session_id`` is a no-op, so re-issuing a
        completed run never duplicates it. When ``run_id`` is omitted the store
        generates a unique one and returns it. ``meta`` is opaque per-segment
        metadata (e.g. a future per-run summary/output); stores persist it
        verbatim and need not interpret it. The append should be atomic.
        """
        ...

    async def clear(self, session_id: str) -> None:
        """Drop the entire transcript for ``session_id``."""
        ...
