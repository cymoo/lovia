"""Provider streaming and model-turn assembly."""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, AsyncIterator

from ..types import JsonObject
from .. import events
from ..exceptions import ContextOverflowError, ProviderError, RunCancelled
from ..messages import AssistantTurn, ToolCall, Usage
from ..output import StructuredOutput, response_format_for
from ..providers.base import ModelSettings, Provider, supports_vision
from ..reliability import CancelToken, RetryPolicy
from .run_state import ModelTurnResult
from .utils import truncate_repr
from ..tracing import Tracer, model_call_span
from ..transcript import (
    AssistantTextEntry,
    EntryCompletedDelta,
    FinishDelta,
    ModelDelta,
    ReasoningDelta,
    ReasoningEntry,
    TextDelta,
    ToolCallDelta,
    ToolCallEntry,
    TranscriptEntry,
    has_images,
    without_images,
    UsageDelta,
)

if TYPE_CHECKING:
    from ..agent import Agent
    from ..tools import Tool

logger = logging.getLogger(__name__)


@dataclass
class _ToolCallSlot:
    """One tool call assembled incrementally from streamed deltas."""

    call_id: str = ""
    name: str = ""
    arguments: str = ""


@dataclass
class _StreamReset:
    """Internal signal: discard partial output assembled so far and restart.

    Yielded by :func:`stream_with_retries` when it retries after the provider
    already streamed part of a turn. Not a provider-emitted delta and never
    leaves this module — :func:`stream_model_turn` clears its accumulation
    buffers on receipt so the re-streamed turn is not duplicated.

    ``visible`` is ``True`` when the discarded attempt produced user-facing
    text or reasoning; only then does the runner surface an
    :class:`~lovia.events.OutputDiscarded` event. A tool-call-only attempt
    pollutes the internal buffers but shows nothing, so it resets silently.
    """

    visible: bool = False


@dataclass
class _Retrying:
    """Internal signal: the attempt failed and another follows after ``delay``.

    :func:`stream_model_turn` turns it into a
    :class:`~lovia.events.ModelCallRetrying`, adding the agent and turn it knows.
    """

    error: BaseException
    attempt: int
    max_attempts: int
    delay: float


