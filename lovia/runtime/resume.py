"""Resume-side helpers: validate and rehydrate a checkpointed run.

The write side (persisting snapshots) lives in :mod:`lovia.runtime.checkpoint`.
This module is its counterpart — the pure functions :class:`RunLoop` uses to
rehydrate a snapshot's entries and to reconstruct the terminal result of an
already-completed run. Keeping them here (rather than in the public
facade) lets the loop own the whole start-vs-resume decision without a facade
<-> runtime import cycle.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from typing import Any

from ..agent import Agent
from ..checkpointer import IfRunExists, RunSnapshot
from ..exceptions import UserError
from ..schema import coerce_output
from ..transcript import ToolCallEntry, ToolResultEntry, TranscriptEntry
from .result import RunResult
from .tool_calls import wire_safe_arguments


# Policy for ``stream``/``run`` when ``run_id`` already has a snapshot in the
# checkpointer. ``run_id`` is meant as a per-run idempotency key (not a session
# id), so the default continues an existing run rather than duplicating it.
#
# * ``resume``  — continue an existing run, else start fresh (default).
# * ``restart`` — ignore any stored run and start fresh, overwriting it.
# * ``fail``    — raise if a run already exists.
# * ``resume_only`` — continue an existing run, else raise (resume a known run_id).


def normalize_replayed_entries(
    entries: list[TranscriptEntry],
) -> list[TranscriptEntry]:
    """Wire-safe copies of stored entries, for rehydrating a snapshot.

    The live loop normalizes a rejected call's transcript entry in memory,
    but the checkpoint had already persisted the original bytes — saves are
    append-only and the entry was written with its model turn, before the
    rejection ran. A snapshot can therefore carry non-wire-safe ``arguments``
    that every later request would re-send verbatim: invalid JSON 400s
    OpenAI-dialect endpoints, and the Anthropic serializer's ``json.loads``
    raises outright. Normalizing at the load boundary is idempotent, so every
    load also self-heals snapshots persisted before this existed.

    Calls **without** a matching result are left untouched: the resume drain
    is about to re-execute them, and its preflight rejection both produces
    the right model-facing error for the raw payload and normalizes the
    entry itself. Duplicate ids pair by occurrence, mirroring
    :func:`~lovia.runtime.loop.pending_tool_calls`.
    """
    unconsumed = Counter(
        entry.call_id for entry in entries if isinstance(entry, ToolResultEntry)
    )
    out: list[TranscriptEntry] = []
    for entry in entries:
        if isinstance(entry, ToolCallEntry) and unconsumed[entry.call_id] > 0:
            unconsumed[entry.call_id] -= 1
            normalized = wire_safe_arguments(entry.arguments)
            if normalized is not None:
                out.append(replace(entry, arguments=normalized))
                continue
        out.append(entry)
    return out


def result_from_completed_snapshot(
    agent: Agent[Any],
    snapshot: RunSnapshot,
    *,
    output_type: Any = None,
) -> RunResult:
    """Rebuild the :class:`RunResult` of an already-completed snapshot.

    ``agent`` is the agent the run was given; its ``output_type`` coerces the
    stored output unless ``output_type`` overrides it.
    """
    target_output_type = output_type if output_type is not None else agent.output_type
    output = snapshot.output
    if output is None and (snapshot.error or {}).get("type") == "OutputNotSerializable":
        raise UserError(
            f"Checkpoint {snapshot.run_id!r} completed, but its output is not JSON-safe.",
            hint="Rerun the task or use `CheckpointOptions(..., delete_on_success=True)` for non-serializable outputs.",
        )
    # A return_direct answer is the tool's text whatever the agent's type
    # (the run that gave it had ``output_type=str`` for that run).
    direct = snapshot.output_step.get("direct") is True
    if target_output_type is not str and not direct:
        output = coerce_output(target_output_type, output)
    elif output is None:
        output = ""
    finish = snapshot.output_step.get("finish")  # absent in pre-0.9.323 heads
    return RunResult(
        output=output,
        # Normalized like the replay path's session heal, so a caller that
        # republishes ``result.entries`` never re-sends non-wire-safe
        # arguments persisted before normalization existed.
        entries=normalize_replayed_entries(list(snapshot.entries)),
        usage=snapshot.usage.clone(),
        turns=snapshot.turns,
        finish_reason=finish if isinstance(finish, str) else None,
        last_input_tokens=snapshot.last_input_tokens,
        direct=direct,
    )


__all__ = [
    "IfRunExists",
    "normalize_replayed_entries",
    "result_from_completed_snapshot",
]
