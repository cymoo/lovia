"""Mutable state owned by the run loop.

Three layers, by lifetime:

* :class:`ActiveAgent` — everything *derived from the active agent*: its
  resolved provider chain, tool set, structured-output contract, workspace
  session, and plugin contributions. A handoff rebuilds this wholesale and
  swaps it in a single assignment, so per-agent state can never drift apart.
* :class:`RunState` — everything that changes while a run executes but is
  *not* tied to one agent (the transcript, turn counter, token bookkeeping,
  the per-run instruction addendum, ...). It *embeds* the run's
  :class:`~lovia.run_context.RunContext` (the public surface handed to
  tools/guardrails/hooks) and holds the current :class:`ActiveAgent`.
* :class:`ModelTurnResult` — scratch for a single model call, populated by
  :func:`~lovia.runtime.model_turn.stream_model_turn` (an async generator
  cannot ``return`` a value, so it fills in an accumulator instead).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..agent import Agent
from ..messages import AssistantTurn
from ..output import StructuredOutput
from ..providers.base import Provider
from ..run_context import RunContext
from ..tools import Tool
from ..transcript import TranscriptEntry

if TYPE_CHECKING:
    from ..events import CompactionNotice
    from ..guardrails import InputGuardrail, OutputGuardrail, ToolGuardrail
    from ..handoff import _HandoffSignal
    from ..hooks import AgentHooks
    from ..plugins import ViewInjector
    from ..workspace.protocol import WorkspaceSession


@dataclass
class PluginActivation:
    """Aggregated per-run contributions from all of an agent's plugins.

    Built by :meth:`RunLoop._activate_plugins`, which awaits each plugin's
    ``setup`` and concatenates the resulting :class:`~lovia.plugins.PluginInstance`
    contributions into one bundle per active agent. Each field maps to one fixed
    slot in the loop: ``tools`` are merged into the active agent's tool set;
    ``view_injectors`` run every turn to append transient entries to the model
    view; ``instructions`` are folded into the system prompt; ``hooks`` receive
    every event alongside the agent's own; the guardrails are merged with the
    agent's own at the loop's existing input/output checkpoints (the loop keeps
    the abort).
    """

    tools: list[Tool] = field(default_factory=list)
    view_injectors: list["ViewInjector"] = field(default_factory=list)
    instructions: list[str] = field(default_factory=list)
    hooks: list["AgentHooks"] = field(default_factory=list)
    input_guardrails: list["InputGuardrail"] = field(default_factory=list)
    output_guardrails: list["OutputGuardrail"] = field(default_factory=list)
    tool_guardrails: list["ToolGuardrail"] = field(default_factory=list)


@dataclass
class ActiveAgent:
    """All state resolved from the currently active agent.

    Built once at bootstrap and rebuilt wholesale on each handoff (see
    :meth:`RunLoop._resolve_active`). Bundling it means a handoff swaps a single
    field instead of hand-assigning a half-dozen related ones that must stay in
    sync. ``RunContext.agent``/``RunContext.workspace`` mirror ``agent`` and
    ``workspace`` here so user code sees the same active agent and workspace;
    :meth:`RunState.activate` keeps the two in step.

    ``provider`` is the active agent's resolved provider (resolved once per
    agent so its HTTP client is reused across turns; a provider built from a
    string spec is closed when the run ends, a user-supplied instance is left
    to its owner). ``plugins`` bundles every plugin contribution for this
    agent — see :class:`PluginActivation`; ``plugins.tools`` have already been
    merged into ``tools_by_name``.
    """

    agent: Agent[Any]
    provider: Provider
    structured_output: StructuredOutput | None
    tools_by_name: dict[str, Tool]
    workspace: "WorkspaceSession | None" = None
    plugins: PluginActivation = field(default_factory=PluginActivation)


@dataclass
class RunState:
    """Everything that changes while one run executes, minus per-agent state.

    The loop creates this in its bootstrap phase and mutates it in place. The
    split from :class:`~lovia.run_context.RunContext` is by audience: ``run_ctx``
    is the public surface user code (tools, guardrails, hooks) receives;
    everything else here is private loop machinery. State derived from the
    active agent lives in :class:`ActiveAgent` (``active``) and is swapped as a
    unit on handoff; ``agent`` and ``transcript`` are views so the active agent
    and the live transcript have a single source of truth.
    """

    run_ctx: RunContext[Any]
    active: ActiveAgent
    # Persisted to RunSnapshot and restored on resume. The last count any call
    # reported — the run's "how full is the context" figure.
    last_input_tokens: int | None = None
    # What the context policy calibrates against: the *latest* call's own
    # count, or None when that call reported none — pairing an older call's
    # (another model's, after a handoff) with this view would mis-calibrate.
    # Cleared once handed to a compaction; a fresh run seeds it from the
    # session segment whose context_state it inherits.
    calibration_tokens: int | None = None
    # ``ContextResult.view_id`` of the latest compaction's view — the view the
    # next ``calibration_tokens`` will measure. Handed back with it as
    # ``last_view_id``, and carried with it in the session segment, so the
    # policy can tell whether the count is of a view it estimated.
    calibration_view: str | None = None
    # The context policy's carried state, opaque to the loop: sticky compaction
    # decisions + calibration. Round-tripped through the checkpoint (resume) and
    # the session-segment ``meta`` (next run) under the same name, ``context_state``.
    context_state: dict[str, Any] = field(default_factory=dict)
    # When the run first started (epoch seconds) — persisted to RunSnapshot so a
    # resumed run keeps it — for the finished segment's ``timing`` meta. ``None``
    # when resumed from a snapshot that predates it: the segment goes untimed.
    started_at: float | None = None
    # Tool calls the model requested in this run (not ones in a supplied
    # input history), persisted so a resumed budget keeps counting.
    tool_calls: int = 0
    # The budget seconds earlier legs ran (the snapshot's ``elapsed``): saved
    # again as is by a leg that runs without a budget of its own.
    elapsed_before: float = 0.0
    # The run's most recent compaction, as a typed
    # :class:`~lovia.events.CompactionNotice`. Stowed (as a dict) under
    # ``context_notice`` in the finished segment's ``meta`` by ``_persist_session``
    # so the web UI can replay it on reload. Not persisted across resume: a
    # resumed run re-captures if it compacts again.
    context_notice: "CompactionNotice | None" = None
    # The output-repair and continue rounds this run has used, and where in
    # ``run_entries`` a final answer not yet judged begins (``None`` when none
    # is pending). Persisted together as ``RunHead.output_step``.
    output_repair_attempts: int = 0
    output_continues: int = 0
    candidate_start: int | None = None
    # Where in ``run_entries`` the turn whose tool calls are running begins:
    # past what the mailbox delivered for it, before the model's output (set
    # with that output, ``None`` for an answer — ``candidate_start`` then).
    # A fork spawned by one of those calls gets the transcript up to here.
    # Persisted in ``output_step``: a resume may run them, a fork among them.
    turn_start: int | None = None
    # Whether the run has input that passed the input guardrails. Until it
    # has, nothing of it is saved: a snapshot would be resumed with no check,
    # handing the model an input that was refused, or never judged. Not
    # persisted: a snapshot exists only past that point.
    admitted: bool = False
    turns: int = 0
    # The most recent model turn's provider-reported finish reason ("stop",
    # "length", "tool_calls", ...). Surfaced on RunResult so callers can tell
    # a complete answer from a max_tokens-truncated one, and read by the tool
    # phase to tell a call cut off mid-arguments from bad JSON. Persisted in
    # ``RunHead.output_step``: whatever a resume settles (pending calls, a
    # pending answer) came from that turn.
    last_finish_reason: str | None = None
    # Per-run system-prompt addendum (``extra_instructions``). Run-scoped: it is
    # appended to every active agent's instructions, including agents reached
    # via handoff.
    extra_instructions: str | None = None
    # Set by the tool phase when a handoff tool fired; consumed by the loop.
    pending_handoff: "_HandoffSignal | None" = None
    # Tool calls, by call id, that may have started and have no result yet:
    # counted up right before a tool body runs, down when its result lands
    # (or it puts itself off with RunSuspended). Seeded on resume from the
    # snapshot's ``in_flight``; the terminal save writes it back there. A
    # resume does not rerun these unless their tool is idempotent.
    in_doubt: Counter[str] = field(default_factory=Counter)
    # Boundary between prior session history and THIS run's own entries in the
    # live transcript: ``run_start`` is the index where this run's first entry
    # (its opening input) begins — just past ``[system] + prior history``. The
    # transcript only ever grows by appends, and a handoff merely swaps the
    # leading system entry (see ``_reset_transcript_for_handoff``), so the run's
    # contribution stays contiguous at ``transcript[run_start:]`` for the whole
    # run — that slice is what the Session and checkpoint persist. Not itself
    # persisted: on resume the checkpoint's entries ARE this run's entries, so
    # ``run_start`` is re-derived past the reloaded history.
    run_start: int = 0
    # Leading entries (0 or 1) the runner's own system prompt occupies at the
    # head of the transcript. Tracked explicitly — never inferred from
    # ``transcript[0].role`` — so a handoff swaps exactly the runner's head and
    # never mistakes a user-supplied leading ``system`` input entry (reachable
    # under a systemless agent) for it. Re-derived at bootstrap; not persisted.
    system_head_len: int = 0

    @property
    def agent(self) -> Agent[Any]:
        """The active agent. Mirror of ``active.agent`` / ``run_ctx.agent``."""
        return self.active.agent

    @property
    def transcript(self) -> list[TranscriptEntry]:
        """The live transcript — the very list stored in ``run_ctx.entries``.

        Read/write the list in place (``append``/``extend``/``[:] =``); the
        loop relies on this alias so appended turns reach the model and the
        Session.
        """
        return self.run_ctx.entries

    @property
    def run_entries(self) -> list[TranscriptEntry]:
        """This run's own entries (input + everything it produced), across handoffs.

        Excludes the prior session history (that lives in the Session). It is the
        live tail ``transcript[run_start:]``: handoffs only swap the leading
        system entry, so the run's contribution stays contiguous here. This is
        exactly what the Session appends and the checkpoint stores.
        """
        return self.transcript[self.run_start :]

    @property
    def output_step(self) -> dict[str, Any]:
        """Where the run stands in settling its answer, as the head keeps it."""
        step: dict[str, Any] = {}
        if self.output_repair_attempts:
            step["repairs"] = self.output_repair_attempts
        if self.output_continues:
            step["continues"] = self.output_continues
        if self.candidate_start is not None:
            step["candidate"] = self.candidate_start
        if self.turn_start is not None:
            step["turn"] = self.turn_start
        if self.last_finish_reason is not None:
            step["finish"] = self.last_finish_reason
        return step

    def activate(self, active: ActiveAgent) -> None:
        """Swap the active agent and mirror its public surface onto ``run_ctx``.

        The single mutation point for a handoff: it replaces all per-agent
        derived state at once and keeps ``RunContext.agent``/``workspace`` (what
        user code sees) in step.
        """
        self.active = active
        self.run_ctx.agent = active.agent
        self.run_ctx.workspace = active.workspace


@dataclass
class ModelTurnResult:
    """Output of one streamed model call."""

    assistant: AssistantTurn | None = None
    turn_entries: list[TranscriptEntry] = field(default_factory=list)
    # The window the call's view was budgeted against (ContextResult.window).
    context_window: int | None = None


__all__ = ["ActiveAgent", "ModelTurnResult", "PluginActivation", "RunState"]