async def stream_model_turn(
    *,
    agent: Agent[Any],
    provider: Provider,
    input_entries: list[TranscriptEntry],
    tools_by_name: dict[str, Tool],
    structured_output: StructuredOutput | None,
    tracer: Tracer,
    turn: int,
    result: ModelTurnResult,
    retry: RetryPolicy | None,
    cancel_token: CancelToken | None = None,
    injected: int = 0,
) -> AsyncIterator[events.Event]:
    """Stream one model call, yielding :class:`~lovia.events.ModelCallStarted`
    and then delta events.

    The assembled assistant turn lands in ``result`` (an async generator
    cannot ``return`` a value, so the caller supplies the accumulator).
    ``injected`` counts the trailing entries view injectors added.
    """

    model_label = getattr(provider, "model", None)
    # The one place "this model takes no images" is enforced, whatever the
    # provider and wherever the image came from (a message, a tool result,
    # an injected entry): the transcript keeps it, the request doesn't.
    if not supports_vision(provider):
        input_entries = without_images(input_entries)
    tools = [t.openai_schema() for t in tools_by_name.values()]
    response_format = (
        response_format_for(structured_output)
        if structured_output and structured_output.use_native
        else None
    )
    # Before the span, so a slow hook doesn't count as the call's latency.
    # Copies of the lists: uncompacted, the view is the live transcript, and
    # a listener must not change the request.
    yield events.ModelCallStarted(
        agent=agent,
        turn=turn,
        provider=provider,
        entries=list(input_entries),
        tools=list(tools),
        settings=agent.settings,
        response_format=response_format,
        injected=injected,
    )
    # The last moment a stop costs nothing: one may have landed while the
    # event was handled.
    if cancel_token is not None:
        cancel_token.check()

    text_buf: list[str] = []
    reasoning_buf: list[str] = []
    completed_entries: list[TranscriptEntry] = []
    tool_slots: dict[int, _ToolCallSlot] = {}
    usage = Usage()
    finish_reason: str | None = None

    with model_call_span(tracer, model=model_label, turn=turn):
        async for delta in stream_with_retries(
            provider,
            input_entries,
            tools=tools or None,
            response_format=response_format,
            settings=agent.settings,
            retry=retry,
            cancel_token=cancel_token,
        ):
            if isinstance(delta, _StreamReset):
                # A failed attempt streamed partial output; discard everything
                # accumulated for this turn so the re-stream replaces it rather
                # than appending. Surface OutputDiscarded only when the user
                # actually saw text/reasoning (tool-call-only resets silently).
                text_buf.clear()
                reasoning_buf.clear()
                completed_entries.clear()
                tool_slots.clear()
                usage = Usage()
                finish_reason = None
                if delta.visible:
                    yield events.OutputDiscarded(agent=agent, turn=turn)
                continue
            if isinstance(delta, _Retrying):
                yield events.ModelCallRetrying(
                    agent=agent,
                    turn=turn,
                    error=delta.error,
                    attempt=delta.attempt,
                    max_attempts=delta.max_attempts,
                    delay=delta.delay,
                )
            elif isinstance(delta, TextDelta):
                text_buf.append(delta.text)
                yield events.TextDelta(delta=delta.text)
            elif isinstance(delta, ReasoningDelta):
                reasoning_buf.append(delta.text)
                yield events.ReasoningDelta(delta=delta.text)
            elif isinstance(delta, ToolCallDelta):
                slot = tool_slots.setdefault(delta.index, _ToolCallSlot())
                if delta.call_id:
                    slot.call_id = delta.call_id
                if delta.name:
                    slot.name = delta.name
                if delta.arguments:
                    slot.arguments += delta.arguments
            elif isinstance(delta, UsageDelta):
                usage = delta.usage
            elif isinstance(delta, FinishDelta):
                finish_reason = delta.reason
            elif isinstance(delta, EntryCompletedDelta):
                completed_entries.append(delta.entry)

    turn_entries = assemble_turn_entries(
        text="".join(text_buf) or None,
        reasoning="".join(reasoning_buf) or None,
        tool_slots=tool_slots,
        completed_entries=completed_entries,
    )
    result.assistant = AssistantTurn(
        content="".join(
            entry.content
            for entry in turn_entries
            if isinstance(entry, AssistantTextEntry)
        )
        or None,
        tool_calls=[
            ToolCall(id=entry.call_id, name=entry.name, arguments=entry.arguments)
            for entry in turn_entries
            if isinstance(entry, ToolCallEntry)
        ],
        usage=usage,
        finish_reason=finish_reason,
    )
    result.turn_entries = turn_entries


def assemble_turn_entries(
    *,
    text: str | None,
    reasoning: str | None,
    tool_slots: dict[int, _ToolCallSlot],
    completed_entries: list[TranscriptEntry],
) -> list[TranscriptEntry]:
    """Use provider-completed entries when available, with delta fallback."""

    # Per entry kind (reasoning / message / tool call) this is all-or-nothing:
    # if the provider emitted any completed entry of a kind we take only the
    # completed ones, else we rebuild that kind from streamed deltas. This
    # assumes a provider reports each kind *entirely* one way or the other; a
    # provider that mixed completed and delta-only entries of the same kind
    # would drop the delta-only ones.
    has_reasoning = any(
        isinstance(entry, ReasoningEntry) for entry in completed_entries
    )
    has_message = any(
        isinstance(entry, AssistantTextEntry) for entry in completed_entries
    )
    has_tool_call = any(isinstance(entry, ToolCallEntry) for entry in completed_entries)

    out: list[TranscriptEntry] = []
    if has_reasoning:
        out.extend(
            entry for entry in completed_entries if isinstance(entry, ReasoningEntry)
        )
    elif reasoning:
        out.append(ReasoningEntry(content=reasoning))

    if has_message:
        out.extend(
            entry
            for entry in completed_entries
            if isinstance(entry, AssistantTextEntry)
        )
    elif text:
        out.append(AssistantTextEntry(content=text))

    if has_tool_call:
        out.extend(
            entry for entry in completed_entries if isinstance(entry, ToolCallEntry)
        )
    else:
        out.extend(
            ToolCallEntry(
                call_id=slot.call_id,
                name=slot.name,
                arguments=slot.arguments or "{}",
            )
            for _, slot in sorted(tool_slots.items())
        )
    return out


# The statuses a provider refuses a request's content with.
_REFUSAL_STATUSES = frozenset({400, 413, 422})
# The web UI knows this hint by its first sentence (chat.js IMAGES_REFUSED),
# to say it in the reader's language.
_IMAGES_HINT = (
    "This request carried images. If the model takes none, set "
    "supports_vision=False (lovia web: Settings → Models). If an image is too "
    "large, or there are too many, go back to before it was added."
)


