"""Internal runtime that drives an :class:`Agent` to completion.

This is the only place in the framework that touches mutable run state. It
orchestrates:

* Building the transcript from instructions, optional session history, and
  the user input.
* The turn loop: one iteration is one full turn — a model call followed by
  the execution of any tool calls it requested.
* Structured output, human approval, context compaction, checkpointing,
  and event hooks.

The public facade in :mod:`lovia.runner` owns the user-facing methods; this
module owns the orchestration. All mutable run state lives in
:class:`~lovia.runtime.run_state.RunState`.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging
import time
import uuid
from collections import Counter
from contextlib import AsyncExitStack, aclosing, suppress
from dataclasses import asdict, dataclass, field, replace
from typing import Any, AsyncGenerator, AsyncIterator, Awaitable, Callable

from .. import events
from .checkpoint import CheckpointWriter
from .resume import normalize_replayed_entries, result_from_completed_snapshot
from .model_turn import stream_model_turn
from .run_state import ActiveAgent, ModelTurnResult, PluginActivation, RunState
from .utils import (
    agent_model_label,
    input_preview,
    supports_json_schema,
    truncate_repr,
)
from .tool_calls import (
    CUT_FOR_MESSAGE,
    NOT_RUN_FOR_MESSAGE,
    PreflightResult,
    ToolCallProcessor,
    _landed,
    wire_safe_arguments,
)
from ..agent import Agent
from ..approvals import ApprovalChannel
from ..checkpointer import CheckpointOptions, RunSnapshot
from ..context import Compaction
from ..context.policy import CompactionRequest, ContextPolicy, ContextResult
from ..exceptions import (
    BudgetExceeded,
    ContextOverflowError,
    GuardrailTripped,
    MaxTurnsExceeded,
    OutputValidationError,
    RunCancelled,
    RunSuspended,
    UserError,
)
from ..guardrails import InputGuardrail, input_rejection, output_verdict
from ..log_config import CURRENT_AGENT
from ..hooks import dispatch
from ..steering import Mailbox
from ..tools.progress import ProgressSlot, _slot as _progress_slot
from ..transcript import (
    AssistantTextEntry,
    InputEntry,
    ReasoningEntry,
    ToolCallEntry,
    ToolResultEntry,
    TranscriptEntry,
    as_new_input,
    known_fields,
    leading_system_count,
    messages_to_entries,
    to_json_safe,
    unanswered_tool_calls,
)
from ..messages import AssistantTurn, Message, ToolCall, Usage
from ..output import (
    DefaultOutputRepair,
    StructuredOutput,
    format_output_instructions,
    loads_lenient,
    parse_structured_output,
    resolve_structured_output,
)
from ..providers.base import (
    Provider,
    context_window,
    discover_context_window,
    supports_vision,
)
from ..reliability import CancelToken, RetryPolicy, RunBudget
from ..run_context import ForkSeed, RunContext
from .result import RunResult
from ..session import (
    CALIBRATION_META_KEY,
    CUT_META_KEY,
    DIRECT_META_KEY,
    NOTICE_META_KEY,
    STATE_META_KEY,
    TIMING_META_KEY,
    Segment,
    Session,
)
from ..tools import Tool
from ..tracing import NoopTracer, Span, Tracer, record_run_end, run_span

logger = logging.getLogger(__name__)

# Sentinel distinguishing "no final output yet" from a legitimate ``None``
# output (e.g. an Optional output_type).
_UNSET: object = object()

# Sentinel distinguishing a policy that declares ``context_window`` and left it
# unset (ask the endpoint) from one that has no such field at all (never needs
# a window — don't spend a request on it).
_NO_WINDOW_FIELD: object = object()

# After a context overflow, retry the model call only if reactive compaction
# shrank the estimated prompt below this fraction of the size that failed.
# Deliberately permissive — it exists to skip near-no-op retries, not to
# second-guess a real shrink.
_RETRY_SHRINK_FACTOR = 0.95

# What a reply cut at the output token limit before any text or tool call is
# answered with, and how many such replies in a row get it: each can cost a
# full output budget.
_CUT_PROMPT = (
    "Your last reply was cut off at the output token limit (finish_reason=length) "
    "before it gave an answer or called a tool, so nothing of it was kept. "
    "Keep your reasoning short, and answer or call a tool now."
)
_CUT_RETRIES = 2

_logged_once: set[tuple[object, ...]] = set()


def _log_once(*key: object) -> bool:
    """True the first time ``key`` is seen this process.

    For static per-model facts (an unreported context window, a tool withheld
    from a text-only model) that would otherwise repeat on every run.
    """
    if key in _logged_once:
        return False
    _logged_once.add(key)
    return True


def _carried_count(meta: dict[str, Any]) -> tuple[int | None, str | None]:
    """The previous run's final count and the id of the view it measured,
    from a segment's ``meta`` — both or neither. Tolerant of whatever a store
    persisted (``meta`` is stored verbatim)."""
    carried = meta.get(CALIBRATION_META_KEY)
    if not isinstance(carried, dict):
        return None, None
    tokens, view_id = carried.get("input_tokens"), carried.get("view_id")
    if (
        isinstance(tokens, int)
        and not isinstance(tokens, bool)
        and tokens > 0
        and isinstance(view_id, str)
    ):
        return tokens, view_id
    return None, None


class RunLoop:
    """The event-producing async iterator behind :meth:`Runner.stream`.

    Construction wires up configuration; :meth:`stream` drives the run. All
    per-run mutable state lives in a :class:`RunState` created during
    bootstrap.
    """

    def __init__(
        self,
        *,
        agent: Agent[Any],
        user_input: "str | list[Message]",
        deps: object,
        output_type_override: object | None = None,
        extra_instructions: "str | None" = None,
        max_turns: int,
        budget: RunBudget | None = None,
        cancel_token: CancelToken | None = None,
        mailbox: Mailbox | None = None,
        retry: RetryPolicy | None = None,
        context_policy: ContextPolicy | None = None,
        session: Session | None,
        session_id: str | None,
        checkpoint: CheckpointOptions | None = None,
        tracer: Tracer | None = None,
        parent_usage: Usage | None = None,
    ) -> None:
        if session is not None and session_id is None:
            raise UserError("session_id is required when session is provided")
        self.agent = agent
        self.user_input = user_input
        self.deps = deps
        self.session = session
        self.session_id = session_id
        self.max_turns = max_turns
        self.parent_usage = parent_usage
        self.budget = budget
        # Always hold a token so it can be exposed on RunContext (for tools and
        # hooks to call cancel()) and inherited by agent-as-tool sub-runs. When
        # the caller didn't pass one, a fresh token is never canceled, so this
        # is behaviourally identical to the old None for callers who don't reach
        # for it.
        self.cancel_token = cancel_token or CancelToken()
        # Inbound steering channel (the dual of cancel_token, given the same
        # treatment): always hold one so it can be exposed on RunContext for
        # tools and hooks to push into. A runner-created default has no outside
        # reference — anything still queued when the run ends is unreachable —
        # so the leftover hand-off to a next run only works for caller-supplied
        # mailboxes. Not ``or``: an *empty* Mailbox is falsy (``__bool__``) and
        # must not be swapped out for a fresh one.
        self.mailbox = mailbox if mailbox is not None else Mailbox()
        # Run-scoped observability. ``None`` → NoopTracer at stream() time, so
        # instrumentation stays free. A run-level knob, like budget/cancel_token.
        self.tracer = tracer
        self.retry = retry
        # Belt for direct RunLoop construction; the public path (Runner)
        # already resolved this to the agent's policy. Compaction() sizes
        # itself to the provider's advertised window at call time.
        self.context_policy: ContextPolicy = context_policy or Compaction()
        # As given (``None`` when none was): what a fork of this run inherits.
        self._given_policy = context_policy
        # Every run has an id: the checkpoint's when there is one, else one minted
        # here. The run context, the run span and the session segment all name
        # the run by it.
        self.run_id: str = (
            checkpoint.resolved_run_id if checkpoint is not None else uuid.uuid4().hex
        )
        self.checkpointer = checkpoint.checkpointer if checkpoint is not None else None
        # Resolved lazily in ``_resolve_resume``: a snapshot passed in directly,
        # or one loaded by ``run_id`` per the ``if_run_exists`` policy.
        self.resume_from = checkpoint.resume_from if checkpoint is not None else None
        self.if_run_exists = (
            checkpoint.if_run_exists if checkpoint is not None else "resume"
        )
        self.extra_instructions = extra_instructions
        # ``output_type=None`` means "use the agent's output_type"; any other
        # value is a run-wide final-output contract.
        self.output_type_override = output_type_override
        self.approvals = ApprovalChannel()
        self.checkpoints = CheckpointWriter(
            checkpointer=self.checkpointer,
            run_id=self.run_id,
            delete_on_success=(
                checkpoint.delete_on_success if checkpoint is not None else False
            ),
        )

    # ------------------------------------------------------------------ #
    # Stream driver
    # ------------------------------------------------------------------ #

    async def stream(self) -> AsyncIterator[events.Event]:
        # A fresh run starts when it is called: slow setup (plugins, history,
        # the system prompt) is part of the time it took.
        self._invoked_at = time.time()
        agent = self.agent
        tracer: Tracer = self.tracer or NoopTracer()

        # Log-attribution tag for the run.
        token = CURRENT_AGENT.set(agent.name)
        # Until it ends, Mailbox.interrupt() requests are this run's.
        done_reading = self.mailbox._read()
        try:
            with run_span(tracer, agent=agent.name, run_id=self.run_id) as span:
                # Closed with this stream, down to the tool phase: a consumer
                # closing it stops the tools then and there (see _tool_phase).
                async with aclosing(self._stream_inner(tracer, span)) as inner:
                    async for ev in inner:
                        yield ev
        finally:
            done_reading()
            # reset() raises if the generator is finalized from a different
            # task than the one that started it; the stale tag is cosmetic.
            with suppress(ValueError):
                CURRENT_AGENT.reset(token)

    @staticmethod
    def _input_guardrails(state: RunState) -> "list[InputGuardrail]":
        return state.agent.input_guardrails + state.active.plugins.input_guardrails

    async def _admit_opening(self, state: RunState) -> bool:
        """Ask the input guardrails about each ``user`` message of the opening
        input, and raise :class:`GuardrailTripped` for the first one refused.
        Returns whether the input held such a message at all.

        A message joins the transcript once it has passed, so a guardrail
        finds in ``ctx.entries`` what was accepted before the one it is asked
        about — as it does for a message from the mailbox.
        """
        opening = state.transcript[state.run_start :]
        users = [e for e in opening if isinstance(e, InputEntry) and e.role == "user"]
        guardrails = self._input_guardrails(state)
        if not guardrails or not users:
            return bool(users)
        del state.transcript[state.run_start :]
        for entry in opening:
            if isinstance(entry, InputEntry) and entry.role == "user":
                reason = await input_rejection(
                    guardrails,
                    Message(role="user", content=entry.content, origin=entry.origin),
                    state.run_ctx,
                )
                if reason is not None:
                    raise GuardrailTripped(f"input guardrail: {reason}")
            state.transcript.append(entry)
        return True

    async def _take_mailbox(self, state: RunState) -> AsyncIterator[events.Event]:
        """Take the messages queued at this turn's start, one at a time.

        Each is put to the input guardrails while still queued, and removed
        only once they have answered: a stop during a check leaves it and the
        ones behind it in the mailbox, and a withdrawal in that time is
        honored. An accepted message becomes an ``InputEntry`` the model sees
        on its next call, with an :class:`events.InputInjected`; a
        refused one is dropped, with a :class:`events.InputRejected`. What is
        pushed meanwhile waits for the next turn; what is pushed after the
        last turn stays queued, for a caller who supplied the mailbox.
        """
        guardrails = self._input_guardrails(state)
        for queued in self.mailbox.pending():
            if all(queued.token != item.token for item in self.mailbox.pending()):
                continue  # withdrawn while an earlier one was checked: unasked
            reason = None
            if guardrails:
                reason = await input_rejection(
                    guardrails,
                    Message(role="user", content=queued.content, origin=queued.origin),
                    state.run_ctx,
                )
            if not self.mailbox.remove(queued.token):
                continue  # withdrawn while it was checked
            if reason is not None:
                yield await self._emit(
                    state,
                    events.InputRejected(
                        token=queued.token,
                        origin=queued.origin,
                        reason=reason,
                        turn=state.turns,
                    ),
                )
                continue
            state.transcript.append(
                InputEntry(role="user", content=queued.content, origin=queued.origin)
            )
            # In the transcript now: whatever ends the run from here on, even
            # a hook cancelled over the event below, leaves a snapshot with it.
            state.admitted = True
            yield await self._emit(
                state,
                events.InputInjected(
                    content=queued.content,
                    turn=state.turns,
                    origin=queued.origin,
                    token=queued.token,
                ),
            )

    async def _stream_inner(
        self, tracer: Tracer, span: Span
    ) -> AsyncGenerator[events.Event, None]:
        owner = asyncio.current_task()
        async with AsyncExitStack() as resources:
            completed = await self._resolve_resume()
            span.set_attribute(
                "resumed", completed is not None or self.resume_from is not None
            )
            if completed is not None:
                # Already-completed run: replay terminal events only. No
                # bootstrap, guardrails, or hooks — those ran on the original
                # completion. Spend is settled up front, like a failed run's:
                # it is real whether or not the replay below succeeds.
                if self.parent_usage is not None:
                    self.parent_usage.add(completed.usage)
                if self.session is not None:
                    # Heal the crash window between checkpoint completion and
                    # session append: ``Session.append`` is idempotent on
                    # ``run_id``, so when the original completion already
                    # persisted this is a no-op — and when it crashed first,
                    # the session would otherwise be missing this run forever.
                    # Same order as normal completion: session, then discard.
                    await self._append_session_segment(
                        normalize_replayed_entries(list(completed.entries)),
                        context_state=dict(completed.context_state),
                        # Not in snapshots either: the next run skips one
                        # calibration sample.
                        calibration=None,
                        notices=_snapshot_notices(completed),
                        # It finished when its completion was checkpointed.
                        timing=(completed.started_at, completed.updated_at),
                        direct=completed.output_step.get("direct") is True,
                        cut=completed.output_step.get("finish") == "length",
                    )
                try:
                    result = result_from_completed_snapshot(
                        self.agent,
                        completed,
                        output_type=self.output_type_override,
                    )
                except UserError:
                    # The output can never be rehydrated (not JSON-safe); the
                    # session segment above was all the snapshot had left to
                    # give, so apply ``delete_on_success`` rather than leave
                    # the run stuck. Any other failure (an ``output_type``
                    # the stored output doesn't fit) keeps it for a retry.
                    await self.checkpoints.discard_completed()
                    raise
                await self.checkpoints.discard_completed()
                yield events.RunStarted(agent=self.agent)
                yield events.RunCompleted(result=result)
                return

            state = await self._bootstrap(resources)
            processor = ToolCallProcessor(
                approvals=self.approvals,
                cancel_token=self.cancel_token,
                budget=self.budget,
            )

            run_completed = False
            announced = False  # RunCompleted has gone out (or is going)
            turn_durable = True
            state.admitted = self.resume_from is not None
            try:
                yield await self._emit(state, events.RunStarted(agent=state.agent))

                if not state.admitted:
                    # A run given no message of its own (a serving layer's
                    # next leg, started on what is queued) is admitted by its
                    # first turn's mailbox instead.
                    state.admitted = await self._admit_opening(state)
                # After the check: the preview quotes the input.
                logger.info(
                    # Quote the free-text input so its spaces/"=" don't read as fields.
                    "run.start: agent=%r model=%s input='%s'",
                    state.agent.name,
                    agent_model_label(state.agent),
                    truncate_repr(input_preview(self.user_input)),
                )

                output: object = _UNSET
                if self.resume_from is not None:
                    async with aclosing(
                        self._drain_pending_calls(state, processor, tracer)
                    ) as drained:
                        async for ev in drained:
                            yield ev
                    if state.direct:
                        output = _direct_answer(state)
                if state.candidate_start is not None:
                    # The run was interrupted with a final answer saved but
                    # not yet judged: settle that one before any new request.
                    answer = "".join(
                        entry.content
                        for entry in state.run_entries[state.candidate_start :]
                        if isinstance(entry, AssistantTextEntry)
                    )
                    self.cancel_token.check()
                    state.run_ctx.turn = state.turns  # the turn that gave it
                    # That turn was cut short before it could end; it ends
                    # here, as it would have: after what is sent back, and
                    # before a rejection fails the run.
                    turn_ended = events.TurnEnded(agent=state.agent, turn=state.turns)
                    try:
                        output, sent_back = await self._settle_answer(
                            state, answer, state.last_finish_reason
                        )
                    except GuardrailTripped:
                        yield await self._emit(state, turn_ended)
                        raise
                    if sent_back is not None:
                        yield await self._emit(state, sent_back)
                    yield await self._emit(state, turn_ended)
                    if sent_back is not None:
                        # Before the next request: the round is spent, and
                        # the answer it was spent on is no longer pending.
                        await self.checkpoints.save_running(state)
                while output is _UNSET:
                    self._check_limits(state)
                    state.turns += 1
                    # Mirror the turn counter onto the public context so a tool
                    # or hook can tell which step of the loop it is running in.
                    state.run_ctx.turn = state.turns
                    # Not counted until it leaves a trace: a stop at its start
                    # event, or while a guardrail weighs a queued message, ends
                    # the turn before it began.
                    turn_durable = False
                    yield await self._emit(
                        state, events.TurnStarted(agent=state.agent, turn=state.turns)
                    )
                    # Fold in the messages injected since this turn's predecessor
                    # began, as ``user`` entries the model sees on this call.
                    taken = False
                    refused: str | None = None
                    while True:
                        async for ev in self._take_mailbox(state):
                            if isinstance(ev, events.InputRejected):
                                refused = refused or ev.reason
                            else:
                                taken = True
                            yield ev
                        # A run started on what was queued, all of it refused
                        # so far, has no instruction yet: what arrived during
                        # those checks is its to take before it gives up.
                        if state.admitted or refused is None or not self.mailbox:
                            break
                    if not state.admitted:
                        if refused is not None:
                            # Everything this run was started on was refused:
                            # the model has no new instruction to act on.
                            raise GuardrailTripped(f"input guardrail: {refused}")
                        state.admitted = True
                    if taken:
                        # Persist immediately: the messages are already consumed
                        # from the mailbox, so until the post-model save they
                        # would exist nowhere durable — a crash during the model
                        # call would silently drop them.
                        await self.checkpoints.save_running(state)
                    logger.debug(
                        "run.turn.start: agent=%r turn=%d",
                        state.agent.name,
                        state.turns,
                    )

                    turn = ModelTurnResult()
                    # Bracket the model call the way tool.start/tool.done bracket a
                    # tool, so a slow or hung provider is visible at INFO — not
                    # only after it returns.
                    logger.info(
                        "model.start: turn=%d model=%s",
                        state.turns,
                        agent_model_label(state.agent),
                    )
                    model_started = time.perf_counter()
                    async for ev in self._model_phase(state, turn, tracer):
                        yield ev
                    assistant = turn.assistant
                    if assistant is None:
                        # Provider exited without emitting ``done`` — shouldn't
                        # happen for well-behaved adapters, but be defensive.
                        raise RuntimeError(
                            "Provider stream ended without final message"
                        )
                    self._record_usage(state, assistant)
                    # Remembered for RunResult.finish_reason: the last turn's
                    # value is the run's final one.
                    state.last_finish_reason = assistant.finish_reason
                    logger.info(
                        "model.done: turn=%d tokens=%d(in=%d out=%d) finish=%s "
                        "tool_calls=%d dur=%.2fs",
                        state.turns,
                        assistant.usage.total_tokens,
                        assistant.usage.input_tokens,
                        assistant.usage.output_tokens,
                        assistant.finish_reason,
                        len(assistant.tool_calls),
                        time.perf_counter() - model_started,
                    )
                    if not assistant.tool_calls:
                        # A final answer, saved below before it is judged:
                        # mark where it begins, so a resume settles it rather
                        # than asking the model again.
                        state.candidate_start = len(state.run_entries)
                    state.turn_start = (
                        len(state.transcript) - state.run_start
                        if assistant.tool_calls
                        else None
                    )
                    state.transcript.extend(turn.turn_entries)
                    state.tool_calls += len(assistant.tool_calls)
                    # The turn has contributed entries to the transcript: from
                    # here on an abort must not roll back the turn counter —
                    # ``save_terminal`` persists these entries under this turn
                    # (so even a failing ``save_running`` below keeps the
                    # snapshot's turn count aligned with its entries).
                    turn_durable = True
                    yield await self._emit(
                        state,
                        events.ModelCallCompleted(
                            agent=state.agent,
                            turn=state.turns,
                            entries=turn.turn_entries,
                            usage=assistant.usage.clone(),
                            context_window=turn.context_window,
                            finish_reason=assistant.finish_reason,
                        ),
                    )
                    # Persist requested tool calls before executing them, so a
                    # crash mid-execution can resume by draining the calls
                    # that have no matching result yet.
                    await self.checkpoints.save_running(state)

                    if assistant.tool_calls:
                        async with aclosing(
                            self._tool_phase(
                                state, processor, assistant.tool_calls, tracer
                            )
                        ) as phase:
                            async for ev in phase:
                                yield ev
                        direct = _direct_answer(state)
                        if direct is not None:
                            async for ev in self._settle_direct(state, direct):
                                yield ev
                            if state.direct:
                                output = direct
                            continue  # the turn has ended in the settle
                    else:
                        try:
                            output, sent_back = await self._settle_answer(
                                state, assistant.content or "", assistant.finish_reason
                            )
                        except GuardrailTripped:
                            # The model's turn is over all the same: a hook
                            # that counts turns by this event must see it.
                            yield await self._emit(
                                state,
                                events.TurnEnded(agent=state.agent, turn=state.turns),
                            )
                            raise
                        if sent_back is not None:
                            yield await self._emit(state, sent_back)

                    yield await self._emit(
                        state, events.TurnEnded(agent=state.agent, turn=state.turns)
                    )
                    await self.checkpoints.save_running(state)

                result = await self._finalize_run(state, output, span)
                await self.checkpoints.complete(state, result.output)
                run_completed = True
                # The one settlement point for a successful sub-run; the
                # failure path below settles only when ``run_completed`` is
                # still False, so the two are mutually exclusive.
                if self.parent_usage is not None:
                    self.parent_usage.add(state.run_ctx.usage)
                # Append to the Session only AFTER the checkpoint is finalized.
                # Resume reloads history from the Session, so a run that is both
                # persisted there AND still resumable would double-count on
                # resume. Finalizing the checkpoint first keeps the run in
                # exactly one place; ``run_completed`` is already set, so a
                # failure here can't un-complete the checkpoint (no save_terminal).
                # A crash (or store error) between the two is healed on replay:
                # the completed-snapshot path above re-appends idempotently —
                # which is why the ``delete_on_success`` discard comes last.
                if self.session is not None:
                    await self._persist_session(state)
                await self.checkpoints.discard_completed()

                announced = True
                yield await self._emit(state, events.RunCompleted(result=result))
                logger.info(
                    "run.done: agent=%r turns=%d tokens=%d(in=%d out=%d)",
                    state.agent.name,
                    result.turns,
                    result.usage.total_tokens,
                    result.usage.input_tokens,
                    result.usage.output_tokens,
                )
            except BaseException as exc:
                if (
                    isinstance(exc, GeneratorExit)
                    and asyncio.current_task() is not owner
                ):
                    # Collected rather than closed: finalized from a task of
                    # its own, possibly after a newer leg of this run_id took
                    # over its checkpoint — write nothing (#804).
                    raise
                # A cancel that lands while the run is ending (an anyio scope
                # cancels again at every await): the ending goes on, then it
                # leaves here unless ``exc`` is a cancel already.
                cut: asyncio.CancelledError | None = None
                # Closed by its consumer, the run stops as a cancel stops it:
                # saved as interrupted, with what it cut mid-call.
                if not run_completed:
                    if not turn_durable:
                        # The in-flight turn left nothing in the transcript.
                        state.turns = max(0, state.turns - 1)
                    # Symmetric with run.done: a run that ends by exception is
                    # logged too, keyed off the same classifier the checkpoint
                    # uses so the level matches the snapshot status. No exc_info —
                    # the exception is re-raised below, so the caller still gets
                    # the traceback; this just adds the run-scoped summary it lacks.
                    status = self.checkpoints.classify(exc)
                    emit = logger.warning if status == "interrupted" else logger.error
                    emit(
                        "run.%s: agent=%r turn=%d (%s: %s)",
                        status,
                        state.agent.name,
                        state.turns,
                        type(exc).__name__,
                        truncate_repr(str(exc)),
                    )
                    # Shield the terminal save: a run canceled via
                    # wait_for/timeout must still leave an ``interrupted``
                    # snapshot. Without the shield, awaiting here could itself
                    # be canceled and drop the checkpoint.
                    if state.admitted:
                        try:
                            await asyncio.shield(
                                self.checkpoints.save_terminal(state, exc)
                            )
                        except asyncio.CancelledError as again:
                            cut = again
                    # A failed sub-run's spend is still real spend: fold what
                    # accumulated up to the failure into the parent's books, so
                    # an agent-as-tool sub-run that trips its own budget doesn't
                    # vanish from the parent's usage and budget enforcement.
                    if self.parent_usage is not None:
                        self.parent_usage.add(state.run_ctx.usage)
                if isinstance(exc, Exception) and cut is None:
                    yield await self._emit(state, events.RunFailed(error=exc))
                elif not announced and isinstance(
                    exc, (Exception, asyncio.CancelledError, GeneratorExit)
                ):
                    # No consumer is left to yield to, but hooks still hear
                    # how the run ended: cancelled, whoever cut it.
                    ended = exc
                    if not isinstance(exc, Exception):
                        ended = RunCancelled(
                            "The run's task was cancelled or its stream closed"
                        )
                        ended.__cause__ = exc
                    try:
                        await self._emit(state, events.RunFailed(error=ended))
                    except asyncio.CancelledError as again:
                        cut = again
                if cut is not None and not isinstance(exc, asyncio.CancelledError):
                    raise cut
                raise

    # ------------------------------------------------------------------ #
    # Phases
    # ------------------------------------------------------------------ #

    async def _resolve_resume(self) -> RunSnapshot | None:
        """Apply the ``if_run_exists`` policy, loading the snapshot by ``run_id``.

        Returns the snapshot when the target run already ``completed`` (the
        caller replays it); otherwise returns ``None`` and, for a resumable
        snapshot, sets ``self.resume_from`` so :meth:`_bootstrap` rehydrates it.
        Raises :class:`UserError` for an unresumable snapshot or a policy
        conflict (``resume_only`` with nothing stored, or ``fail`` with a run already
        present).
        """
        snapshot = self.resume_from
        if snapshot is None:
            if self.checkpointer is None:
                return None
            if self.if_run_exists == "restart":
                # Discard the stored run's rows so fresh turns don't append to
                # them, then start fresh.
                await self.checkpoints.delete()
                return None
            snapshot = await self.checkpointer.load(self.run_id)

        if snapshot is None:
            if self.if_run_exists == "resume_only":
                raise UserError(f"No snapshot found for run_id={self.run_id!r}")
            return None  # nothing stored yet — start fresh

        if self.if_run_exists == "fail":
            raise UserError(
                f"A run already exists for run_id={self.run_id!r} "
                f"(status={snapshot.status!r}).",
                hint=(
                    "Use CheckpointOptions(..., if_run_exists='resume') to "
                    "continue it, or 'restart' to overwrite it."
                ),
            )

        if snapshot.status == "completed":
            return snapshot  # replay only: the stored output, whoever asks
        if snapshot.agent_name != self.agent.name:
            # Going on as another agent would run its tools and prompt over
            # a transcript made with this one's.
            raise UserError(
                f"Snapshot {snapshot.run_id!r} was made by agent "
                f"{snapshot.agent_name!r}, not {self.agent.name!r}.",
                hint="Resume this run_id with the agent it was started with.",
            )
        self.resume_from = snapshot
        return None

    async def _bootstrap(self, resources: AsyncExitStack) -> RunState:
        """Resolve the agent, build the initial transcript, assemble RunState."""
        snapshot = self.resume_from
        agent = self.agent
        extra_instructions = self.extra_instructions

        # Build the context first (with an empty transcript) so plugin
        # ``setup`` and the initial system prompt both see the live ``run_ctx``
        # — the same handle tools/hooks receive. A workspace plugin's
        # ``setup`` fills in ``run_ctx.workspace``.
        run_ctx: RunContext[Any] = RunContext(
            deps=self.deps,
            entries=[],
            agent=agent,
            session_id=self.session_id,
            run_id=self.run_id,
            budget=self.budget,
            cancel_token=self.cancel_token,
            mailbox=self.mailbox,
            # The caller's tracer verbatim (None when untraced), carried as
            # internal plumbing so agent-as-tool sub-runs join this trace.
            _tracer=self.tracer,
        )
        active = await self._resolve_active(agent, resources, run_ctx)
        # Read prior session history once, as segments: the flattened entries
        # become the prefix, and the latest segment's ``meta`` seeds a fresh
        # run's context-policy state (below).
        segments: list[Segment] = []
        if self.session is not None:
            assert self.session_id is not None  # validated in __init__
            segments = await self.session.segments(self.session_id)
        history = [entry for seg in segments for entry in seg.entries]
        # The transcript is [system] + prior session history + this run's own
        # entries. ``run_start`` marks the boundary; on resume the run's own
        # entries come from the snapshot (the checkpoint stores only those), so
        # we rebuild the system/history prefix fresh and append them.
        prefix = await self._build_prefix(
            active.agent,
            active.structured_output,
            extra_instructions,
            active.plugins.instructions,
            run_ctx,
            history,
        )
        run_start = len(prefix)
        # How many leading entries (0 or 1) the runner's own system prompt
        # occupies; ``prefix`` is head + history.
        system_head_len = len(prefix) - len(history)
        run_ctx.entries.extend(prefix)
        run_ctx._run_start = run_start
        if snapshot is not None:
            # Normalized at the load boundary: the checkpoint may hold a
            # rejected call's original non-wire-safe arguments (persisted
            # with its model turn, before the in-memory normalization ran).
            # Pending calls stay raw for the resume drain to re-reject.
            run_ctx.entries.extend(normalize_replayed_entries(snapshot.entries))
            run_ctx.usage.add(snapshot.usage)
            if self.budget is not None:
                # Every call the model requested went through preflight once,
                # except those still pending: the resume drain preflights
                # (and counts) them now.
                pending = len(pending_tool_calls(snapshot.entries))
                self.budget.resume(
                    tool_calls=max(0, snapshot.tool_calls - pending),
                    elapsed=snapshot.elapsed,
                )
            # These entries are already in the checkpoint; only persist new ones.
            self.checkpoints.resume_at(len(snapshot.entries))
        else:
            run_ctx.entries.extend(self._user_input_entries())

        # Seed the context policy's per-run scratch: the resuming run's own
        # checkpoint wins; otherwise a fresh run inherits the carried decisions
        # of the newest segment that has any — one written without them (a
        # stopped run saved before its first checkpoint, an appended message)
        # must not reset calibration and sticky decisions; else empty.
        context_state: dict[str, Any] = {}
        calibration_tokens: int | None = None
        calibration_view: str | None = None
        if snapshot is not None:
            context_state = dict(snapshot.context_state)
        else:
            for seg in reversed(segments):
                prior = (seg.meta or {}).get(STATE_META_KEY)
                if isinstance(prior, dict):
                    context_state = dict(prior)
                    # The count from the *same* segment, with the id of the
                    # view it measured: the policy checks that id against the
                    # one its state holds before pairing.
                    calibration_tokens, calibration_view = _carried_count(
                        seg.meta or {}
                    )
                    break

        step = snapshot.output_step if snapshot is not None else {}
        repairs, continues = step.get("repairs"), step.get("continues")
        candidate, finish = step.get("candidate"), step.get("finish")
        turn_start = step.get("turn")
        state = RunState(
            run_ctx=run_ctx,
            active=active,
            run_start=run_start,
            system_head_len=system_head_len,
            turns=snapshot.turns if snapshot is not None else 0,
            extra_instructions=extra_instructions,
            last_input_tokens=(
                snapshot.last_input_tokens if snapshot is not None else None
            ),
            # A fresh run takes its predecessor's final count (above). Not
            # seeded on resume: the head keeps the last *reported* count,
            # which need not belong to the view the carried estimate
            # describes (a usage-less call, or one interrupted after its
            # compaction). One skipped sample beats one mis-paired.
            calibration_tokens=calibration_tokens,
            calibration_view=calibration_view,
            context_state=context_state,
            started_at=(
                snapshot.started_at if snapshot is not None else self._invoked_at
            ),
            tool_calls=snapshot.tool_calls if snapshot is not None else 0,
            elapsed_before=snapshot.elapsed if snapshot is not None else 0.0,
            output_repair_attempts=repairs if isinstance(repairs, int) else 0,
            output_continues=continues if isinstance(continues, int) else 0,
            candidate_start=candidate if isinstance(candidate, int) else None,
            turn_start=turn_start if isinstance(turn_start, int) else None,
            last_finish_reason=finish if isinstance(finish, str) else None,
            in_doubt=_in_doubt(snapshot) if snapshot is not None else Counter(),
            context_notices=_snapshot_notices(snapshot) if snapshot is not None else [],
        )
        run_ctx._fork_seed = lambda: self._fork_seed(state)
        return state

    async def _resolve_active(
        self, agent: Agent[Any], resources: AsyncExitStack, run_ctx: RunContext[Any]
    ) -> ActiveAgent:
        """Resolve everything derived from ``agent`` into one bundle, at bootstrap.

        Provider and plugin connections (a workspace session is a plugin's)
        are run-scoped: opened here, torn down when the run ends.
        """
        provider = self._resolve_provider(agent, resources)
        await self._ensure_context_window(provider)
        structured_output = resolve_structured_output(
            self._resolve_output_type(agent),
            supports_json_schema(provider),
        )
        plugins = await self._activate_plugins(agent, resources, run_ctx)
        tools_by_name = self._collect_tools(agent, plugins.tools, provider)
        direct = next((t for t in tools_by_name.values() if t.return_direct), None)
        if structured_output is not None and direct is not None:
            output_name = getattr(
                structured_output.output_type,
                "__name__",
                str(structured_output.output_type),
            )
            raise UserError(
                f"Tool {direct.name!r} has return_direct=True, but the run's "
                f"output type is {output_name}.",
                hint="A return_direct tool's text cannot be the answer of a "
                "structured output run: drop return_direct, or run with "
                "output_type=str.",
            )
        return ActiveAgent(
            agent=agent,
            provider=provider,
            structured_output=structured_output,
            tools_by_name=tools_by_name,
            plugins=plugins,
        )

    async def _activate_plugins(
        self, agent: Agent[Any], resources: AsyncExitStack, run_ctx: RunContext[Any]
    ) -> PluginActivation:
        """Activate ``agent.plugins`` for one run, collecting their contributions.

        ``setup`` is awaited once per plugin **per run**, in list order (a
        workspace listed first has filled ``run_ctx.workspace`` by the time
        the next one's runs), so any run-scoped
        state (and async resources like MCP connections) is opened once and
        all of a plugin's contributions (tool, injector, ...) share it. Each
        instance's ``aclose`` is registered for best-effort teardown when the
        run ends (LIFO).

        A plugin's ``name`` is its identity: it must be unique within an agent.
        Validated up front (before any ``setup``) so a duplicate is rejected
        without opening — then tearing down — a plugin's resources.
        """
        seen: set[str] = set()
        for plugin in agent.plugins:
            if isinstance(plugin, type):
                raise UserError(
                    f"Plugin {plugin.__name__} on agent {agent.name!r} is a class, "
                    "not an instance.",
                    hint=f"Create one: plugins=[{plugin.__name__}(...)].",
                )
            if plugin.name in seen:
                raise UserError(
                    f"Duplicate plugin name {plugin.name!r} on agent {agent.name!r}.",
                    hint="A plugin's name is its identity and must be unique "
                    "per agent; each is activated once per run. Remove the "
                    "duplicate or give one plugin a distinct name.",
                )
            seen.add(plugin.name)
        act = PluginActivation()
        for plugin in agent.plugins:
            inst = await plugin.setup(run_ctx)
            act.tools.extend(inst.tools)
            act.view_injectors.extend(inst.view_injectors)
            if inst.instructions:
                act.instructions.append(inst.instructions)
            if inst.hooks is not None:
                act.hooks.append(inst.hooks)
            act.input_guardrails.extend(inst.input_guardrails)
            act.output_guardrails.extend(inst.output_guardrails)
            act.tool_guardrails.extend(inst.tool_guardrails)
            _push_cleanup(resources, inst.aclose)
        return act

    async def _drain_pending_calls(
        self,
        state: RunState,
        processor: ToolCallProcessor,
        tracer: Tracer,
    ) -> AsyncGenerator[events.Event, None]:
        """Finish the turn a resumed snapshot was interrupted in.

        The interrupted turn already streamed its model output in the
        original process, so this re-enters that turn (same ``turn`` number)
        for what was left: tool calls without results. When the turn then
        qualifies for a ``return_direct`` settle — its result possibly saved
        before the interruption — :meth:`_settle_direct` ends it instead.
        """
        # This run's own: the Session holds finished runs, nothing to resume.
        pending = pending_tool_calls(state.run_entries)
        # Mirror the restored turn counter onto the public context, exactly
        # as a normal turn start does — tools draining here and a guardrail
        # judging a direct answer must see their turn, not the default of 0.
        state.run_ctx.turn = state.turns
        if pending:
            logger.info(
                "run.resume: draining %d pending tool call(s) for turn %d",
                len(pending),
                state.turns,
            )
            # Before anything runs: the head this resumed may be an exact one
            # that calls these clean. Once one starts, a crash must not leave
            # that head saying so — a live head says "unknown" (in_flight
            # None), as a fresh turn's does before its tools run.
            await self.checkpoints.save_running(state)
            yield await self._emit(
                state, events.TurnStarted(agent=state.agent, turn=state.turns)
            )
            async with aclosing(
                self._tool_phase(state, processor, pending, tracer)
            ) as phase:
                async for ev in phase:
                    yield ev
        answer = _direct_answer(state)
        if answer is not None:
            async for ev in self._settle_direct(state, answer):
                yield ev
        elif pending:
            yield await self._emit(
                state, events.TurnEnded(agent=state.agent, turn=state.turns)
            )
            await self.checkpoints.save_running(state)

    async def _settle_direct(
        self, state: RunState, answer: str
    ) -> AsyncIterator[events.Event]:
        """Settle a ``return_direct`` result as the answer and end its turn.

        Sets ``state.direct`` when the answer stands; otherwise the prompt
        sent back is in the transcript and the loop rolls another turn. The
        order is the pending-answer branch's in ``_stream_inner``.
        """
        # Settling skips the next turn's start, where these are checked.
        self.cancel_token.check()
        if self.budget is not None:
            self.budget.check(state.run_ctx.usage)
        turn_ended = events.TurnEnded(agent=state.agent, turn=state.turns)
        try:
            output, sent_back = await self._settle_answer(
                state, answer, state.last_finish_reason, direct=True
            )
        except GuardrailTripped:
            yield await self._emit(state, turn_ended)
            raise
        state.direct = output is not _UNSET
        if sent_back is not None:
            yield await self._emit(state, sent_back)
        yield await self._emit(state, turn_ended)
        if sent_back is not None:
            await self.checkpoints.save_running(state)

    async def _model_phase(
        self, state: RunState, turn: ModelTurnResult, tracer: Tracer
    ) -> AsyncIterator[events.Event]:
        """Run one model call against the context policy's view of the transcript.

        The view is per-call only: ``state.transcript`` (and the Session) are
        never modified by compaction. When the provider reports a context
        overflow before any output reached the consumer, the policy gets one
        chance to produce a more aggressive view and the call is retried; a
        second overflow — or one after partial output — propagates.
        """
        provider = state.active.provider
        request = CompactionRequest(
            # A shallow snapshot, not the live list: the policy contract says
            # read-only, but handing out the real transcript would let one
            # misbehaving user policy corrupt run state that the Session and
            # checkpoint then persist. The entry objects are still shared —
            # only the list is defensive. The transcript cannot grow between
            # here and the overflow re-compact below (both happen before this
            # turn's entries are appended), so the snapshot stays current.
            entries=list(state.transcript),
            provider=provider,
            model=getattr(provider, "model", None),
            # The same tool set _call_model serializes into the request, so
            # the policy can count the schema payload it will actually pay for.
            tools=list(state.active.tools_by_name.values()),
            last_input_tokens=state.calibration_tokens,
            last_view_id=state.calibration_view,
            overflow=False,
            scratch=state.context_state,
            cancel_token=self.cancel_token,
        )
        # Consumed: the policy is about to estimate a new view, so this count
        # no longer pairs with anything. Only the call that view goes out in
        # may set it again — a turn that ends without one (a raise, a hook)
        # can't leave a stale count to be paired with a later estimate, in
        # this run or, via the segment, the next.
        state.calibration_tokens = None
        results: list[tuple[ContextResult, Usage]] = []
        async for ev in self._compact(state, request, results):
            yield ev
        ctx_result, spent = results.pop()
        turn.context_window = ctx_result.window
        view = await self._build_view(state, ctx_result)
        if ctx_result.compacted:
            yield await self._emit(
                state,
                self._compacted_event(state, ctx_result, spent, reactive=False),
            )
        view, injected = await self._augment_view(state, view)

        forwarded = False
        try:
            async for ev in self._call_model(
                state, provider, view, turn, tracer, injected
            ):
                # Only streamed output reaches the consumer as output: a
                # re-run of the turn won't repeat a notice or the request.
                if isinstance(ev, (events.TextDelta, events.ReasoningDelta)):
                    forwarded = True
                yield ev
            return
        except ContextOverflowError as overflow:
            if forwarded:
                # Partial output already reached the consumer; retrying the
                # turn would stream it again, so surface the overflow instead.
                logger.warning(
                    "context.overflow: provider raised after partial output "
                    "already streamed; cannot retry this turn (%s)",
                    overflow,
                )
                raise
            logger.warning(
                "context.overflow: provider raised; rebuilding a more "
                "aggressive view (%s)",
                overflow,
            )
            # This turn's first compact() already calibrated against
            # ``last_input_tokens``, and that count describes the *previous*
            # turn's view — pairing it with the estimate of the larger view
            # that just overflowed would drag the calibration ratio down
            # exactly when the estimate must stay conservative.
            failed_tokens = ctx_result.tokens_after
            request.last_input_tokens = None
            request.last_view_id = None
            request.overflow = True
            request.reported_window = overflow.reported_window
            async for ev in self._compact(state, request, results):
                yield ev
            ctx_result, spent = results.pop()
            turn.context_window = ctx_result.window  # now with what it learned
            # Retry only when the rebuilt view is meaningfully smaller than
            # the one that just failed (both numbers come from the same
            # estimator, so the comparison is scale-free). A near-identical
            # prompt is doomed to the same 400 — surface the overflow instead
            # of paying for it. Any real shrink still gets its one retry:
            # vetoing it would turn a possible recovery into a certain death.
            shrunk = (
                ctx_result.tokens_after is None
                or failed_tokens is None
                or ctx_result.tokens_after < failed_tokens * _RETRY_SHRINK_FACTOR
            )
            if not ctx_result.compacted or not shrunk:
                logger.error(
                    "context.overflow: policy could not shrink the prompt "
                    "(est. %s -> %s tokens); surfacing ContextOverflowError",
                    failed_tokens,
                    ctx_result.tokens_after,
                )
                # Neutral on purpose: this branch also serves a no-op policy
                # and custom stage chains, so it can't claim what is left.
                overflow.hint = overflow.hint or (
                    "The context policy could not shrink the prompt below the "
                    "model's context window. If the latest message is large "
                    "(pasted content, attachments), shorten it; otherwise "
                    "start a new chat or branch from an earlier turn."
                )
                raise
            view = await self._build_view(state, ctx_result)

        yield await self._emit(
            state,
            self._compacted_event(state, ctx_result, spent, reactive=True),
        )
        view, injected = await self._augment_view(state, view)
        turn.assistant = None
        turn.turn_entries = []
        async for ev in self._call_model(state, provider, view, turn, tracer, injected):
            yield ev

    async def _compact(
        self,
        state: RunState,
        request: CompactionRequest,
        into: list[tuple[ContextResult, Usage]],
    ) -> AsyncIterator[events.Event]:
        """Run the context policy into ``into``, saying when it works slowly.

        The policy runs in its own task so this generator can yield meanwhile:
        ``ContextCompacting(active=True)`` once the policy announces slow work
        it is still doing, ``active=False`` when it is done — before its
        result or exception surfaces, so the pair always closes. A stop
        requested meanwhile cancels that task, so a summary being written is
        cut rather than read to its end, and the run ends here.
        """
        announced = asyncio.Event()
        request.announce_compacting = announced.set
        loop = asyncio.get_running_loop()
        work = asyncio.ensure_future(self._run_policy(state, request))
        flag = asyncio.ensure_future(announced.wait())

        def on_cancel() -> None:  # any thread; may come after the work ended
            with suppress(RuntimeError):  # the loop has closed
                loop.call_soon_threadsafe(work.cancel)

        unregister = self.cancel_token._on_cancel(on_cancel)
        shown = False
        try:
            await asyncio.wait({work, flag}, return_when=asyncio.FIRST_COMPLETED)
            if not work.done():
                shown = True
                yield await self._emit(state, events.ContextCompacting(active=True))
                await asyncio.wait({work})
        finally:
            unregister()
            flag.cancel()
            if not work.done():
                # Closed or cancelled mid-work: stop the policy, and wait for
                # it — it saves what it already decided on the way out.
                work.cancel()
                await asyncio.wait({work})
            if not work.cancelled():
                work.exception()  # retrieved, whichever way this unwinds
        if shown:
            yield await self._emit(state, events.ContextCompacting(active=False))
        self.cancel_token.check()
        into.append(work.result())

    async def _run_policy(
        self, state: RunState, request: CompactionRequest
    ) -> tuple[ContextResult, Usage]:
        """Call the context policy and settle the spend of its own model calls.

        Summaries are real spend: folded into the run's usage — even when the
        policy raises partway — and checked against the budget before the
        main call goes out; returned too, for the compaction's notice.
        ``last_input_tokens`` is left alone: it calibrates the main call's
        estimate and a summary call would skew it.
        """
        state.calibration_view = None
        try:
            result = await self.context_policy.compact(request)
        finally:
            spent = request.usage
            state.run_ctx.usage.add(spent)
            request.usage = Usage()
        # The view the next recorded count will measure. A non-str id (a type
        # slip in a custom policy) is dropped: it would not survive the
        # session store, and a lost sample is the safe failure.
        view_id = result.view_id
        state.calibration_view = view_id if isinstance(view_id, str) else None
        if self.budget is not None:
            self.budget.check(state.run_ctx.usage)
        return result, spent

    async def _augment_view(
        self, state: RunState, view: list[TranscriptEntry]
    ) -> tuple[list[TranscriptEntry], int]:
        """Append transient per-turn entries from view injectors; return the
        view and how many entries they added.

        Injectors come from plugins (merged into one list at activation).

        Injected entries are used for this one model call only — never added to
        ``state.transcript`` or the Session, so they don't accumulate as turns
        grow and don't bust the cached system-prompt prefix. A raising injector
        is logged and skipped (fail-open): a broken reminder must never abort a
        run. A fresh list is returned whenever anything is injected, so the live
        transcript is never mutated in place.

        Two consequences are deliberate, not bugs. (1) Because injected entries
        never enter the transcript, a resume from session/snapshot will not
        replay them — injectors are expected to regenerate their content each
        turn (reminders, clock, todo list), so this is by design. (2) Entries
        are appended after the context policy has already shaped ``view``, so
        very large injected content could push a turn over the window;
        injectors are meant to be small, and the provider's overflow path still
        applies.
        """
        if not state.active.plugins.view_injectors:
            return view, 0
        injected: list[TranscriptEntry] = []
        for inject in state.active.plugins.view_injectors:
            try:
                result = inject(state.run_ctx)
                if inspect.isawaitable(result):
                    result = await result
                if result:
                    injected.extend(result)
            except Exception:
                logger.warning("view injector failed; skipping", exc_info=True)
        if not injected:
            return view, 0
        return [*view, *injected], len(injected)

    async def _call_model(
        self,
        state: RunState,
        provider: Provider,
        view: list[TranscriptEntry],
        turn: ModelTurnResult,
        tracer: Tracer,
        injected: int,
    ) -> AsyncIterator[events.Event]:
        # A stop may have landed since the policy returned (a hook on the
        # compaction event, a view injector): no request to announce then.
        self.cancel_token.check()
        async for ev in stream_model_turn(
            agent=state.agent,
            provider=provider,
            input_entries=view,
            tools_by_name=state.active.tools_by_name,
            structured_output=state.active.structured_output,
            tracer=tracer,
            turn=state.turns,
            result=turn,
            retry=self.retry,
            cancel_token=self.cancel_token,
            injected=injected,
        ):
            yield await self._emit(state, ev)

    async def _tool_phase(
        self,
        state: RunState,
        processor: ToolCallProcessor,
        calls: list[ToolCall],
        tracer: Tracer,
    ) -> AsyncGenerator[events.Event, None]:
        """Execute one turn's tool calls, concurrently where allowed.

        Two-phase per call: ``preflight`` (cancel/budget, lookup, argument
        parsing, approval) runs serially in request order on
        this generator body — so approval backpressure and budget determinism
        are exactly the serial loop's — while ready calls with
        ``Tool.parallel=True`` execute in background tasks whose events
        funnel through one queue back onto this body. That drain point (see
        :meth:`_drain_batch`) is the single place events reach hooks and the
        consumer and checkpoints are saved, preserving both the hook-ordering
        contract and the per-result durability cadence. Transcript results
        therefore append in completion order — safe, everything downstream is
        ``call_id``-keyed (providers, resume drain, compaction windows).

        ``Tool.parallel=False`` is an execution barrier: in-flight calls finish first, the tool runs
        inline and alone, then spawning resumes. A batch of only such tools
        reproduces the serial loop verbatim; so does a batch that reuses a
        call id.

        Aborts: a ``BudgetExceeded`` or ``RunSuspended`` from preflight stops
        *spawning* but lets in-flight calls finish and persist (the RunBudget
        contract; a suspension must not re-run an allowed sibling on resume) —
        only unstarted calls are left dangling for a resume to drain. Anything
        else (``RunCancelled``, a checkpoint store failure, an unexpected
        bug, the consumer abandoning the stream) cancels the in-flight tasks
        promptly; their calls dangle, counted in ``state.in_doubt``, and a
        resume reruns them only if their tool is idempotent. Calls not yet
        started dangle uncounted, and a resume runs them as usual.

        A cancelled token cuts the batch at once, wherever this body waits
        (a drain, a guardrail, a hook, the consumer): its callback cancels
        the tasks and queues a :class:`_Cut`, which the next drain raises as
        ``RunCancelled``. :meth:`Mailbox.interrupt` cuts it the same way, but
        the run goes on (:meth:`_settle_interrupt`); the body checks for it
        wherever it would start a call.
        """
        batch = _ToolBatch()
        abort: BudgetExceeded | RunSuspended | None = None
        # Results pair with calls by id, in request order; parallel calls
        # land in completion order. A batch that reuses an id (a provider
        # quirk) therefore runs serially, or a result could be paired with
        # the wrong call and a resume rerun one that already ran.
        serial = len({call.id for call in calls}) < len(calls)
        loop = asyncio.get_running_loop()
        preflighted = 0  # calls preflight counted toward the budget

        def cut() -> None:  # once per task, though it may be called twice
            for task in batch.tasks[batch.cut :]:
                task.cancel()
            batch.cut = len(batch.tasks)
            batch.queue.put_nowait(_Cut())

        def interrupting() -> bool:
            """Whether a queued message asked to be read now: if so the
            batch starts nothing more, and its running calls are cut."""
            # Asks the mailbox itself, not only the waker: a request made
            # before the batch began, or whose waker has yet to run, counts.
            if not batch.interrupted and self.mailbox._interrupting():
                batch.interrupted = True
                cut()
            return batch.interrupted

        def on_cancel() -> None:  # any thread; may come after the batch ended
            with suppress(RuntimeError):  # the loop has closed
                loop.call_soon_threadsafe(cut)

        def on_interrupt() -> None:  # likewise
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(interrupting)

        unregister = self.cancel_token._on_cancel(on_cancel)
        unwake = self.mailbox._on_interrupt(on_interrupt)
        interrupted = False
        try:
            try:
                for call in calls:
                    # Surface (and persist) finished work before the next gate —
                    # latency only; correctness never depends on this sweep.
                    async for ev in self._drain_batch(state, batch, wait=False):
                        yield ev
                    if batch.suspended is not None:
                        break  # a call already put its answer off: spawn no more
                    if interrupting():
                        raise _Interrupt

                    outcome = PreflightResult()
                    preflighted += 1
                    try:
                        async for ev in processor.preflight(call, outcome, state=state):
                            yield await self._emit(state, ev)
                            if isinstance(ev, events.ToolCallCompleted):
                                # Preflight rejections append their error entry
                                # too — keep the per-result save cadence for them.
                                await self.checkpoints.save_running(state)
                    except (BudgetExceeded, RunSuspended) as exc:
                        abort = exc
                        break
                    if interrupting():  # while a guardrail or a human decided
                        raise _Interrupt
                    if outcome.ready is None:
                        continue  # rejected: entry + ToolCallCompleted already out
                    tool, args = outcome.ready

                    if serial or not tool.parallel:
                        # Execution barrier.
                        async for ev in self._drain_batch(state, batch, wait=True):
                            yield ev
                        if batch.suspended is not None:
                            break  # left pending with the call that put it off
                        gen = processor.execute(
                            call,
                            tool,
                            args,
                            state=state,
                            tracer=tracer,
                            held=outcome.held,
                        )
                        # Its start goes out from here, as before (a stop during
                        # the start hooks runs nothing); the call itself then runs
                        # in a task like a parallel one, so its progress can reach
                        # the consumer while it runs, and the drain below waits
                        # for it alone. Its result keeps the barrier's cadence:
                        # saved, with no cancel check after it.
                        started = await anext(gen)
                        try:
                            yield await self._emit(state, started)
                            self.cancel_token.check()
                            if interrupting():
                                raise _Interrupt
                        except BaseException:
                            await gen.aclose()
                            raise
                        _spawn(batch, gen, call, interrupting)
                        async for ev in self._drain_batch(
                            state, batch, wait=True, cancel_check=False
                        ):
                            yield ev
                    else:
                        self.cancel_token.check()  # stopped while preflight yielded
                        if interrupting():
                            raise _Interrupt
                        _spawn(
                            batch,
                            processor.execute(
                                call,
                                tool,
                                args,
                                state=state,
                                tracer=tracer,
                                held=outcome.held,
                            ),
                            call,
                            interrupting,
                        )

                async for ev in self._drain_batch(state, batch, wait=True):
                    yield ev
            except _Interrupt:
                interrupted = True
            if interrupted:
                async for ev in self._settle_interrupt(
                    state, batch, calls, preflighted, abort
                ):
                    yield ev
                return
            abort = abort or batch.suspended
            if abort is not None:
                # Raised only after the drain: in-flight results are saved,
                # so a resume re-executes nothing that already ran.
                raise abort
        finally:
            # Reached on: a pump failure re-raised by a drain, RunCancelled,
            # BudgetExceeded or RunSuspended from preflight, a save_running
            # store failure, GeneratorExit (consumer abandoned the stream), or
            # normal completion (everything below is then a no-op). NO yields here —
            # an async generator must not yield while closing; plain awaits
            # are fine. If the consuming task is itself being canceled the
            # gather may be interrupted after cancel() was already delivered —
            # the tasks then die on their own (best-effort teardown, matching
            # the shield-only-the-terminal-save posture of the run loop).
            unwake()
            unregister()
            # Not again those the cut cancelled: a tool finishing a step
            # after its CancelledError must not lose it to a second one.
            for task in batch.tasks[batch.cut :]:
                task.cancel()
            if batch.tasks:
                await asyncio.gather(*batch.tasks, return_exceptions=True)
                # Pumps swallow their exception into the queue marker (the
                # tasks themselves never carry one), so secondary failures —
                # siblings that broke while the first failure was already
                # propagating — are logged from the abandoned queue.
                while True:
                    try:
                        item = batch.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    if (
                        isinstance(item, _PumpEnded)
                        and item.error is not None
                        and not isinstance(
                            item.error, (asyncio.CancelledError, RunCancelled)
                        )
                    ):
                        logger.warning(
                            "tool.batch_teardown: sibling tool call also failed: %r",
                            item.error,
                        )

    async def _drain_batch(
        self,
        state: RunState,
        batch: _ToolBatch,
        *,
        wait: bool,
        cancel_check: bool = True,
    ) -> AsyncIterator[events.Event]:
        """Surface queued events from the batch's in-flight tool tasks.

        ``wait=False``: pop what is ready and return (the between-calls
        sweep — with progress wakes bounded to as many as were queued when
        it began, so a call that keeps reporting cannot hold off the next
        call's start). ``wait=True``: block
        until every spawned pump has ended (the barrier / end-of-batch drain)
        — when ``batch.active`` hits zero the queue is exhausted, since
        nothing enqueues after the last marker (a progress slot is closed
        before its call's result is queued). ``cancel_check=False`` keeps a
        barrier call's cadence: no cancel check after its result.

        A queued :class:`ProgressSlot` becomes a ``ToolCallProgress`` from its
        latest report — neither a checkpoint save nor a cancel point.

        This is the batch's single serialization point: every event reaches
        hooks and the consumer here (``_emit`` + yield, in queue order), and
        each ``ToolCallCompleted`` is followed by a checkpoint save —
        ``CheckpointWriter`` bookkeeping assumes saves never overlap, so they
        must only ever happen on this generator body, never inside tasks. A
        failure marker re-raises the pump's exception (first failure wins);
        teardown of the surviving tasks belongs to ``_tool_phase``'s
        ``finally``, so abandoning this generator mid-drain is safe.
        """
        # The sweep's budget of progress wakes; every other item is finite
        # per call, so it drains them all, a sibling's suspension included.
        left = None if wait else batch.queue.qsize()
        while batch.active > 0 or not batch.queue.empty():
            if wait:
                item = await batch.queue.get()
            else:
                try:
                    item = batch.queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
            if isinstance(item, ProgressSlot):
                if left is not None:
                    if left <= 0:
                        batch.queue.put_nowait(item)  # still pending: a later drain's
                        return
                    left -= 1
                if (progress := item.take()) is not None:
                    ev = await self._emit(state, progress)
                    item.sent()
                    yield ev
                continue
            if isinstance(item, _Cut):
                self.cancel_token.check()
                if not batch.settling:
                    raise _Interrupt  # Mailbox.interrupt(): see _tool_phase
                continue
            if isinstance(item, _PumpEnded):
                batch.active -= 1
                if isinstance(item.error, RunSuspended):
                    # Its siblings finish and persist first (_tool_phase).
                    batch.suspended = batch.suspended or item.error
                elif item.error is not None:
                    if isinstance(item.error, asyncio.CancelledError):
                        # Cut by the token: leave as RunCancelled, not as a
                        # cancellation of the consumer's own task.
                        self.cancel_token.check()
                        if batch.interrupted:
                            continue  # cut for a message: it is settled after
                    raise item.error
                continue
            yield await self._emit(state, item)
            if isinstance(item, events.ToolCallCompleted):
                # Persist after each tool result so a crash mid tool-execution
                # can resume by draining the calls that still have no matching
                # result.
                await self.checkpoints.save_running(state)
                # Serial parity for cooperative cancellation: the serial loop
                # checked the token before each call; check after each
                # completed result so a mid-batch cancel() stops the batch at
                # the next result instead of the next turn.
                if cancel_check:
                    self.cancel_token.check()

    async def _settle_interrupt(
        self,
        state: RunState,
        batch: _ToolBatch,
        calls: list[ToolCall],
        preflighted: int,
        abort: BudgetExceeded | RunSuspended | None,
    ) -> AsyncGenerator[events.Event, None]:
        """End a batch :meth:`Mailbox.interrupt` cut short; the run goes on.

        Its cut calls end first, and what they finished lands as usual. Then
        each call of the batch still without a result gets one, saved before
        it is announced (``ToolCallCompleted(interrupted=True)``): a call in
        doubt — it started, here or before a resume — may have acted; the
        rest never started. A stop, a tool's failure, or a suspension or
        budget abort decided before keeps its own path.
        """
        # Not by markers: a task cancelled before its first step leaves none.
        if batch.tasks:
            await asyncio.gather(*batch.tasks, return_exceptions=True)
        batch.settling = True
        async for ev in self._drain_batch(state, batch, wait=False):
            yield ev
        self.cancel_token.check()
        decided = abort or batch.suspended
        if decided is not None:
            raise decided
        if self.budget is not None:
            # Counted and checked as preflight would have: a resume counts
            # every call with a result.
            for _ in calls[preflighted:]:
                self.budget.record_tool_call()
                self.budget.check(state.run_ctx.usage)

        # The run's only calls without a result are this batch's; of an id
        # used twice, the later ones (results pair by occurrence).
        unanswered = unanswered_tool_calls(state.run_entries)
        left = Counter(entry.call_id for entry in unanswered)
        todo: list[ToolCall] = []
        for call in reversed(calls):
            if left[call.id] > 0:
                left[call.id] -= 1
                todo.append(call)
        todo.reverse()
        # Their arguments go back to the provider: wire-safe, as a rejected
        # call's are, each occurrence its own (not by id).
        mended = {id(entry) for entry in unanswered}
        for i in range(state.run_start, len(state.transcript)):
            entry = state.transcript[i]
            if id(entry) in mended and isinstance(entry, ToolCallEntry):
                normalized = wire_safe_arguments(entry.arguments)
                if normalized is not None:
                    state.transcript[i] = replace(entry, arguments=normalized)

        settled: list[tuple[ToolCall, str]] = []
        for call in todo:
            if state.in_doubt[call.id] > 0:
                _landed(state, call.id)
                text = CUT_FOR_MESSAGE
            else:
                text = NOT_RUN_FOR_MESSAGE
            state.transcript.append(
                ToolResultEntry(call_id=call.id, output=text, is_error=True)
            )
            settled.append((call, text))
        if not settled:
            return
        logger.info(
            "tool.interrupted: %d call(s) settled for a new message (%d cut)",
            len(settled),
            sum(text == CUT_FOR_MESSAGE for _, text in settled),
        )
        await self.checkpoints.save_running(state)
        for call, text in settled:
            yield await self._emit(
                state,
                events.ToolCallCompleted(
                    call=call, result=text, is_error=True, output=text, interrupted=True
                ),
            )
            self.cancel_token.check()

    async def _settle_answer(
        self,
        state: RunState,
        content: str,
        finish_reason: str | None,
        *,
        direct: bool = False,
    ) -> tuple[object, events.InputInjected | None]:
        """Settle a final answer: the run's output, or a prompt sent back.

        ``content`` is parsed, then put to the output guardrails. Returns the
        output and ``None`` when it stands. When it does not — it was cut at
        the output limit before it began, it failed to parse and a repair is
        allowed, or a guardrail asked to continue — a prompt of the runner's
        own joins the transcript, and the result is :data:`_UNSET` with the
        event that announces the prompt: the loop rolls another turn. A
        rejection raises. ``direct``: ``content`` is a ``return_direct``
        tool's result, where empty is no provider hiccup.
        """
        if not content and not direct and state.active.structured_output is None:
            cuts = _cuts_in_a_row(state.run_entries)
            if (
                finish_reason == "length"
                and cuts < _CUT_RETRIES
                and self._turn_left(state)
            ):
                # Cut before it answered or acted (the output went on
                # reasoning): not an answer to judge, so the model is told.
                logger.warning(
                    "run.output_cut: agent=%r attempt=%d", state.agent.name, cuts + 1
                )
                return self._send_back(state, _CUT_PROMPT)
            # No content and no tool calls still completes the run (the empty
            # string is the output), but it is almost always a provider hiccup
            # the retries did not get past (stream_with_retries) or a
            # max_tokens truncation — leave a trace. The structured-output
            # path needs no twin: an empty reply fails to parse there and goes
            # through output repair instead.
            logger.warning(
                "run.empty_output: model returned no content and no tool calls "
                "(finish=%s); run completes with empty output",
                finish_reason,
            )
        try:
            output = self._parse_output(state.active.structured_output, content)
        except OutputValidationError as exc:
            attempt = state.output_repair_attempts + 1
            prompt = self._build_repair_prompt(state.agent, exc, attempt)
            if prompt is None:
                raise
            state.output_repair_attempts = attempt
            logger.warning(
                "run.output_repair: agent=%r attempt=%d schema=%s error=%s",
                state.agent.name,
                attempt,
                exc.output_type_name,
                truncate_repr(str(exc)),
            )
        else:
            guardrails = (
                state.agent.output_guardrails + state.active.plugins.output_guardrails
            )
            requests = await output_verdict(guardrails, output, state.run_ctx)
            round_left = state.output_continues < state.agent.output_continue_limit
            if requests and not (round_left and self._turn_left(state)):
                # Nowhere to go on to: a request that only asks if the run
                # can is dropped, and the answer stands for it.
                requests = [r for r in requests if r.required]
            if not requests:
                # The marker stays until the run is saved as completed: a
                # crash before that settles this same answer again.
                return output, None
            prompt = "\n\n".join(r.feedback for r in requests)
            if not round_left:
                raise GuardrailTripped(
                    "output guardrail: still not acceptable after "
                    f"{state.output_continues} more round(s): {prompt}",
                    hint="Raise Agent.output_continue_limit to allow more rounds.",
                )
            state.output_continues += 1
            logger.info(
                "run.output_continue: agent=%r round=%d",
                state.agent.name,
                state.output_continues,
            )
        return self._send_back(state, prompt)

    def _send_back(
        self, state: RunState, prompt: str
    ) -> tuple[object, events.InputInjected]:
        """Answer the pending reply with a prompt of the runner's own."""
        state.candidate_start = None
        state.transcript.append(
            InputEntry(role="user", content=prompt, origin="runtime")
        )
        sent_back = events.InputInjected(
            content=prompt, turn=state.turns, origin="runtime"
        )
        return _UNSET, sent_back

    async def _finalize_run(
        self, state: RunState, output: object, span: Span
    ) -> RunResult:
        """Build the result of a run whose output has been settled.

        Session persistence and parent-usage settlement are deliberately NOT
        done here — both happen in ``_stream_inner`` after the checkpoint is
        finalized, so a failure in between can't leave a run both persisted and
        resumable, or its spend counted twice.
        """
        result = RunResult(
            output=output,
            # This run's own entries (its input + what it produced), NOT the full
            # transcript — consistent with the resume-from-snapshot path, which
            # rebuilds exactly these. The full transcript (system + prior history
            # + this run) is ``RunContext.entries`` / ``Session.load()``.
            entries=state.run_entries,
            usage=state.run_ctx.usage,
            turns=state.turns,
            finish_reason=state.last_finish_reason,
            last_input_tokens=state.last_input_tokens,
            direct=state.direct,
        )
        record_run_end(
            span, turns=state.turns, total_tokens=state.run_ctx.usage.total_tokens
        )
        return result

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    async def _emit(self, state: RunState, ev: events.Event) -> events.Event:
        """Dispatch ``ev`` to the agent's hooks and any plugin hooks,
        then hand it back to be yielded to the stream consumer
        (``yield await self._emit(...)``)."""
        await dispatch(state.agent.hooks, ev, state.run_ctx)
        for hooks in state.active.plugins.hooks:
            await dispatch(hooks, ev, state.run_ctx)
        return ev

    def _turn_left(self, state: RunState) -> bool:
        """Whether its turn and budget limits would let the run go on now."""
        if state.turns >= self.max_turns:
            return False
        if self.budget is not None:
            try:
                self.budget.check(state.run_ctx.usage)
            except BudgetExceeded:
                return False
        return True

    def _check_limits(self, state: RunState) -> None:
        if state.turns >= self.max_turns:
            # No log here: the run.interrupted boundary log already records the
            # MaxTurnsExceeded (with run context), and the cancel/budget checks
            # below likewise just raise — keep the "why it ended" line in one
            # place instead of double-logging this case.
            raise MaxTurnsExceeded(
                f"Run exceeded max_turns={self.max_turns} without producing output"
            )
        self.cancel_token.check()
        if self.budget is not None:
            self.budget.check(state.run_ctx.usage)

    def _record_usage(self, state: RunState, assistant: AssistantTurn) -> None:
        state.run_ctx.usage.add(assistant.usage)
        # Remember the real input-token count so the next turn's ContextPolicy
        # can size compaction against actual usage rather than the chars/4
        # heuristic. The policy pairs it with the estimate of *this* call's
        # view, so a call that reports none leaves it no count to calibrate
        # with; the run's last reported figure is kept separately.
        reported = assistant.usage.input_tokens or None
        state.calibration_tokens = reported
        if reported is not None:
            state.last_input_tokens = reported
        # Enforce the budget against this turn's tokens. The turn-start check
        # (``_check_limits``) ran before the model call, so on a final turn that
        # produces output without tool calls this is the only place an
        # output-token overrun is caught before the run completes.
        if self.budget is not None:
            self.budget.check(state.run_ctx.usage)

    def _resolve_output_type(self, agent: Agent[Any]) -> object:
        """Return the output type to use for ``agent``.

        A Runner-level override is a run-wide final-output contract. When no
        override was supplied, the agent's declared ``output_type`` is used.
        """
        if self.output_type_override is not None:
            return self.output_type_override
        return agent.output_type

    def _parse_output(
        self, structured_output: StructuredOutput | None, content: str
    ) -> object:
        if structured_output is None:
            return content
        # The model either used the native ``response_format`` path or was
        # instructed via the system prompt to reply with schema-shaped JSON.
        # Either way the final text must parse as JSON describing the target
        # type; failures surface as ``OutputValidationError`` and may be
        # repaired in the main loop if the agent opts in.
        try:
            return parse_structured_output(structured_output, loads_lenient(content))
        except OutputValidationError as exc:
            # ``loads_lenient`` raises before the target type is known, so name
            # it for the error message when the parse step didn't already.
            if exc.output_type_name is None:
                exc.output_type_name = getattr(
                    structured_output.output_type,
                    "__name__",
                    str(structured_output.output_type),
                )
            raise

    def _build_repair_prompt(
        self, agent: Agent[Any], exc: OutputValidationError, attempt: int
    ) -> str | None:
        """Resolve the agent's :attr:`output_repair` policy for one failure.

        Returns the user-prompt to append, or ``None`` to stop retrying.
        Supports both the ergonomic ``bool`` form and a full
        :class:`~lovia.output.OutputRepairStrategy` instance.
        """
        policy = agent.output_repair
        if policy is False:
            return None
        if policy is True:
            policy = DefaultOutputRepair()
        return policy.build_prompt(exc, attempt)

    def _system_entry(self, system_text: str) -> list[TranscriptEntry]:
        """Wrap rendered system text as a leading entry (``[]`` when blank)."""
        return [InputEntry(role="system", content=system_text)] if system_text else []

    async def _build_prefix(
        self,
        agent: Agent[Any],
        structured_output: StructuredOutput | None,
        system_extra: str | None,
        plugin_instructions: list[str] | None,
        run_ctx: "RunContext[Any]",
        history: list[TranscriptEntry],
    ) -> list[TranscriptEntry]:
        """The run's non-run prefix: the system entry plus prior session history.

        ``history`` is the flattened prior-session transcript, already fetched
        in ``_bootstrap`` from ``session.segments`` (one read serves both the
        prefix and the carried-state meta). Everything appended after this prefix
        is the run's own contribution; its length is the run's
        :attr:`RunState.run_start` boundary.
        """
        entries: list[TranscriptEntry] = []
        system_text = await self._system_prompt(
            agent,
            structured_output,
            ctx=run_ctx,
            extra=system_extra,
            plugin_instructions=plugin_instructions,
        )
        entries.extend(self._system_entry(system_text))
        entries.extend(history)
        return entries

    def _user_input_entries(self) -> list[TranscriptEntry]:
        """This run's opening input, as transcript entries (the start of the run)."""
        if isinstance(self.user_input, str):
            return [InputEntry(role="user", content=self.user_input, origin="user")]
        return as_new_input(messages_to_entries(self.user_input))

    async def _system_prompt(
        self,
        agent: Agent[Any],
        structured_output: StructuredOutput | None,
        *,
        ctx: "RunContext[Any]",
        extra: "str | None" = None,
        plugin_instructions: list[str] | None = None,
    ) -> str:
        """Render the full system prompt for ``agent``.

        Concatenates the agent's instructions (plus the optional per-run
        ``extra`` addendum) and plugin instructions, and —
        for providers without native ``response_format`` support — the
        structured-output contract. ``ctx`` is the run's :class:`RunContext`,
        forwarded to dynamic instruction fragments so they see the same handle
        tools and hooks receive.
        """
        parts = [await agent.render_system_prompt(ctx, extra=extra)]
        for instructions in plugin_instructions or []:
            parts.append(instructions)
        if structured_output is not None and not structured_output.use_native:
            parts.append(format_output_instructions(structured_output))
        return "\n\n".join(part for part in parts if part).strip()

    def _collect_tools(
        self,
        agent: Agent[Any],
        plugin_tools: list[Tool] | None = None,
        provider: Provider | None = None,
    ) -> dict[str, Tool]:
        tools: dict[str, Tool] = {}

        def add_tool(source: str, t: Tool) -> None:
            if not isinstance(t, Tool):
                what = getattr(t, "__name__", None) or repr(t)
                raise UserError(
                    f"{what} in {source} is not a Tool.",
                    hint="Decorate the function with @tool (from lovia import tool).",
                )
            if t.name in tools:
                raise UserError(
                    f"Tool name conflict for {t.name!r} from {source}.",
                    hint="Rename one tool or remove the duplicate. For MCP, set "
                    "MCPServer.name to prefix a server's tools "
                    "(e.g. name='fs' -> fs__read_file).",
                )
            tools[t.name] = t

        def ambient_ok(source: str, t: Tool) -> bool:
            # Ambient sources (plugin bundles, a workspace's included) skip tools whose
            # results this model cannot see; ``agent.tools`` is the user's own
            # explicit wiring and is never filtered — the adapters' wire
            # degrade covers it, so the flag stays a UX hint, never a
            # correctness gate.
            if provider is None or not t.returns_images or supports_vision(provider):
                return True
            if _log_once("returns_images", t.name, getattr(provider, "model", None)):
                logger.info(
                    "tool %r (%s) returns images the model cannot see; not offering it",
                    t.name,
                    source,
                )
            return False

        for t in agent.tools:
            add_tool("agent.tools", t)
        for t in plugin_tools or []:
            if ambient_ok("plugin", t):
                add_tool("plugin", t)
        # Tools the context policy provides (e.g. recall_tool_result). Added
        # last and skipped on conflict, so an explicit tool of the same name
        # from any source above always wins.
        policy_tools = getattr(self.context_policy, "tools", None)
        for t in policy_tools() if callable(policy_tools) else []:
            if t.name in tools:
                logger.debug(
                    "context-policy tool %r shadowed by an explicit tool; skipping",
                    t.name,
                )
                continue
            tools[t.name] = t
        return tools

    async def _ensure_context_window(self, provider: Provider) -> None:
        """Give the endpoint a chance to report its own context window.

        The adapter decides whether that costs anything: it declines when the
        endpoint is known to publish none and when it already asked (memoized
        per endpoint, for the process).

        The sentinel matters: a policy that does not *declare* ``context_window``
        (:class:`~lovia.context.NoopContextPolicy`, custom policies) never needs
        a window, and must not pay for one.
        """
        declared = getattr(self.context_policy, "context_window", _NO_WINDOW_FIELD)
        if declared is not None:
            return
        await discover_context_window(provider)
        if context_window(provider) is None:
            model = getattr(provider, "model", None)
            if _log_once("context.window", model):
                logger.info(
                    "context.window: unknown for %r; proactive compaction is off — "
                    "set Compaction(context_window=...) if the endpoint cannot "
                    "report it",
                    model,
                )

    def _resolve_provider(
        self, agent: Agent[Any], resources: AsyncExitStack
    ) -> Provider:
        """Resolve ``agent``'s provider once for the rest of the run.

        A provider built here from a string spec is owned by the run: its
        lazily-created HTTP client is reused across turns and closed when
        the run ends. A user-supplied :class:`Provider` instance is never
        closed — its lifecycle belongs to the caller.
        """
        provider = agent.resolve_provider()
        if isinstance(agent.model, str):
            aclose = getattr(provider, "aclose", None)
            if callable(aclose):
                _push_cleanup(resources, aclose)
        return provider

    def _fork_seed(self, state: RunState) -> ForkSeed | None:
        """What a fork spawned by the running turn's tool calls starts from.

        Sliced here, past the runner's own system head: only the loop knows
        which leading ``system`` entry is its own (``system_head_len``) and
        which one a caller supplied, and where the turn began — which no
        shape of the transcript tells (an opening input may end in assistant
        text, just like a turn's output).
        """
        if state.turn_start is None:
            return None
        return ForkSeed(
            entries=state.transcript[
                state.system_head_len : state.run_start + state.turn_start
            ],
            context_state=copy.deepcopy(state.context_state),
            extra_instructions=state.extra_instructions,
            context_policy=self._given_policy,
        )

    async def _persist_session(self, state: RunState) -> None:
        # Append this run's own entries as one segment. Prior history is already
        # in the Session and stays immutable; ``run_entries`` excludes the system
        # entry (it lives before ``run_start``).
        await self._append_session_segment(
            state.run_entries,
            context_state=state.context_state,
            calibration=(
                (state.calibration_tokens, state.calibration_view)
                if state.calibration_tokens is not None
                and state.calibration_view is not None
                else None
            ),
            notices=state.context_notices,
            timing=(state.started_at, time.time()),
            direct=state.direct,
            cut=state.last_finish_reason == "length",
        )

    async def _append_session_segment(
        self,
        entries: list[TranscriptEntry],
        *,
        context_state: dict[str, Any],
        calibration: tuple[int, str] | None,
        notices: list[events.CompactionNotice],
        timing: tuple[float | None, float],
        direct: bool,
        cut: bool,
    ) -> None:
        """Append one run's ``entries`` to the Session as a segment.

        Shared by normal completion (:meth:`_persist_session`) and the
        completed-snapshot replay path, which re-applies persistence to heal
        the crash window between checkpoint finalization and session append.

        ``meta`` hosts independent co-tenants (any may be absent):

        * the policy's carried state — the same opaque scratch the checkpoint
          stores — so the next run on this session resumes its decisions
          without re-deriving them — and beside it the final call's real
          input count with the id of the view it measured (only with the
          state: a segment without it gets no count);
        * the run's compaction notices, each with its ``position``, for the
          web UI to replay on reload (the replay path passes the ones its
          snapshot carried);
        * its ``timing`` — ``(started_at, finished_at)``, untimed when the
          start is unknown (a resume from a snapshot that predates it);
        * ``direct`` — present (``True``) when the answer is the run's last
          tool result rather than model text;
        * ``cut`` — present (``True``) when the answer is model text cut at
          the output limit; a ``direct`` answer is whole whatever its call's
          reply was.
        """
        assert self.session is not None and self.session_id is not None
        if not entries:
            return
        meta: dict[str, Any] = {}
        if context_state:
            # Sanitize exactly as the checkpoint path does (which stores
            # ``to_json_safe(context_state)``) — same blob, same treatment —
            # so a custom policy's scratch can't round-trip through the
            # checkpoint yet crash the session store here.
            meta[STATE_META_KEY] = to_json_safe(context_state)
            if calibration is not None and meta[STATE_META_KEY] is not None:
                tokens, view_id = calibration
                meta[CALIBRATION_META_KEY] = {
                    "input_tokens": tokens,
                    "view_id": view_id,
                }
        if notices:
            meta[NOTICE_META_KEY] = [asdict(n) for n in notices]
        started_at, finished_at = timing
        if started_at is not None:
            meta[TIMING_META_KEY] = {
                "started_at": started_at,
                "finished_at": finished_at,
            }
        if direct:
            meta[DIRECT_META_KEY] = True
        elif cut:
            meta[CUT_META_KEY] = True
        # Key the segment by the run's ``run_id`` (passed as the ``run_id=``
        # argument; ``None`` when not checkpointing -> the store generates
        # one). Append is idempotent on it, so a completed run's entries land
        # in the session exactly once no matter how often it is replayed.
        await self.session.append(
            self.session_id, entries, run_id=self.run_id, meta=meta or None
        )

    async def _build_view(
        self, state: RunState, result: ContextResult
    ) -> list[TranscriptEntry]:
        """Return the per-call view to send to the provider.

        Compaction is view-only: ``state.transcript`` is never mutated. When the
        policy dropped the leading system message(s) (e.g. it summarized the
        head), re-prepend the system entries already stored at the head of the
        transcript so provider adapters still see them.
        """
        if not result.changed:
            return state.transcript
        view = result.entries
        if leading_system_count(view):
            return view
        # The compacted view dropped the leading system run. Re-prepend the
        # *existing* one(s) from the transcript rather than re-rendering: a fresh
        # render would re-run dynamic instruction fragments at a later
        # ``ctx.turn`` and could diverge from both the stored entries and what
        # ``RunContext.system_prompt`` reports — this keeps the view's system
        # text identical to what every other turn (and the property) sees.
        #
        # Restores the whole leading ``system`` run (the convention every model
        # call and the provider adapters use), NOT the runner-head count
        # (``system_head_len``) a fork's seed starts past: a caller-supplied
        # leading ``system`` input is part of the system the model normally
        # sees here, and must be restored. Slice only the small head — never
        # copy the (potentially large) body.
        n = leading_system_count(state.transcript)
        if n:
            return [*state.transcript[:n], *view]
        return view

    def _compacted_event(
        self,
        state: RunState,
        result: ContextResult,
        spent: Usage,
        *,
        reactive: bool,
    ) -> events.ContextCompacted:
        # Build the notice once and reuse it: the live event carries it, and it is
        # added to ``state.context_notices`` so the finished segment can stow
        # them all for the web UI to replay on reload, each where it happened:
        # after the run's entries so far, before what this view's call adds.
        notice = events.CompactionNotice(
            reason=result.reason or "context_policy",
            reactive=reactive,
            summary=result.summary,
            tokens_before=result.tokens_before,
            tokens_after=result.tokens_after,
            detail=result.detail,
            position=len(state.transcript) - state.run_start,
            usage=spent if spent.total_tokens else None,
        )
        state.context_notices.append(notice)
        return events.ContextCompacted(notice=notice)


def pending_tool_calls(entries: list[TranscriptEntry]) -> list[ToolCall]:
    """Tool calls in ``entries`` that have no matching result yet.

    Paired by :func:`~lovia.transcript.unanswered_tool_calls`.
    """
    return [
        ToolCall(id=entry.call_id, name=entry.name, arguments=entry.arguments)
        for entry in unanswered_tool_calls(entries)
    ]


def _cuts_in_a_row(entries: list[TranscriptEntry]) -> int:
    """How many replies just before the one ending ``entries`` were cut and
    sent back: read off the entries, so a resume counts the same."""
    cuts = 0
    for entry in reversed(entries):
        if isinstance(entry, InputEntry):
            if entry.origin != "runtime" or entry.content != _CUT_PROMPT:
                break
            cuts += 1
        elif not isinstance(entry, ReasoningEntry) and not (
            # A provider may complete a text entry with nothing in it.
            isinstance(entry, AssistantTextEntry) and not entry.content
        ):
            break
    return cuts


def _direct_answer(state: RunState) -> str | None:
    """The answer a ``return_direct`` tool ends the run with, or ``None``.

    Read off the turn whose calls ran (``turn_start``, ``None`` after an
    answer): exactly one call, to a tool flagged in the current tool table,
    whose result is a success and the last entry of the run.
    """
    entries, start = state.run_entries, state.turn_start
    if start is None or not 0 <= start < len(entries):
        return None
    calls = [e for e in entries[start:] if isinstance(e, ToolCallEntry)]
    if len(calls) != 1:
        return None
    tool = state.active.tools_by_name.get(calls[0].name)
    last = entries[-1]
    if (
        tool is None
        or not tool.return_direct
        or not isinstance(last, ToolResultEntry)
        or last.call_id != calls[0].call_id
        or last.is_error
    ):
        return None
    return last.output


def _in_doubt(snapshot: RunSnapshot) -> Counter[str]:
    """The pending calls of ``snapshot`` that may already have run, by id.

    ``in_flight`` names them, an id once per call, when the run stopped
    cleanly; ``None`` (a head written while the run was live: a crash) puts
    every pending call in doubt. Carried into the resumed run's count so a
    stop in this leg can't forget what the last one left uncertain.
    """
    pending = Counter(call.id for call in pending_tool_calls(snapshot.entries))
    if snapshot.in_flight is None:
        return pending
    # At most as many as are pending. Calls that reuse an id ran serially,
    # in order, so the ones in doubt are the first of them the drain meets.
    return Counter(snapshot.in_flight) & pending


def _snapshot_notices(snapshot: RunSnapshot) -> list[events.CompactionNotice]:
    """The compaction notices ``snapshot``'s run had so far."""
    notices = []
    for n in snapshot.context_notices:
        if not isinstance(n, dict):
            continue
        notice = events.CompactionNotice(**known_fields(events.CompactionNotice, n))
        if isinstance(notice.usage, dict):  # stored JSON-safe, by asdict
            notice.usage = Usage(**known_fields(Usage, notice.usage))
        elif notice.usage is not None:
            notice.usage = None
        notices.append(notice)
    return notices


@dataclass
class _PumpEnded:
    """Terminal marker a pump enqueues after its execute() stream ends.

    ``error`` carries the exception that ended the stream (``RunCancelled``
    escaping a tool, an unexpected bug, or the ``CancelledError`` injected by
    teardown) instead of leaving it on the task: the drain loop re-raises the
    first failure it dequeues, and teardown never sees unretrieved task
    exceptions.
    """

    error: BaseException | None = None


class _Cut:
    """Queued when the run's token is cancelled: the drain raises
    ``RunCancelled``. Its tasks are already cancelled, and one cancelled
    before it started queues no :class:`_PumpEnded`, so nothing waits for
    the markers. Queued too by :meth:`Mailbox.interrupt`, which the drain
    raises as :class:`_Interrupt`."""


class _Interrupt(Exception):
    """A queued message asked to be read now (:meth:`Mailbox.interrupt`):
    raised inside ``_tool_phase`` only, which settles its batch."""


@dataclass
class _ToolBatch:
    """Drain state for one turn's tool batch (single consumer: the loop)."""

    queue: "asyncio.Queue[events.Event | _PumpEnded | ProgressSlot | _Cut]" = field(
        default_factory=asyncio.Queue
    )
    tasks: list["asyncio.Task[None]"] = field(default_factory=list)
    # Pumps spawned minus _PumpEnded markers dequeued. Zero means every
    # spawned execute() stream has ended AND its events are already queued
    # (FIFO: a task's events always precede its own marker).
    active: int = 0
    # A parallel call that put its answer off (RunSuspended): held while the
    # rest of the batch finishes, like a preflight suspension, then raised.
    suspended: RunSuspended | None = None
    # How many of ``tasks`` a cut already cancelled (a cancelled token, an
    # interrupt).
    cut: int = 0
    # Mailbox.interrupt() cut this batch; ``settling`` once its cut tasks
    # have ended, and _settle_interrupt drains what they left.
    interrupted: bool = False
    settling: bool = False


def _spawn(
    batch: _ToolBatch,
    gen: AsyncGenerator[events.Event, None],
    call: ToolCall,
    interrupting: Callable[[], bool],
) -> None:
    """Run one execute() generator in a pump task, with the call's progress
    slot bound: create_task copies the current context, so the tool finds
    the slot (:func:`~lovia.tools.progress_reporter`) and the ContextVar-based
    tracer depth nests per task."""
    slot = ProgressSlot(call, batch.queue, asyncio.get_running_loop())
    token = _progress_slot.set(slot)
    try:
        batch.tasks.append(
            asyncio.create_task(_pump(gen, batch.queue, slot, interrupting))
        )
    finally:
        _progress_slot.reset(token)
    batch.active += 1


async def _pump(
    gen: AsyncGenerator[events.Event, None],
    queue: "asyncio.Queue[events.Event | _PumpEnded | ProgressSlot | _Cut]",
    slot: ProgressSlot,
    interrupting: Callable[[], bool],
) -> None:
    """Drive one execute() generator, forwarding its events into ``queue``.

    ALWAYS ends by enqueueing :class:`_PumpEnded` — the drain loop counts
    markers to know when the batch is done. Exceptions ride the marker rather
    than staying on the task (see :class:`_PumpEnded`). ``put_nowait`` on the
    unbounded queue is synchronous, so this coroutine's only suspension
    points are inside the generator (i.e. inside the tool) — a teardown
    ``cancel()`` can only land there, where execute()'s exception structure
    already leaves no bogus result entry behind.

    The call's progress slot closes before its result is queued, so no
    progress event follows the result.

    A message that asked to be read (``interrupting``) before the task's
    first step keeps the call from starting: a sibling's interrupt may run
    ahead of the waker that would have cut this task.
    """
    error: BaseException | None = None
    try:
        if interrupting():
            await gen.aclose()
            raise asyncio.CancelledError
        async for ev in gen:
            if isinstance(ev, events.ToolCallCompleted):
                slot.close()
            queue.put_nowait(ev)
    except BaseException as exc:  # noqa: BLE001 — forwarded via the marker
        error = exc
    slot.close()
    queue.put_nowait(_PumpEnded(error=error))


def _push_cleanup(
    resources: AsyncExitStack, close: Callable[[], Awaitable[None]]
) -> None:
    """Register ``close`` for best-effort teardown when the run ends."""

    async def safe_close() -> None:
        try:
            await close()
        except Exception:
            logger.debug("run.cleanup: connection close failed", exc_info=True)

    resources.push_async_callback(safe_close)


__all__ = ["RunLoop"]