def _hint_images(exc: BaseException, sent: list[TranscriptEntry]) -> None:
    """Point a refused request that carried images at what the caller can do.

    Judged by what was sent, never by the provider's wording: endpoints
    phrase an image refusal every which way, and a wrong guess from the text
    would be worse than a hint that says "if".
    """
    if (
        isinstance(exc, ProviderError)
        and exc.status_code in _REFUSAL_STATUSES
        and exc.hint is None
        and has_images(sent)
    ):
        exc.hint = _IMAGES_HINT


# The longest wait a provider may ask for and get. Past it the request is
# retried on the policy's own schedule: a run must not sleep for as long as
# a server cares to name. The vendors' own SDKs draw the line here too.
_RETRY_AFTER_MAX = 60.0


def _retry_delay(retry: RetryPolicy, attempt: int, exc: BaseException) -> float:
    """The policy's backoff, or the wait the provider asked for if longer."""
    delay = retry.backoff_delay(attempt)
    asked = getattr(exc, "retry_after", None)
    if isinstance(asked, (int, float)) and 0 < asked <= _RETRY_AFTER_MAX:
        delay = max(delay, float(asked))
    return delay


async def _cut_on_cancel(
    stream: AsyncIterator[ModelDelta], token: CancelToken
) -> AsyncIterator[ModelDelta]:
    """Yield ``stream``'s deltas until ``token`` is cancelled.

    A cancel ends the wait for the next delta at once, so the provider's
    request is closed instead of read to its end. It does so by cancelling
    the task, but only while that task waits inside ``stream``: nothing else
    the run awaits is ever cut. Whatever the provider then does (re-raise,
    answer anyway, fail), the task's cancel request is taken back and the
    stream ends in :class:`RunCancelled` — or in ``CancelledError`` if the
    task's owner cancelled it too. Python 3.10 cannot tell that apart: there a
    stop wins over a task cancel that lands in the same loop turn.
    """
    loop = asyncio.get_running_loop()
    reader: asyncio.Task[Any] | None = None  # the task, while it waits in stream
    cut: asyncio.Task[Any] | None = None  # the task we cancelled
    idle = 0  # the reader's cancel requests when its wait began

    def cut_now() -> None:
        nonlocal cut
        if reader is not None and cut is None:
            cut = reader
            reader.cancel()

    def on_cancel() -> None:  # any thread; may come after the stream ended
        with suppress(RuntimeError):  # the loop has closed
            loop.call_soon_threadsafe(cut_now)

    deltas = stream.__aiter__()
    unregister = token._on_cancel(on_cancel)
    try:
        while True:
            token.check()
            reader = asyncio.current_task()
            idle = _cancelling(reader)
            try:
                delta = await deltas.__anext__()
            except StopAsyncIteration:
                if cut is None:
                    return
            except (asyncio.CancelledError, Exception):
                if cut is None:
                    raise
            finally:
                reader = None
            if cut is not None:
                uncancel = getattr(cut, "uncancel", None)
                if uncancel is not None and uncancel() > idle:
                    raise asyncio.CancelledError
                continue  # the check above ends it: RunCancelled
            yield delta
    finally:
        unregister()
        close = getattr(deltas, "aclose", None)
        if close is not None:
            try:
                await close()
            except Exception as exc:  # must not replace how the stream ended
                logger.debug(
                    "model.stream: closing the provider stream failed: %r", exc
                )


def _cancelling(task: asyncio.Task[Any] | None) -> int:
    """The task's pending cancel requests (0 before Python 3.11)."""
    cancelling = getattr(task, "cancelling", None)
    return cancelling() if cancelling is not None else 0


def _is_blank(delta: ModelDelta) -> bool:
    """Whether ``delta`` adds nothing to a reply. When all of a stream's do,
    the provider sent an ordinary end and no output: a hiccup of its own. One
    that spent output tokens, or ended for a reason (cut at the limit,
    filtered), would likely end the same way again."""
    if isinstance(delta, (TextDelta, ReasoningDelta)):
        return not delta.text
    if isinstance(delta, UsageDelta):
        return delta.usage.output_tokens == 0
    if isinstance(delta, FinishDelta):
        return delta.reason in (None, "stop")
    if isinstance(delta, EntryCompletedDelta):
        # A provider may complete a text entry with nothing in it.
        return isinstance(delta.entry, AssistantTextEntry) and not delta.entry.content
    return False


async def stream_with_retries(
    provider: Provider,
    input_entries: list[TranscriptEntry],
    *,
    tools: list[JsonObject] | None,
    response_format: JsonObject | None,
    settings: ModelSettings | None,
    retry: RetryPolicy | None,
    cancel_token: CancelToken | None = None,
) -> AsyncIterator[ModelDelta | _StreamReset | _Retrying]:
    """Stream one model call, retrying transient failures per ``retry``.

    ``max_attempts`` counts attempts, so ``retry=None`` means a single one.
    Each retry first yields a :class:`_Retrying`, which the caller turns into
    a :class:`~lovia.events.ModelCallRetrying`.
    When ``retry.restart_on_partial`` is set (the default), a failure *after*
    output has been forwarded is also recovered: a :class:`_StreamReset` is
    yielded so the caller discards the partial output, and the turn is
    re-streamed from scratch (replace semantics). With ``restart_on_partial``
    off, a mid-stream error propagates immediately. Cancellation and
    :class:`ContextOverflowError` always propagate immediately.

    A reply with nothing in it (:func:`_is_blank`) counts as such a failure
    while attempts are left. The last attempt's stands: a model may have
    nothing to add, and the caller decides what an empty turn means.

    ``cancel_token``, when supplied, cuts the stream as soon as it is
    cancelled (:func:`_cut_on_cancel`) and is checked around each retry
    backoff, so a stopped run neither reads a reply to its end nor sleeps out
    a backoff and pays for another attempt.
    """
    max_attempts = retry.max_attempts if retry is not None else 1
    restart_on_partial = retry.restart_on_partial if retry is not None else False
    # Set when a failed attempt already streamed output and another attempt
    # will follow; flushed once at the start of that next attempt so each
    # real restart emits exactly one reset.
    pending_reset: _StreamReset | None = None
    attempt = 0
    while True:
        attempt += 1
        if pending_reset is not None:
            yield pending_reset
            pending_reset = None
        produced_any = False
        produced_visible = False
        blank = True
        empty: ProviderError | None = None
        try:
            deltas = provider.stream(
                input_entries,
                tools=tools,
                response_format=response_format,
                settings=settings,
            )
            if cancel_token is not None:
                deltas = _cut_on_cancel(deltas, cancel_token)
            async for delta in deltas:
                produced_any = True
                if isinstance(delta, (TextDelta, ReasoningDelta)):
                    produced_visible = True
                blank = blank and _is_blank(delta)
                yield delta
            if not blank or retry is None or attempt >= max_attempts:
                return
            empty = ProviderError(
                "the model returned an empty reply: no text, no tool call",
                vendor=getattr(provider, "name", None),
                model=getattr(provider, "model", None),
                retryable=True,
            )
            if not retry.retry_on(empty):
                return
            raise empty
        except (asyncio.CancelledError, ContextOverflowError, RunCancelled):
            raise
        except Exception as exc:
            # Retries are INFO: expected, and the run may still succeed. One
            # that fails anyway says so once, as the run's own end (loop.py).
            if produced_any and not restart_on_partial and exc is not empty:
                logger.info(
                    "run.retry_skipped: mid-stream error after partial output,"
                    " not retrying provider=%s error=%s(%s)",
                    getattr(provider, "name", repr(provider)),
                    type(exc).__name__,
                    truncate_repr(str(exc)),
                )
                raise
            # A retry will replace whatever this attempt streamed. Armed here,
            # emitted at the start of that next attempt — so a final give-up
            # never emits an orphan reset.
            if produced_any:
                pending_reset = _StreamReset(visible=produced_visible)
            if retry is None or attempt >= max_attempts or not retry.retry_on(exc):
                _hint_images(exc, input_entries)
                raise
            delay = _retry_delay(retry, attempt, exc)
            logger.info(
                "run.retry: provider=%s attempt=%d/%d delay=%.2fs error=%s(%s)",
                getattr(provider, "name", repr(provider)),
                attempt,
                max_attempts,
                delay,
                type(exc).__name__,
                truncate_repr(str(exc)),
            )
            # Checked on both sides of the sleep: before, so an
            # already-canceled run skips the backoff entirely; after,
            # so a cancel that lands mid-sleep stops the retry rather
            # than paying for one more full attempt.
            if cancel_token is not None:
                cancel_token.check()
            yield _Retrying(
                error=exc, attempt=attempt, max_attempts=max_attempts, delay=delay
            )
            await retry.sleep(delay)
            if cancel_token is not None:
                cancel_token.check()
